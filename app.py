#!/usr/bin/env python3
"""homelab-ntp - stdlib-only backend for chrony + gpsd. Set DEMO=1 for fake data."""
import json, math, os, random, re, shutil, socket, subprocess, sys, threading, time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PORT = int(os.environ.get("PORT", 8080))
GPSD = (os.environ.get("GPSD_HOST", "127.0.0.1"), int(os.environ.get("GPSD_PORT", 2947)))
POLL = float(os.environ.get("POLL_SECONDS", 2))
# extra browser origins allowed to POST, e.g. "https://ntp.example.lan" (needed behind a reverse proxy that rewrites Host)
ALLOWED_ORIGINS = {o.strip().rstrip("/") for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()}
DEMO = os.environ.get("DEMO") == "1"   # fake data ONLY when explicitly requested
CHRONYC_MISSING = not DEMO and not shutil.which("chronyc")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

state = {"chrony": {}, "gps": {}, "updated": 0, "demo": DEMO}
history = deque(maxlen=2000)  # one point per POLL
lock = threading.Lock()

def log(msg): print(f"[homelab-ntp] {msg}", file=sys.stderr, flush=True)

# ---- chrony output parsing -------------------------------------------------
# `chronyc -c` prints header-less CSV, so columns are positional. Each parser below checks the
# column count and every value it uses, and raises ParseError with a specific message instead of
# silently turning garbage into 0 (which would look like "perfect sync"). Extra trailing columns
# (added by newer chrony versions) are ignored.
class ParseError(Exception): pass

def _clip(row): return ",".join(row)[:160]

def _need(row, cmd, n):
    if len(row) < n:
        raise ParseError(f"chronyc {cmd}: expected at least {n} columns, got {len(row)} ({_clip(row)!r}); unsupported chrony version?")

def _flt(row, i, cmd, what):
    raw = row[i] if i < len(row) else None
    try: v = float(raw)
    except (TypeError, ValueError): raise ParseError(f"chronyc {cmd}: column {i + 1} ({what}) is not a number: {raw!r}") from None
    if not math.isfinite(v): raise ParseError(f"chronyc {cmd}: column {i + 1} ({what}) is not finite: {raw!r}")
    return v

def _int(row, i, cmd, what): return int(_flt(row, i, cmd, what))

def ago_secs(v):
    """Seconds since an event; chrony reports 'never' as -1 (or its uint32 form, 4294967295)."""
    try: n = int(float(v))
    except (TypeError, ValueError): return None
    return n if 0 <= n < 2**31 else None

def clean(v):
    """Replace NaN/Infinity (invalid in JSON, breaks the browser parser) with None."""
    if isinstance(v, float) and not math.isfinite(v): return None
    if isinstance(v, dict): return {k: clean(x) for k, x in v.items()}
    if isinstance(v, list): return [clean(x) for x in v]
    return v

SOURCE_MODES, SOURCE_STATES = set("^=#"), set("*+-?x~")

def parse_tracking(rows):
    if not rows: raise ParseError("chronyc tracking: empty output")
    t = rows[0]; c = "tracking"; _need(t, c, 14)
    return dict(refid=t[1] or t[0], stratum=_int(t, 2, c, "stratum"), offset=_flt(t, 4, c, "system time offset"),
        last_offset=_flt(t, 5, c, "last offset"), rms=_flt(t, 6, c, "RMS offset"), freq_ppm=_flt(t, 7, c, "frequency"),
        skew=_flt(t, 9, c, "skew"), root_delay=_flt(t, 10, c, "root delay"), root_disp=_flt(t, 11, c, "root dispersion"),
        interval=_flt(t, 12, c, "update interval"), leap=t[13])

def parse_sources(rows):
    """Returns (sources, warnings). A malformed row is skipped and reported; the rest are kept."""
    out, warns, c = [], [], "sources"
    for r in rows:
        try:
            _need(r, c, 8)
            if r[0] not in SOURCE_MODES: raise ParseError(f"chronyc {c}: unknown source mode {r[0]!r} ({_clip(r)!r})")
            if r[1] not in SOURCE_STATES: raise ParseError(f"chronyc {c}: unknown source state {r[1]!r} ({_clip(r)!r})")
            if not re.fullmatch(r"[0-7]+", r[5]): raise ParseError(f"chronyc {c}: reach is not octal: {r[5]!r}")
            out.append(dict(mode=r[0], state=r[1], name=r[2], stratum=_int(r, 3, c, "stratum"), poll=_int(r, 4, c, "poll"),
                reach=r[5], lastrx=ago_secs(r[6]), offset=_flt(r, 7, c, "last sample offset"),
                error=_flt(r, 9, c, "error margin") if len(r) > 9 else None))
        except ParseError as e: warns.append(str(e))
    return out, warns

