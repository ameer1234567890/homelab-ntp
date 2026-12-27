"""Telegram alerts for homelab-ntp (stdlib only).

Three parts, each testable on its own:
  evaluate()  turns the dashboard's current state into "which problems exist right now"
  Alerts      debounces that into problem / reminder / recovered messages, remembers what is active across restarts
  Telegram    delivers messages: queued, retried with backoff (the internet may be down exactly when sync is lost)
"""
import html, json, os, queue, re, threading, time, urllib.error, urllib.request
import durable


def secret(name, default=""):
    """Value of $NAME, or the contents of the file named by $NAME_FILE (Docker/Compose secrets)."""
    v = os.environ.get(name, "").strip()
    if v: return v
    path = os.environ.get(name + "_FILE", "").strip()
    if path:
        try:
            with open(path) as fh: return fh.read().strip()
        except OSError: pass
    return default


def fmt_offset(s):
    a = abs(s)
    if a < 1e-6: return f"{s * 1e9:+.0f} ns"
    if a < 1e-3: return f"{s * 1e6:+.1f} µs"
    if a < 1: return f"{s * 1e3:+.2f} ms"
    return f"{s:+.2f} s"


def iso_utc(t):
    """2026-12-12T09:12:08Z: an unambiguous time inside event text. The dashboard shows it in the viewer's local time."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def fmt_clock(t):
    """A time of day for a Telegram message, in the container's own time zone (the TZ setting; UTC if there is none), with the zone's name."""
    return time.strftime("%H:%M:%S %Z", time.localtime(t))


def fmt_limit(s):
    """A limit given in seconds, as people write it: '100 ms', '250 µs', '1.5 s'."""
    ms = s * 1000
    if ms >= 1000: return f"{ms / 1000:g} s"
    if ms >= 1: return f"{ms:g} ms"
    return f"{ms * 1000:g} µs"


def fmt_rate(v):
    """Requests per second as short text: 1,234 req/s, 48.2 req/s, 0.42 req/s."""
    return f"{v:,.0f} req/s" if v >= 100 else f"{v:.1f} req/s" if v >= 10 else f"{v:.2f} req/s"


def fmt_dur(sec):
    sec = int(max(0, sec))
    if sec < 60: return f"{sec}s"
    if sec < 3600: return f"{sec // 60}m {sec % 60}s"
    return f"{sec // 3600}h {sec % 3600 // 60}m"


# ------------------------------------------------------------------ conditions
DEFAULT_OFFSET_LIMIT = 0.1     # seconds: the 'offset' rule fires when the system clock is further than this from true time
DEFAULT_MIN_SATS = 4           # the 'sats' rule fires when fewer satellites than this are used in the fix (4 is what a 3D fix needs)
GPS_MAX_AGE = 15               # seconds without a GPS update before the data is called stale
DEFAULT_SPIKE_FACTOR = 3.0     # the 'spike' rule fires when the recent request rate is this many times the usual rate...
DEFAULT_SPIKE_MIN_RPS = 5.0    # ...and at least this many requests per second (a jump from 0.1 to 0.5 req/s is not worth a message)
RULES = ("sync", "gps", "falseticker", "offset", "sats", "spike", "restart")
LOCAL_REFIDS = ("7F7F",)   # chrony's `local` directive reports refid 7F7F0101: time comes from the free-running local clock


def _sync_problem(t, sources, error):
    if error: return f"cannot read chrony status: {error}"
    reasons = []
    if t.get("leap") == "Not synchronised": reasons.append("chrony reports “Not synchronised”")
    if not any(s.get("state") == "*" for s in sources): reasons.append("no time source is selected")
    if str(t.get("refid", "")).upper().startswith(LOCAL_REFIDS): reasons.append("running on the local clock, no real time source")
    return "; ".join(reasons) or None


def _gps_problem(g):
    if not g or not g.get("connected"):
        err = (g or {}).get("error")
        return "gpsd is not responding" + (f" ({err})" if err else "")
    if g.get("error"): return f"gpsd connection lost ({g['error']})"
    if (g.get("age") or 0) > GPS_MAX_AGE: return f"no GPS updates for {int(g['age'])}s"
    if (g.get("mode") or 0) < 2: return f"no fix ({g.get('used', 0)} of {g.get('seen', 0)} satellites used)"
    return None


def _label(s):
    """Friendly source name, plus the IP so pool members can be told apart."""
    label = s.get("display") or s["name"]
    if s.get("ip") and s["ip"] != label: label += f" ({s['ip']})"
    return label


STATE_WORDS = {"*": "selected", "+": "combined", "-": "not combined", "?": "unreachable", "x": "falseticker", "~": "too variable"}


def _src_line(s):
    bits = [STATE_WORDS.get(s.get("state"), str(s.get("state")))]
    if s.get("stratum") is not None: bits.append(f"stratum {s['stratum']}")
    if s.get("reach") is not None: bits.append(f"reach {s['reach']}")
    if s.get("lastrx") is not None: bits.append(f"last reply {fmt_dur(s['lastrx'])} ago")
    elif s.get("reach") == "0": bits.append("never replied")
    if s.get("offset") is not None: bits.append(f"offset {fmt_offset(s['offset'])}")
    return f"{_label(s)}: " + ", ".join(bits)


def _ref_line(t):
    ref = t.get("ref_display") or t.get("refid")
    return f"Reference: {ref}" + (f" (stratum {t['stratum']})" if t.get("stratum") is not None else "") + (f", leap status: {t['leap']}" if t.get("leap") else "")


def describe(snap, key, now=None):
    """Extra facts that help to diagnose the problem behind alert `key`, as a list of short lines (never raises)."""
    try: return _describe(snap, key, now if now is not None else time.time())
    except Exception: return []


def _describe(snap, key, now):
    ch, error = snap.get("chrony") or {}, snap.get("error")
    t, sources, cat, lines = ch.get("tracking") or {}, ch.get("sources") or [], key.partition(":")[0], []
    if cat in ("sync", "offset"):
        if error:
            if snap.get("updated"): lines.append(f"Last successful chrony read: {fmt_dur(now - snap['updated'])} ago")
            if snap.get("error_since"): lines.append(f"chrony has been unreadable for {fmt_dur(now - snap['error_since'])}")
            return lines
        if t:
            lines.append(_ref_line(t))
            stats = [f"{n} {fmt_offset(t[k])}" for n, k in (("last offset", "last_offset"), ("RMS", "rms"), ("root delay", "root_delay"), ("root dispersion", "root_disp")) if t.get(k) is not None]
            if stats: lines.append(", ".join(stats)[0].upper() + ", ".join(stats)[1:])
        up = [s for s in sources if s.get("reach") not in (None, "0")]
        lines.append(f"{len(up)} of {len(sources)} source(s) answering" if sources else "No time sources are configured or visible")
        lines += ["• " + _src_line(s) for s in sources[:6]]
        if len(sources) > 6: lines.append(f"… and {len(sources) - 6} more")
    elif cat in ("gps", "sats"):
        g = snap.get("gps") or {}
        if not g.get("connected"):
            lines.append("gpsd has not delivered any data" + (f": {g['error']}" if g.get("error") else ""))
        else:
            lines.append(f"Fix: {({0: 'unknown', 1: 'none', 2: '2D', 3: '3D'}).get(g.get('mode'), g.get('mode'))}, "
                         f"{g.get('used', 0)} of {g.get('seen', 0)} satellites used")
            if g.get("hdop") is not None: lines.append(f"HDOP {g['hdop']}" + (f", PDOP {g['pdop']}" if g.get("pdop") is not None else ""))
            if g.get("age") is not None: lines.append(f"Last update from the receiver: {fmt_dur(g['age'])} ago")
        r = g.get("receiver") or {}
        if r.get("driver") or r.get("path"):
            lines.append("Receiver: " + " ".join(str(x) for x in (r.get("driver"), r.get("path"), f"@{r['bps']} bps" if r.get("bps") else None) if x))
        gs = next((s for s in sources if s.get("name") == "GPS" or s.get("display") == "GPS"), None)
        if gs: lines.append("chrony sees it as: " + _src_line(gs))
        if t: lines.append(_ref_line(t).replace("Reference:", "chrony is using:", 1))
    elif cat == "spike":
        r = snap.get("rate") or {}
        if r.get("recent") is not None:
            lines.append(f"Last {fmt_dur(r.get('recent_s', 300))}: {fmt_rate(r['recent'])} on average, busiest minute {fmt_rate(r.get('peak', 0))}")
            if r.get("usual") is not None: lines.append(f"Usual: {fmt_rate(r['usual'])} (median minute over the previous {fmt_dur(r.get('baseline_s', 86400))})")
            lines.append(f"{fmt_rate(r['drops'])} of it was dropped (rate limiting or a full client table)" if r.get("drops") else "None of it was dropped")
    elif cat == "falseticker":
        label = key.partition(":")[2]
        s = next((s for s in sources if _label(s) == label), None)
        if s: lines.append(_src_line(s))
        good = [x for x in sources if x.get("state") in ("*", "+")]
        if good: lines.append("Agreeing sources: " + "; ".join(f"{_label(x)} {fmt_offset(x.get('offset', 0))}" for x in good[:4]))
        if t: lines.append(_ref_line(t))
    return lines


def evaluate(snap, monitored, gps_expected, limits=None):
    """-> (conditions, info, evaluated) or None when there is nothing to judge yet.
    conditions: {key: problem text or None}; keys are 'sync', 'gps', 'offset', 'sats', 'spike', 'falseticker:<source>'.
    evaluated: categories that were actually judged this time; the rest must be left untouched.
    limits: {'offset_s': seconds, 'min_sats': count, 'spike_factor': times, 'spike_min_rps': requests/s} for the optional rules (defaults above).
    snap['rate'] (Served.rate_summary(), plus 'was_active' while the spike alert is raised) is what the 'spike' rule judges."""
    limits = limits or {}
    ch, error = snap.get("chrony") or {}, snap.get("error")
    t = ch.get("tracking")
    if not t and not error: return None
    conds, info, sources = {}, {}, ch.get("sources") or []
    if "sync" in monitored:
        conds["sync"] = _sync_problem(t or {}, sources, error)
        if t: info["sync"] = f"Reference {t.get('ref_display') or t.get('refid')}, offset {fmt_offset(t.get('offset', 0))}."
    if error:   # chrony and gpsd data are stale while chronyc fails, so judging them would raise false alarms or recoveries
        return conds, info, {"sync"} & set(monitored)
    evaluated = {"sync"} & set(monitored)
    if "gps" in monitored and gps_expected:
        g = snap.get("gps")
        conds["gps"] = _gps_problem(g); evaluated.add("gps")
        if g and g.get("connected"): info["gps"] = f"{g.get('used', 0)} of {g.get('seen', 0)} satellites used."
    if "offset" in monitored and t:
        lim, off = limits.get("offset_s", DEFAULT_OFFSET_LIMIT), t.get("offset", 0) or 0
        conds["offset"] = f"system clock offset {fmt_offset(off)} is beyond the ±{fmt_limit(lim)} limit" if abs(off) > lim else None
        info["offset"] = f"Offset {fmt_offset(off)}, within the ±{fmt_limit(lim)} limit."
        evaluated.add("offset")
    if "sats" in monitored and gps_expected:
        g, lo = snap.get("gps") or {}, limits.get("min_sats", DEFAULT_MIN_SATS)
        # Judged only while the receiver is delivering a fix: with no fix (or no gpsd) the 'gps' alert already says so, and
        # judging here would announce the same trouble twice. A 'sats' alert that is already active keeps its state meanwhile.
        if g.get("connected") and not g.get("error") and (g.get("age") or 0) <= GPS_MAX_AGE and (g.get("mode") or 0) >= 2:
            used, seen = g.get("used", 0) or 0, g.get("seen", 0) or 0
            conds["sats"] = f"only {used} of {seen} satellites used in the fix (minimum {lo})" if used < lo else None
            info["sats"] = f"{used} of {seen} satellites used (minimum {lo})."
            evaluated.add("sats")
    if "spike" in monitored:
        r = snap.get("rate") or {}
        if r.get("recent") is not None and r.get("usual") is not None:      # no 'usual' yet = still learning what is normal: not judged
            factor, floor = limits.get("spike_factor", DEFAULT_SPIKE_FACTOR), limits.get("spike_min_rps", DEFAULT_SPIKE_MIN_RPS)
            rec, usual = r["recent"], r["usual"]
            # Once raised it holds until the rate is back to less than half way between usual and the trigger, so a rate hovering around
            # the limit does not raise and clear the alert again and again.
            need = 1 + (factor - 1) / 2 if r.get("was_active") else factor
            spike = rec > 0 and rec >= floor and rec >= need * usual        # (rec > 0: with no floor and a usual rate of 0, silence would qualify)
            times = f"{rec / usual:.1f}× " if usual else "far above "        # a usual rate of 0 has no ratio to quote
            conds["spike"] = (f"request rate {fmt_rate(rec)} over the last {fmt_dur(r.get('recent_s', 300))} is "
                              f"{times}the usual {fmt_rate(usual)} (limit {factor:g}×, at least {fmt_rate(floor)})") if spike else None
            info["spike"] = f"Request rate {fmt_rate(rec)}, usual {fmt_rate(usual)} (limit {factor:g}× and {fmt_rate(floor)})."
            evaluated.add("spike")
    if "falseticker" in monitored:
        evaluated.add("falseticker")
        for s in sources:
            if s.get("state") == "x":
                label = _label(s)
                conds[f"falseticker:{label}"] = (f"chrony excluded it from time selection: its offset ({fmt_offset(s.get('offset', 0))}) "
                                                     "disagrees with the other sources.")
    return conds, info, evaluated


# ------------------------------------------------------------------ alert state machine
def _titles(key):
    cat, _, arg = key.partition(":")
    return {"sync": ("Time sync lost", "Time sync restored"), "gps": ("GPS fix lost", "GPS fix restored"),
            "offset": ("Clock offset too large", "Clock offset back within limit"), "sats": ("Few GPS satellites", "GPS satellites back to normal"),
            "spike": ("NTP request spike", "NTP request rate back to normal"),
            "falseticker": (f"Falseticker: {arg}", f"Source agrees again: {arg}")}.get(cat, (key, key))


class Alerts:
    """A problem is announced only after it has lasted `after` seconds, and its recovery only after it has been gone for
    `recover_after`; both stop flapping. Nothing is judged during the first `grace` seconds after start (sync and the first
    GPS fix legitimately take a while). Active alerts are saved to `store`, so a restart neither repeats them nor loses
    the 'resolved' message."""
    def __init__(self, send, name, after=60, recover_after=30, grace=600, repeat=0, url="", store=None, log=print, now=time.time, report=None):
        self.send, self.name, self.after, self.recover_after, self.grace, self.repeat = send, name, after, recover_after, grace, repeat
        self.report = report or (lambda *a, **k: None)     # report(level, kind, title, detail, key): feeds the web UI's event log; `key` names the alert, so repeats of it can be folded
        self.url, self.store, self.log, self.now = url, store, log, now
        self.t0, self.keys, self.lock = now(), {}, threading.Lock()
        self._load()

    # state per key: began (when the condition first held), active, sent_at, clear_since, text
    def _load(self):
        if not self.store: return
        try:
            with open(self.store) as fh: saved = json.load(fh)
            for k, v in saved.items():
                if isinstance(v, dict) and isinstance(v.get("began"), (int, float)):
                    self.keys[k] = dict(began=v["began"], active=True, sent_at=self.t0, clear_since=None, text=str(v.get("text", "")))
        except (OSError, ValueError, AttributeError): pass

    def _save(self):
        if not self.store: return
        try:
            tmp = self.store + ".tmp"
            with open(tmp, "w") as fh:
                json.dump({k: dict(began=v["began"], text=v["text"]) for k, v in self.keys.items() if v["active"]}, fh)
                fh.flush(); os.fsync(fh.fileno())
            durable.replace(tmp, self.store)
        except OSError as e: self.log(f"alerts: cannot save state: {e}")

    def _msg(self, icon, head, detail, extra="", lines=()):
        text = f"{icon} <b>{html.escape(self.name)}</b> · {html.escape(head)}"
        if detail: text += f"\n{html.escape(detail)}"
        if extra: text += f"\n{html.escape(extra)}"
        if lines: text += "\n\n" + "\n".join(html.escape(x if x.startswith("•") else "· " + x) for x in lines)
        if self.url: text += f'\n<a href="{html.escape(self.url, quote=True)}">Open dashboard</a>'
        return text

    def notice(self, title, detail):
        """A one-off message, for something that happened and is over (nothing to recover from)."""
        self.send(self._msg("🟠", title, detail))

    def active(self):
        with self.lock:
            return [dict(key=k, title=_titles(k)[0], detail=v["text"], since=v["began"]) for k, v in self.keys.items() if v["active"]]

    def update(self, conds, info=None, evaluated=None, now=None, context=None):
        """context: {key: [lines]} with diagnostic facts for each problem, added to the notification and the event log."""
        now, info, context, changed = now or self.now(), info or {}, context or {}, False
        if now - self.t0 < self.grace: return
        with self.lock:
            for key in set(conds) | set(self.keys):
                if evaluated is not None and key.partition(":")[0] not in evaluated: continue   # not judged this time
                msg = conds.get(key)
                st = self.keys.setdefault(key, dict(began=None, active=False, sent_at=0, clear_since=None, text=""))
                bad_title, ok_title = _titles(key)
                if msg:
                    st["clear_since"], st["text"], st["ctx"] = None, msg, list(context.get(key) or [])
                    if st["began"] is None: st["began"] = now
                    if not st["active"] and now - st["began"] >= self.after:
                        st["active"], st["sent_at"], changed = True, now, True
                        self.send(self._msg("🔴", bad_title, msg, f"Since {fmt_clock(st['began'])}.", st["ctx"]))              # Telegram: the container's local time
                        self.report("error", key.partition(":")[0], bad_title, "\n".join([msg, f"Since {iso_utc(st['began'])}.", *st["ctx"]]), key)   # event log: the page shows it in the viewer's time
                    elif st["active"] and self.repeat and now - st["sent_at"] >= self.repeat:
                        st["sent_at"] = now
                        self.send(self._msg("🔴", "Still: " + bad_title, msg, f"Ongoing for {fmt_dur(now - st['began'])}.", st.get("ctx") or []))
                elif st["active"]:
                    if st["clear_since"] is None: st["clear_since"] = now
                    if now - st["clear_since"] >= self.recover_after:
                        self.send(self._msg("🟢", ok_title, info.get(key.partition(":")[0], ""), f"Resolved after {fmt_dur(now - st['began'])}."))
                        self.report("ok", key.partition(":")[0], ok_title, "\n".join(x for x in (info.get(key.partition(":")[0], ""), f"Resolved after {fmt_dur(now - st['began'])}.") if x), key)
                        del self.keys[key]; changed = True
                else:
                    del self.keys[key]   # was only pending (never announced) and has cleared
            if changed: self._save()


# ------------------------------------------------------------------ Telegram delivery
class Telegram:
    BACKOFF = (5, 15, 30, 60, 120, 300, 600)
    MAX_AGE = 6 * 3600                       # give up on a message that could not be delivered for this long
    PERMANENT = (400, 401, 403, 404)         # bad token / unknown chat / bot blocked: retrying cannot help

    def __init__(self, token, chat_id, api="https://api.telegram.org", urlopen=urllib.request.urlopen, sleep=time.sleep,
                 log=print, now=time.time, queue_size=100, report=None):
        self.token, self.chat_id, self.api = token or "", str(chat_id or ""), api.rstrip("/")
        self.urlopen, self.sleep, self.log, self.now = urlopen, sleep, log, now
        self.report = report or (lambda *a, **k: None)
        self.q, self.last_error, self._thread = queue.Queue(maxsize=queue_size), None, None

    @property
    def configured(self): return bool(self.token and self.chat_id)

    def redact(self, s): return str(s).replace(self.token, "***") if self.token else str(s)

    def send_once(self, text):
        """One delivery attempt -> (ok, error, permanent, retry_after)."""
        body = json.dumps({"chat_id": self.chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}).encode()
        req = urllib.request.Request(f"{self.api}/bot{self.token}/sendMessage", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with self.urlopen(req, timeout=10) as r: data = json.loads(r.read())
            if data.get("ok"): return True, None, False, None
            code, desc, retry = data.get("error_code"), data.get("description", "unknown error"), (data.get("parameters") or {}).get("retry_after")
            return False, self.redact(f"Telegram: {desc}"), code in self.PERMANENT, retry
        except urllib.error.HTTPError as e:
            try: data = json.loads(e.read())
            except (ValueError, OSError): data = {}
            desc = data.get("description") or e.reason or "error"
            return False, self.redact(f"Telegram HTTP {e.code}: {desc}"), e.code in self.PERMANENT, (data.get("parameters") or {}).get("retry_after")
        except (urllib.error.URLError, OSError, ValueError) as e:
            return False, self.redact(f"cannot reach Telegram: {getattr(e, 'reason', e)}"), False, None

    def send_test(self, text):
        ok, err, _, _ = self.send_once(text)
        if ok:
            if self.last_error: self.report("ok", "telegram", "Telegram delivery works again", "The test message was delivered.")
            self.last_error = None
        else:
            self.report("warn", "telegram", "Telegram test message failed", err or "")
            self.last_error = err
        return {"ok": ok, "error": err}

    def enqueue(self, text):
        item = (text, self.now())
        try: self.q.put_nowait(item)
        except queue.Full:
            try: self.q.get_nowait()          # drop the oldest rather than the newest
            except queue.Empty: pass
            self.q.put_nowait(item)
        self.start()

    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._worker, daemon=True); self._thread.start()

    def deliver_next(self, block=True):
        """Deliver one queued message, retrying until it succeeds, fails permanently or gets too old."""
        text, created = self.q.get(block=block)
        attempt = 0
        while True:
            late = self.now() - created
            body = text if late < 90 else text + f"\n<i>(delayed, happened at {fmt_clock(created)})</i>"
            ok, err, permanent, retry_after = self.send_once(body)
            what = html.unescape(re.sub(r"<[^>]+>", "", text)).strip().splitlines()[0][:120] if text.strip() else ""
            if ok:
                if self.last_error: self.report("ok", "telegram", "Telegram delivery recovered", f"Delivered: {what}")
                self.last_error = None; return True
            if err != self.last_error:
                self.log(f"alerts: {err}")
                self.report("warn", "telegram", "Telegram delivery failing",
                            f"{err}\n" + ("Not retrying: this error will not go away by itself." if permanent else "Will keep retrying.") + f"\nMessage: {what}")
            self.last_error = err
            if permanent or late > self.MAX_AGE:
                self.log("alerts: dropping a message that could not be delivered")
                self.report("error", "telegram", "Notification dropped", f"Could not be delivered: {what}\nLast error: {err}"); return False
            self.sleep(retry_after or self.BACKOFF[min(attempt, len(self.BACKOFF) - 1)]); attempt += 1

    def _worker(self):
        while True: self.deliver_next()
