"""Persistent count of NTP requests served, so the dashboard can show 1 hour / 24 hours / 7 days / 30 days / Forever,
across container restarts and recreations (stdlib only).

chrony's own counters (`chronyc serverstats`) restart from zero whenever chronyd restarts, so we record the *difference*
between successive readings instead. Differences are kept per minute for 30 days (older minutes are folded into a running
total, which is what "Forever" shows), in a JSON-lines file that is appended to and occasionally rewritten compactly.

File format, one JSON value per line:
  {"base": [ntp, drops, nke], "since": unix_time}        counts older than the retained minutes (written by rewrites)
  [minute, ntp, drops, nke]                              requests counted in that minute
  [minute, ntp, drops, nke, raw_ntp, raw_drops, raw_nke] same, plus chrony's counters at that moment (the last one is
                                                         the reference for the next difference after a restart)
Counters are [ntp requests, dropped requests, NTS-KE connections]."""
import bisect, json, math, os, threading, time
import durable

WINDOWS = {"1h": 60, "24h": 24 * 60, "7d": 7 * 24 * 60, "30d": 30 * 24 * 60}     # in minutes
RETAIN_MINUTES = WINDOWS["30d"] + 60                                                # a little slack beyond the longest window
COMPACT_EVERY = 6 * 3600
_NUM = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0