def parse_serverstats(rows):
    if not rows: raise ParseError("chronyc serverstats: empty output")
    s = rows[0]; c = "serverstats"; _need(s, c, 4)
    return dict(ntp_hits=_int(s, 0, c, "NTP packets"), nke_hits=_int(s, 1, c, "NTS-KE connections"),
                cmd_hits=_int(s, 2, c, "command packets"), ntp_drops=_int(s, 3, c, "NTP drops"))

def parse_clients(rows):
    """Columns: host, ntp, ntp_drop, int, intl, last_ntp, cmd, cmd_drop, int, last_cmd."""
    out, warns, c = [], [], "clients"
    for r in rows:
        try:
            _need(r, c, 6)
            out.append(dict(host=r[0], ntp=_int(r, 1, c, "NTP requests"), drops=_int(r, 2, c, "NTP drops"), last=ago_secs(r[5])))
        except ParseError as e: warns.append(str(e))
    return out[:50], warns

def chronyc(*args, numeric=False):
    cmd = " ".join(args)
    try:
        r = subprocess.run(["chronyc", *(["-n"] if numeric else []), "-c", *args], capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"chronyc {cmd} timed out after 5s") from None
    if r.returncode != 0:
        raise RuntimeError(f"chronyc {cmd} failed: " + (r.stdout.strip() or r.stderr.strip() or f"exit code {r.returncode}"))
    return [l.split(",") for l in r.stdout.strip().splitlines() if l.strip()]

def chrony_version():
    try:
        r = subprocess.run(["chronyc", "-v"], capture_output=True, text=True, timeout=3)
        return (r.stdout or r.stderr).strip().splitlines()[0]
    except Exception: return None

def read_chrony():
    """tracking/sources are essential (errors abort the poll); serverstats/clients degrade to warnings."""
    out, warns = {}, []
    out["tracking"] = parse_tracking(chronyc("tracking"))
    out["sources"], w = parse_sources(chronyc("sources")); warns += w
    try: out["server"] = parse_serverstats(chronyc("serverstats"))
    except (ParseError, RuntimeError) as e: out["server"] = {}; warns.append(str(e))
    try: out["clients"], w = parse_clients(chronyc("clients", numeric=True)); warns += w
    except (ParseError, RuntimeError) as e: out["clients"] = []; warns.append(str(e))
    out["warnings"] = list(dict.fromkeys(warns))   # de-duplicated, order kept
    return out

# ---- client names (persisted JSON: {ip: name}) ----
def _data_dir():
    for d in (os.environ.get("DATA_DIR"), "/var/lib/chrony", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")):
        if not d: continue
        try:
            os.makedirs(d, exist_ok=True)
            if os.access(d, os.W_OK): return d
        except OSError: pass
    return "."
NAMES_FILE = os.path.join(_data_dir(), "client-names.json")
names, names_lock = {}, threading.Lock()
try: names.update(json.load(open(NAMES_FILE)))
except (OSError, ValueError): pass

def set_name(host, name):
    host, name = str(host).strip()[:64], " ".join(str(name).split())[:40]
    if not host: raise ValueError("host required")
    with names_lock:
        if name: names[host] = name
        else: names.pop(host, None)
        tmp = NAMES_FILE + ".tmp"
        with open(tmp, "w") as fh: json.dump(names, fh, indent=1, sort_keys=True)
        os.replace(tmp, NAMES_FILE)
        return dict(names)

# ---- GNSS constellation names ----
GNSS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 4: "IMES", 5: "QZSS", 6: "GLONASS", 7: "NavIC"}
def gnss_id(sat):
    g = sat.get("gnssid")
    if g in GNSS: return g
    n = sat.get("PRN") or 0   # fallback: gpsd PRN ranges (older gpsd / non-u-blox receivers)
    for lo, hi, gid in ((1, 32, 0), (33, 63, 1), (64, 96, 6), (120, 158, 1), (173, 182, 4), (193, 202, 5),
                        (201, 237, 3), (301, 336, 2), (401, 437, 3), (501, 518, 7)):
        if lo <= n <= hi: return gid
    return None

