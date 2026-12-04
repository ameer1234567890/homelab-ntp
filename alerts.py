"""Telegram alerts for homelab-ntp (stdlib only).

Three parts, each testable on its own:
  evaluate()  turns the dashboard's current state into "which problems exist right now"
  Alerts      debounces that into problem / reminder / recovered messages, remembers what is active across restarts
  Telegram    delivers messages: queued, retried with backoff (the internet may be down exactly when sync is lost)
"""
import html, json, math, os, queue, threading, time, urllib.error, urllib.request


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


def fmt_dur(sec):
    sec = int(max(0, sec))
    if sec < 60: return f"{sec}s"
    if sec < 3600: return f"{sec // 60}m {sec % 60}s"
    return f"{sec // 3600}h {sec % 3600 // 60}m"


# ------------------------------------------------------------------ conditions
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
    if (g.get("age") or 0) > 15: return f"no GPS updates for {int(g['age'])}s"
    if (g.get("mode") or 0) < 2: return f"no fix ({g.get('used', 0)} of {g.get('seen', 0)} satellites used)"
    return None


def evaluate(snap, monitored, gps_expected):
    """-> (conditions, info, evaluated) or None when there is nothing to judge yet.
    conditions: {key: problem text or None}; keys are 'sync', 'gps', 'falseticker:<source>'.
    evaluated: categories that were actually judged this time; the rest must be left untouched."""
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
    if "falseticker" in monitored:
        evaluated.add("falseticker")
        for s in sources:
            if s.get("state") == "x":
                label = s.get("display") or s["name"]          # friendly name, plus the IP so you can tell pool members apart
                if s.get("ip") and s["ip"] != label: label += f" ({s['ip']})"
                conds[f"falseticker:{label}"] = (f"chrony excluded it from time selection: its offset ({fmt_offset(s.get('offset', 0))}) "
                                                     "disagrees with the other sources.")
    return conds, info, evaluated


# ------------------------------------------------------------------ alert state machine
def _titles(key):
    cat, _, arg = key.partition(":")
    return {"sync": ("Time sync lost", "Time sync restored"), "gps": ("GPS fix lost", "GPS fix restored"),
            "falseticker": (f"Falseticker: {arg}", f"Source agrees again: {arg}")}.get(cat, (key, key))


class Alerts:
    """A problem is announced only after it has lasted `after` seconds, and its recovery only after it has been gone for
    `recover_after`; both stop flapping. Nothing is judged during the first `grace` seconds after start (sync and the first
    GPS fix legitimately take a while). Active alerts are saved to `store`, so a restart neither repeats them nor loses
    the 'resolved' message."""
    def __init__(self, send, name, after=60, recover_after=30, grace=600, repeat=0, url="", store=None, log=print, now=time.time):
        self.send, self.name, self.after, self.recover_after, self.grace, self.repeat = send, name, after, recover_after, grace, repeat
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
            os.replace(tmp, self.store)
        except OSError as e: self.log(f"alerts: cannot save state: {e}")

    def _msg(self, icon, head, detail, extra=""):
        text = f"{icon} <b>{html.escape(self.name)}</b> · {html.escape(head)}"
        if detail: text += f"\n{html.escape(detail)}"
        if extra: text += f"\n{html.escape(extra)}"
        if self.url: text += f'\n<a href="{html.escape(self.url, quote=True)}">Open dashboard</a>'
        return text

    def active(self):
        with self.lock:
            return [dict(key=k, title=_titles(k)[0], detail=v["text"], since=v["began"]) for k, v in self.keys.items() if v["active"]]

    def update(self, conds, info=None, evaluated=None, now=None):
        now, info, changed = now or self.now(), info or {}, False
        if now - self.t0 < self.grace: return
        with self.lock:
            for key in set(conds) | set(self.keys):
                if evaluated is not None and key.partition(":")[0] not in evaluated: continue   # not judged this time
                msg = conds.get(key)
                st = self.keys.setdefault(key, dict(began=None, active=False, sent_at=0, clear_since=None, text=""))
                bad_title, ok_title = _titles(key)
                if msg:
                    st["clear_since"], st["text"] = None, msg
                    if st["began"] is None: st["began"] = now
                    if not st["active"] and now - st["began"] >= self.after:
                        st["active"], st["sent_at"], changed = True, now, True
                        self.send(self._msg("🔴", bad_title, msg))
                    elif st["active"] and self.repeat and now - st["sent_at"] >= self.repeat:
                        st["sent_at"] = now
                        self.send(self._msg("🔴", "Still: " + bad_title, msg, f"Ongoing for {fmt_dur(now - st['began'])}."))
                elif st["active"]:
                    if st["clear_since"] is None: st["clear_since"] = now
                    if now - st["clear_since"] >= self.recover_after:
                        self.send(self._msg("🟢", ok_title, info.get(key.partition(":")[0], ""), f"Resolved after {fmt_dur(now - st['began'])}."))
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
                 log=print, now=time.time, queue_size=100):
        self.token, self.chat_id, self.api = token or "", str(chat_id or ""), api.rstrip("/")
        self.urlopen, self.sleep, self.log, self.now = urlopen, sleep, log, now
        self.q, self.last_error, self.last_sent, self._thread = queue.Queue(maxsize=queue_size), None, None, None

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
        if ok: self.last_sent, self.last_error = self.now(), None
        else: self.last_error = err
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
            body = text if late < 90 else text + f"\n<i>(delayed, happened at {time.strftime('%H:%M:%S', time.gmtime(created))} UTC)</i>"
            ok, err, permanent, retry_after = self.send_once(body)
            if ok:
                self.last_sent, self.last_error = self.now(), None; return True
            if err != self.last_error: self.log(f"alerts: {err}")
            self.last_error = err
            if permanent or late > self.MAX_AGE:
                self.log("alerts: dropping a message that could not be delivered"); return False
            self.sleep(retry_after or self.BACKOFF[min(attempt, len(self.BACKOFF) - 1)]); attempt += 1

    def _worker(self):
        while True: self.deliver_next()
