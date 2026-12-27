"""Per-source offset history (stdlib only).

The offset chart shows what the *system clock* did. This keeps what each *time source* reported, so the source that
disagrees with the others stands out. `chronyc sources` prints, for every source, the offset of its last measurement
and how long ago it arrived. A source is only measured every 16 s to 17 min, so this stores one point per real
measurement (not one per poll): the time it arrived and the offset in microseconds, positive when the source is ahead of
the local clock. Points are kept for `retention` seconds and persisted as JSON lines `[time, key, offset_us]`.
"""
import json, math, os, threading, time
from collections import deque
import durable

RETENTION = 24 * 3600


def _num(v): return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class SourceHistory:
    COMPACT_EVERY = 900      # seconds: how often a file holding expired points is rewritten without them
    MAX_SERIES = 40          # pool members come and go; never keep more than this many sources in memory
    SAME = 1.5               # seconds: chrony prints "last rx" in whole seconds, so one measurement can look up to ~1 s apart

    def __init__(self, path, retention=RETENTION):
        self.path, self.retention = path, retention
        self.series = {}                 # key -> deque of (t, offset_us), oldest first
        self.last = {}                   # key -> (t_rx, offset_s) of the newest measurement seen
        self.pending, self.file_lines, self.last_compact = [], 0, 0.0
        self.lock = threading.Lock()

    def count(self): return sum(len(d) for d in self.series.values())

    def load(self, now=None):
        now, rows, bad = now or time.time(), [], 0
        if self.path:
            try:
                with open(self.path) as fh:
                    for line in fh:
                        self.file_lines += 1
                        try:
                            r = json.loads(line)
                            if not (isinstance(r, list) and len(r) == 3 and _num(r[0]) and isinstance(r[1], str) and 0 < len(r[1]) <= 128 and _num(r[2])): raise ValueError
                        except ValueError: bad += 1; continue
                        if r[0] >= now - self.retention: rows.append((r[0], r[1], r[2]))
            except OSError: pass
        if bad: print(f"[homelab-ntp] source history: ignored {bad} unreadable line(s) in {self.path}", flush=True)
        rows.sort()
        with self.lock:
            for t, key, v in rows: self.series.setdefault(key, deque()).append((t, v))
            self._cap(); self.last_compact = now
            if self.path and self.file_lines > self.count():          # expired or unreadable lines: clear them right away
                try: self._rewrite()
                except OSError as e: print(f"[homelab-ntp] source history: cannot clean {self.path}: {e}", flush=True)
        return self.count()

    def observe(self, now, sources):
        """`sources`: dicts with `key`, `lastrx` (s since the last measurement, or None) and `offset` (s). Records a point for
        each source that has a measurement we have not recorded yet."""
        with self.lock:
            for s in sources:
                key, ago, off = s.get("key"), s.get("lastrx"), s.get("offset")
                if not key or not _num(ago) or not _num(off) or ago < 0: continue
                t = now - ago
                if t < now - self.retention: continue                 # a stale measurement from a source that went quiet long ago
                prev, d = self.last.get(key), self.series.get(key)
                if prev is None and d: prev = (d[-1][0], d[-1][1] / 1e6)   # after a restart: continue from what was saved
                fresh = prev is None or t - prev[0] > self.SAME or (off != prev[1] and abs(off - prev[1]) > 1e-9)
                if not fresh: continue
                self.last[key] = (t, off)
                if d and t < d[-1][0]: continue                       # keep each series in time order (the clock was stepped back)
                v = (round(t, 1), round(off * 1e6, 3))
                self.series.setdefault(key, deque()).append(v); self.pending.append((v[0], key, v[1]))
            self._cap()

    def _cap(self):                                                   # caller holds the lock
        while len(self.series) > self.MAX_SERIES:
            gone = min(self.series, key=lambda k: self.series[k][-1][0] if self.series[k] else 0)
            del self.series[gone]; self.last.pop(gone, None)

    def _trim(self, ref):                                             # caller holds the lock
        for key in list(self.series):
            d = self.series[key]
            while d and d[0][0] < ref - self.retention: d.popleft()
            if not d: del self.series[key]; self.last.pop(key, None)

    def _lines(self, rows): return "".join(json.dumps(list(r), separators=(",", ":")) + "\n" for r in rows)

    def _rewrite(self):                                               # caller holds the lock: the file becomes exactly what is in memory
        rows = sorted((t, k, v) for k, d in self.series.items() for t, v in d)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh: fh.write(self._lines(rows)); fh.flush(); os.fsync(fh.fileno())
        durable.replace(tmp, self.path); self.file_lines = len(rows)

    def flush(self, now=None):
        """Write pending points. `now` (the real time) also expires old points when nothing new arrives."""
        with self.lock: self._flush(now)

    def _flush(self, now=None):
        ref = now if now is not None else max((d[-1][0] for d in self.series.values() if d), default=None)
        if ref is not None: self._trim(ref)
        if not self.path: self.pending.clear(); return
        try:
            expired = self.file_lines + len(self.pending) - self.count()
            if expired > 0 and ref is not None and ref - self.last_compact >= self.COMPACT_EVERY:
                self._rewrite(); self.last_compact = ref
            elif self.pending:
                with open(self.path, "a") as fh: fh.write(self._lines(self.pending))
                self.file_lines += len(self.pending)
            self.pending.clear()
        except OSError as e:
            print(f"[homelab-ntp] source history: cannot write {self.path}: {e}", flush=True)
            del self.pending[:-5000]                                   # never grow without bound if the disk is unwritable

    def close(self):
        with self.lock: self._flush()

    def query(self, span, max_points=600, now=None, limit=12):
        """The points of the last `span` s per source: {span, now, bucket, series: [{key, points: [[t, µs], ...]}]}. A source with more
        than `max_points` points is averaged into buckets so the page stays light. At most `limit` sources, most recently heard first."""
        now = now or time.time()
        with self.lock: snap = {k: [p for p in d if p[0] >= now - span] for k, d in self.series.items()}
        bucket = max(1, math.ceil(span / max_points))
        out = []
        for key, pts in snap.items():
            if not pts: continue
            if len(pts) > max_points:
                merged, cur = [], None
                for t, v in pts:
                    b = int(t // bucket)
                    if cur and cur[0] == b: cur[1] += 1; cur[2] += t; cur[3] += v
                    else:
                        if cur: merged.append((cur[2] / cur[1], cur[3] / cur[1]))
                        cur = [b, 1, t, v]
                merged.append((cur[2] / cur[1], cur[3] / cur[1])); pts = merged
            out.append(dict(key=key, points=[[round(t, 1), round(v, 3)] for t, v in pts]))
        out.sort(key=lambda s: s["points"][-1][0], reverse=True)
        out = sorted(out[:limit], key=lambda s: s["key"])
        return dict(span=span, now=round(now, 1), bucket=bucket, series=out)