# ---- gpsd reader (raw JSON over TCP, no gpsd-clients needed) ----
gps = {}
def gps_loop():
    while True:
        try:
            with socket.create_connection(GPSD, timeout=5) as s:
                if gps.pop("error", None): log("gpsd: reconnected")
                s.sendall(b'?WATCH={"enable":true,"json":true};\n')
                s.settimeout(30)
                buf = b""
                while True:
                    d = s.recv(4096)
                    if not d: break
                    buf += d
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try: m = json.loads(line)
                        except ValueError: continue
                        c = m.get("class")
                        if c == "TPV": gps["tpv"] = m; gps["seen"] = time.time()
                        elif c == "SKY" and "satellites" in m: gps["sky"] = m
                        elif c == "DEVICES": gps["devices"] = m.get("devices", [])
            msg = "gpsd closed the connection"   # reached only when recv() returned b""
            if gps.get("error") != msg: log("gpsd: " + msg)
            gps["error"] = msg
        except Exception as e:
            msg = f"cannot read from gpsd at {GPSD[0]}:{GPSD[1]}: {e}"
            if gps.get("error") != msg: log("gpsd: " + msg)
            gps["error"] = msg
        time.sleep(3)

def _angle(v, lo, hi):
    """Valid finite angle within [lo, hi], else None (receivers occasionally report junk or omit it)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi else None

def gps_snapshot():
    if "tpv" not in gps: return {"connected": False, "error": gps.get("error", "waiting for data from gpsd")}
    t, sky = gps["tpv"], gps.get("sky", {})
    sats = [dict(prn=s.get("PRN"), el=_angle(s.get("el"), -90, 90), az=_angle(s.get("az"), 0, 360), snr=s.get("ss", 0), used=bool(s.get("used")),
                 gnss=gnss_id(s), gnss_name=GNSS.get(gnss_id(s), "Unknown")) for s in sky.get("satellites", [])]
    return clean(dict(connected=True, mode=t.get("mode", 0), lat=t.get("lat"), lon=t.get("lon"), alt=t.get("altMSL", t.get("alt")),
        speed=t.get("speed"), time=t.get("time"), epx=t.get("epx"), epy=t.get("epy"), ept=t.get("ept"),
        hdop=sky.get("hdop"), pdop=sky.get("pdop"), used=sum(s["used"] for s in sats), seen=len(sats),
        sats=sats, age=time.time() - gps.get("seen", 0), error=gps.get("error")))

# ---- demo data ----
def demo():
    t = time.time(); ph = t / 40
    off = 2.2e-6 * math.sin(ph) + random.gauss(0, 4e-7)
    mix = [0] * 6 + [2] * 4 + [6] * 3 + [3] * 3 + [1]
    sats = [dict(prn=i + 1, el=round(max(5, min(88, random.Random(i).randint(10, 80) + 6 * math.sin(ph / 6 + i))), 1),
                 az=round((random.Random(i + 40).randint(0, 359) + t * 0.02 * (1 + i % 3)) % 360, 1),
                 snr=max(0, int(32 + 10 * math.sin(i + ph / 3))), used=i % 4 != 3, gnss=g, gnss_name=GNSS[g]) for i, g in enumerate(mix)]
    ch = dict(tracking=dict(refid="GPS", stratum=1, offset=off, last_offset=off, rms=9e-7, freq_ppm=-4.213 + 0.01 * math.sin(ph),
              skew=0.012, root_delay=1.2e-4, root_disp=2.1e-4, interval=16, leap="Normal"),
        sources=[dict(mode="#", state="*", name="GPS", stratum=0, poll=4, reach="377", lastrx=3, offset=off, error=1e-4),
                 dict(mode="^", state="+", name="time.cloudflare.com", stratum=3, poll=6, reach="377", lastrx=21, offset=2.1e-4, error=2e-3),
                 dict(mode="^", state="+", name="time.google.com", stratum=1, poll=6, reach="377", lastrx=40, offset=-1.4e-4, error=1.8e-3),
                 dict(mode="^", state="-", name="ntp1.us.pool.example", stratum=2, poll=7, reach="376", lastrx=88, offset=9.0e-4, error=5e-3)],
        server=dict(ntp_hits=int(t % 100000), nke_hits=12, cmd_hits=int(t % 5000), ntp_drops=0),
        clients=[dict(host=h, ntp=n, drops=0, last=l) for h, n, l in [("192.168.1.20", 8421, 31), ("192.168.1.31", 3302, 58), ("10.0.0.7", 118, 412)]])
    g = dict(connected=True, mode=3, lat=4.6919, lon=73.0, alt=2.1, speed=0.0, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             epx=3.2, epy=3.8, ept=0.005, hdop=0.9, pdop=1.6, used=sum(s["used"] for s in sats), seen=len(sats), sats=sats, age=0.4)
    return ch, g

def set_error(msg):
    """Record a backend error (keeps the time it started) and log it once per distinct message."""
    with lock:
        if state.get("error") != msg: log("ERROR: " + msg)
        if not state.get("error"): state["error_since"] = time.time()
        state["error"] = msg

def poll_once():
    if CHRONYC_MISSING:
        return set_error("chronyc not found on PATH. Install chrony, or set DEMO=1 to preview the UI with fake data.")
    try:
        ch, g = demo() if DEMO else (read_chrony(), gps_snapshot())
    except Exception as e:
        return set_error(str(e) or e.__class__.__name__)
    with lock:
        if state.get("error"): log(f"recovered after {time.time() - state['error_since']:.0f}s")
        state.update(chrony=ch, gps=g, updated=time.time(), error=None, error_since=None)
        tr = ch["tracking"]
        history.append([round(time.time(), 1), tr["offset"] * 1e6, tr["freq_ppm"]])

def poller():
    while True:
        poll_once()
        time.sleep(POLL)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers()
        self.wfile.write(body)
    def csrf_problem(self):
        """Returns (status, message) if a state-changing request looks cross-site, else None."""
        ct = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ct != "application/json":   # blocks cross-site <form> posts; JSON from another origin needs a CORS preflight we never grant
            return 415, "Content-Type must be application/json"
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return 403, "cross-site request blocked"
        origin = self.headers.get("Origin")   # browsers always send Origin on cross-origin POSTs; curl/scripts send none
        if origin is not None:
            same = urlparse(origin).netloc and urlparse(origin).netloc == self.headers.get("Host")
            if not (same or origin.rstrip("/") in ALLOWED_ORIGINS):
                return 403, "origin not allowed"
        return None

    def do_POST(self):
        if self.path.split("?")[0] != "/api/clients/name": return self.send(404, b"not found", "text/plain")
        bad = self.csrf_problem()
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 4096: raise ValueError("too large")
            b = json.loads(self.rfile.read(n))
            out = set_name(b["host"], b.get("name", ""))
            self.send(200, json.dumps({"names": out}).encode(), "application/json")
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, json.dumps({"error": str(e)}).encode(), "application/json")
    def do_GET(self):
        try: self.route_get()
        except Exception as e:
            log(f"GET {self.path} failed: {e!r}")
            try: self.send(500, json.dumps({"error": f"internal error: {e}"}).encode(), "application/json")
            except OSError: pass
    def route_get(self):
        p = self.path.split("?")[0]
        if p == "/api/status":
            with lock: body = json.dumps({**state, "history": list(history)[-600:], "names": dict(names)}).encode()
            return self.send(200, body, "application/json")
        if p == "/healthz": return self.send(200, b"ok", "text/plain")
        if p in ("/", "/index.html"):
            return self.send(200, open(os.path.join(STATIC, "index.html"), "rb").read(), "text/html; charset=utf-8")
        self.send(404, b"not found", "text/plain")

if __name__ == "__main__":
    threading.Thread(target=poller, daemon=True).start()
    if not DEMO: threading.Thread(target=gps_loop, daemon=True).start()
    if CHRONYC_MISSING:
        print("ERROR: chronyc not found on PATH; the dashboard will show an error instead of data. Set DEMO=1 for fake data.", file=sys.stderr, flush=True)
    if not DEMO and not CHRONYC_MISSING:
        state["chrony_version"] = chrony_version()
        print(f"using {state['chrony_version'] or 'chronyc (unknown version)'}", flush=True)
    print(f"homelab-ntp on :{PORT} (demo={DEMO})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