class Served:
    def __init__(self, path=None, now=time.time, log=print):
        self.path, self.now, self.log = path, now, log
        self.lock = threading.Lock()
        self.base, self.buckets, self.total = [0, 0, 0], {}, [0, 0, 0]
        self.since = None            # when counting began
        self.last_raw = None         # chrony's counters at the previous reading
        self.pending, self.raw_dirty = {}, False     # minute -> counts not yet on disk; whether last_raw still has to be saved
        self.file_lines, self.last_compact = 0, 0.0
        # Running sums per window, so reading them is O(1) instead of a pass over up to 43,000 minutes on every poll.
        # Invariant: _sums[k] is the total of the buckets with minute > _cursor - span(k) (future minutes count as "now").
        self._cursor, self._sums = None, None
        self._spikes = {}            # span -> (key, result) of the last spikes() scan, which holds until its minute is over

    # ---------------------------------------------------------------- loading
    def load(self, now=None):
        """Read the file; returns the number of minutes kept. Expired minutes are folded into the base total, and a file
        containing anything redundant (expired, duplicate or unreadable lines) is rewritten right away."""
        now = self.now() if now is None else now
        self.last_compact = now                             # (also when there is no file yet)
        if not self.path: return 0
        bad, lines, has_base, merged = 0, 0, False, {}
        try:
            with open(self.path, encoding="utf-8") as fh:
                for ln in fh:
                    lines += 1
                    try: r = json.loads(ln)
                    except ValueError: bad += 1; continue
                    if isinstance(r, dict) and isinstance(r.get("base"), list) and len(r["base"]) == 3 and all(map(_NUM, r["base"])):
                        has_base = True
                        self.base = [self.base[i] + r["base"][i] for i in range(3)]
                        s = r.get("since")
                        if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(s): self.since = s if self.since is None else min(self.since, s)
                    elif isinstance(r, list) and len(r) in (4, 7) and all(map(_NUM, r)):
                        m = merged.setdefault(r[0], [0, 0, 0])
                        for i in range(3): m[i] += r[1 + i]
                        if len(r) == 7: self.last_raw = r[4:7]
                    else: bad += 1
        except OSError: return 0
        cutoff, folded = int(now // 60) - RETAIN_MINUTES, 0
        for m, v in sorted(merged.items()):
            if m < cutoff:
                self.base = [self.base[i] + v[i] for i in range(3)]; folded += 1
            else: self.buckets[m] = v
        if merged:                                          # the earliest minute on file, even if it was just folded into the base
            first = min(merged) * 60
            self.since = first if self.since is None else min(self.since, first)
        self.total = [self.base[i] + sum(v[i] for v in self.buckets.values()) for i in range(3)]
        self._cursor = self._sums = None                    # the buckets changed under the running sums: rebuild on next read
        self.file_lines, self.last_compact = lines, now
        if bad: self.log(f"served: ignored {bad} unreadable line(s) in {self.path}")
        if bad or folded or lines != len(merged) + (1 if has_base else 0):     # expired, duplicate or unreadable lines: clean up now
            with self.lock:
                try: self._rewrite(now)
                except OSError as e: self.log(f"served: cannot clean {self.path}: {e}")
        return len(self.buckets)

    # ---------------------------------------------------------------- counting
    def observe(self, raw, now=None):
        """Feed chrony's current counters (ntp, drops, nke). What is counted is the difference to the previous reading; a counter
        that went down means chronyd restarted, so its whole value is new. Returns the difference."""
        now = self.now() if now is None else now
        raw = [max(0, int(x)) for x in raw]
        with self.lock:
            prev = self.last_raw
            delta = list(raw) if prev is None else [raw[i] - prev[i] if raw[i] >= prev[i] else raw[i] for i in range(3)]
            self.last_raw = raw
            if prev is None or raw != prev:
                self._add(now, delta); self.raw_dirty = True
            return delta

    def add(self, ntp=0, drops=0, nke=0, now=None):
        """Count requests directly (demo data, tests)."""
        with self.lock: self._add(self.now() if now is None else now, [ntp, drops, nke])

    def _add(self, now, delta):                             # caller holds the lock
        m = int(now // 60)
        b, p = self.buckets.setdefault(m, [0, 0, 0]), self.pending.setdefault(m, [0, 0, 0])
        for i in range(3): b[i] += delta[i]; p[i] += delta[i]; self.total[i] += delta[i]
        if self.since is None or now < self.since: self.since = now
        self._shift(m, delta, +1)
        if any(m < key[0] for key, _ in self._spikes.values()): self._spikes.clear()   # a minute already judged has changed

    # ---------------------------------------------------------------- reading
    def _shift(self, m, v, sign):                           # caller holds the lock: a bucket changed by `v` (sign +1 / -1), keep the running sums true
        if self._cursor is None: return
        for k, span in WINDOWS.items():
            if m > self._cursor - span:
                s = self._sums[k]; s[0] += sign * v[0]; s[1] += sign * v[1]; s[2] += sign * v[2]

    def _rebuild(self, nm):                                 # the slow, always-right way: one pass over every bucket
        sums = {k: [0, 0, 0] for k in WINDOWS}
        for m, v in self.buckets.items():
            for k, span in WINDOWS.items():
                if m > nm - span:
                    s = sums[k]; s[0] += v[0]; s[1] += v[1]; s[2] += v[2]
        self._sums, self._cursor = sums, nm

    def _advance(self, nm):                                 # move the running sums to minute `nm`
        c = self._cursor
        if c is None or nm < c or nm - c > 1000: return self._rebuild(nm)       # first read, clock went back, or a long gap: just recount
        if nm == c: return
        for k, span in WINDOWS.items():
            s = self._sums[k]
            for m in range(c - span + 1, nm - span + 1):    # the minutes that just fell out of this window
                v = self.buckets.get(m)
                if v: s[0] -= v[0]; s[1] -= v[1]; s[2] -= v[2]
        self._cursor = nm

    def windows(self, now=None):
        """{'1h': [ntp, drops, nke], '24h': ..., '7d': ..., '30d': ..., 'forever': ..., 'since': unix time or None}"""
        now = self.now() if now is None else now
        with self.lock:
            self._advance(int(now // 60))                   # minute 0 is "now": a window of N minutes holds the current minute and the N-1 before it
            acc = {k: list(v) for k, v in self._sums.items()}
            acc["forever"] = list(self.total); acc["since"] = self.since
            return acc

    # ---------------------------------------------------------------- saving
    # ---------------------------------------------------------------- request rate
    def rate_series(self, span, max_points=240, now=None):
        """Request rate over the last `span` seconds: {bucket: seconds per point, points: [[t, requests/s, dropped/s], ...]}, oldest
        first, `t` the middle of the time each point covers. Minutes in which nothing was counted count as zero. At most `max_points`
        points: longer spans are averaged over whole minutes. The minute in progress is left out until it has 20 s of data, and then
        counts for the seconds that have passed, so the newest point is not artificially low."""
        now = self.now() if now is None else now
        cur = int(now // 60)
        step = max(1, math.ceil(span / 60 / max_points))              # minutes per point
        last = cur if now - cur * 60 >= 20 else cur - 1
        first = last - math.ceil(span / 60) + 1                        # a full `span` of whole minutes ending at the last one included
        acc = {}                                                       # bucket -> [requests, drops, seconds covered, first minute, last minute]
        with self.lock:
            for m in range(first, last + 1):
                v = self.buckets.get(m) or (0, 0, 0)
                a = acc.setdefault(m // step, [0, 0, 0.0, m, m])
                a[0] += v[0]; a[1] += v[1]; a[2] += (now - m * 60) if m == cur else 60; a[4] = m
        pts = []
        for k in sorted(acc):
            n, d, secs, m0, m1 = acc[k]
            pts.append([round((m0 * 60 + m1 * 60 + (now - m1 * 60 if m1 == cur else 60)) / 2, 1), round(n / secs, 4), round(d / secs, 4)])
        return dict(bucket=step * 60, points=pts)

    def rate_summary(self, now=None, recent=300, baseline=86400, min_minutes=60):
        """What the request-spike alert judges. `recent`: the average rate over the last `recent` seconds of whole minutes (the
        minute in progress is not included). `usual`: the median per-minute rate over the `baseline` seconds before that. Only minutes
        in which something was counted take part in the median, because a minute with no change may just be one in which the app was
        not running; `usual` is None while fewer than `min_minutes` such minutes exist (still learning what is normal).
        -> {recent, drops, peak, usual, minutes, recent_s, baseline_s} (rates in requests per second; None where there is no data)."""
        now = self.now() if now is None else now
        cur, rm, bm = int(now // 60), max(1, recent // 60), max(1, baseline // 60)
        with self.lock:
            rec = [self.buckets.get(m) or (0, 0, 0) for m in range(cur - rm, cur)]
            base = [self.buckets[m][0] / 60 for m in range(cur - rm - bm, cur - rm) if m in self.buckets]
        usual = None
        if len(base) >= min_minutes:
            base.sort(); mid = len(base) // 2
            usual = base[mid] if len(base) % 2 else (base[mid - 1] + base[mid]) / 2
        return dict(recent=sum(v[0] for v in rec) / (rm * 60), drops=sum(v[1] for v in rec) / (rm * 60), peak=max(v[0] for v in rec) / 60,
                    usual=usual, minutes=len(base), recent_s=rm * 60, baseline_s=bm * 60)

    def spikes(self, span, factor, floor, now=None, recent=300, baseline=86400, min_minutes=60):
        """Where the request-spike rule would have fired in the last `span` seconds, for the chart when that alert is off:
        [[start, end (None while it lasts), highest recent rate, usual rate at the start], ...], oldest first. Each minute is
        judged as rate_summary() would have judged it then, with the alert's hysteresis (it ends half way back to usual)."""
        now = self.now() if now is None else now
        cur, rm, bm = int(now // 60), max(1, recent // 60), max(1, baseline // 60)
        first = cur - math.ceil(span / 60)
        key = (cur, factor, floor, recent, baseline, min_minutes)
        with self.lock:
            hit = self._spikes.get(span)
            if hit and hit[0] == key: return hit[1]
            ntp = {m: v[0] for m, v in self.buckets.items()}
        if not ntp: return []
        start = max(first - bm, min(ntp))          # begin early, so a spike already under way at the left edge is known
        usual_of = sorted(ntp[m] for m in range(start - rm - bm, start - rm) if m in ntp)     # the baseline window, kept sorted
        total = sum(ntp.get(m, 0) for m in range(start - rm, start))
        out, open_ = [], None
        for t in range(start, cur + 1):            # judged at the start of minute t, on the whole minutes before it
            n = len(usual_of)
            if n >= min_minutes:
                usual = (usual_of[(n - 1) // 2] + usual_of[n // 2]) / 120
                rate = total / (rm * 60)
                need = factor if open_ is None else 1 + (factor - 1) / 2
                if rate >= floor and rate >= need * usual and rate > 0:
                    if open_ is None: open_ = [t * 60, None, rate, usual]
                    open_[2] = max(open_[2], rate)
                elif open_ is not None:
                    open_[1] = t * 60; out.append(open_); open_ = None
            total += ntp.get(t, 0) - ntp.get(t - rm, 0)          # move both windows on by one minute
            if t - rm in ntp: bisect.insort(usual_of, ntp[t - rm])
            if t - rm - bm in ntp: del usual_of[bisect.bisect_left(usual_of, ntp[t - rm - bm])]
        if open_ is not None: out.append(open_)
        since = first * 60
        found = [[a, b, round(r, 4), round(u, 4)] for a, b, r, u in out if (b is None or b >= since)]
        with self.lock: self._spikes[span] = (key, found)
        return found

    def flush(self, now=None):
        with self.lock: self._flush(self.now() if now is None else now)

    def close(self): self.flush()

    def _fold(self, now):                                   # minutes past the retention window go into the base total ("Forever" only)
        cutoff = int(now // 60) - RETAIN_MINUTES
        for m in [m for m in self.buckets if m < cutoff]:
            v = self.buckets.pop(m); self.pending.pop(m, None)
            for i in range(3): self.base[i] += v[i]
            self._shift(m, v, -1)                           # (normally older than every window already; this keeps the sums right if the clock disagrees)

    def _flush(self, now):
        self._fold(now)
        if not self.path: self.pending.clear(); self.raw_dirty = False; return
        try:
            if now - self.last_compact >= COMPACT_EVERY and self.file_lines > len(self.buckets) + 1:
                self._rewrite(now)
            elif self.pending or self.raw_dirty:
                if not self.pending and self.last_raw: self.pending[int(now // 60)] = [0, 0, 0]      # counters changed but nothing was counted
                items = sorted(self.pending.items())
                with open(self.path, "a", encoding="utf-8") as fh:
                    for i, (m, p) in enumerate(items):
                        newest = i == len(items) - 1
                        fh.write(json.dumps([m] + p + (self.last_raw if newest and self.raw_dirty and self.last_raw else []), separators=(",", ":")) + "\n")
                self.file_lines += len(items)
            self.pending.clear(); self.raw_dirty = False
        except OSError as e:
            self.log(f"served: cannot write {self.path}: {e}")
            if len(self.pending) > 5000: self.pending = dict(sorted(self.pending.items())[-5000:])   # never grow without bound

    def _rewrite(self, now):                                # caller holds the lock; the file becomes exactly the in-memory state
        self._fold(now)
        tmp, n = self.path + ".tmp", 0
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"base": self.base, "since": self.since}, separators=(",", ":")) + "\n"); n += 1
            keys = sorted(self.buckets) or ([int(now // 60)] if self.last_raw else [])
            for m in keys:
                v = self.buckets.get(m, [0, 0, 0])
                fh.write(json.dumps([m] + v + (self.last_raw if m == keys[-1] and self.last_raw else []), separators=(",", ":")) + "\n"); n += 1
            fh.flush(); os.fsync(fh.fileno())
        durable.replace(tmp, self.path)
        self.file_lines, self.last_compact, self.pending, self.raw_dirty = n, now, {}, False
