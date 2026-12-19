#!/usr/bin/env python3
"""homelab-ntp - stdlib-only backend for chrony + gpsd. Set DEMO=1 for fake data."""
import hmac, ipaddress, json, math, os, random, re, shutil, signal, socket, subprocess, sys, threading, time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
import alerts, events, served, sourcehistory, sourcenames

PORT = int(os.environ.get("PORT", 8080))
GPSD = (os.environ.get("GPSD_HOST", "127.0.0.1"), int(os.environ.get("GPSD_PORT", 2947)))
POLL = float(os.environ.get("POLL_SECONDS", 2))
# extra browser origins allowed to POST, e.g. "https://ntp.example.lan" (needed behind a reverse proxy that rewrites Host)
ALLOWED_ORIGINS = {o.strip().rstrip("/") for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()}
DEMO = os.environ.get("DEMO") == "1"   # fake data ONLY when explicitly requested
def _clean(name, pattern, limit):
    """An environment value that must match `pattern` and fit in `limit` characters (it ends up on the page and in links);
    empty if not. Never truncated: half a tag would be a wrong version."""
    v = os.environ.get(name, "").strip()
    return v if len(v) <= limit and re.fullmatch(pattern, v) else ""
VERSION = {"version": _clean("APP_VERSION", r"[A-Za-z0-9][A-Za-z0-9._+-]*", 64) or "dev",       # the git tag, or dev-<commit>, from the build
           "commit": _clean("GIT_SHA", r"[0-9a-fA-F]{7,40}", 40).lower()[:7],
           "repo": _clean("GIT_REPO", r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", 100)}                  # owner/name, for the footer's links
GPS_ENABLED = os.environ.get("GPS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")   # off: no gpsd, no GPS panels, no GPS alerts
CHRONYC_MISSING = not DEMO and not shutil.which("chronyc")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
ASSETS = {"/icon.svg": ("icon.svg", "image/svg+xml"), "/favicon.svg": ("favicon.svg", "image/svg+xml"),
          "/favicon.ico": ("favicon.ico", "image/x-icon"), "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
          "/icon-512.png": ("icon-512.png", "image/png")}

state = {"chrony": {}, "gps": {} if GPS_ENABLED else {"disabled": True}, "gps_enabled": GPS_ENABLED, "updated": 0, "demo": DEMO}
lock = threading.Lock()

def log(msg): print(f"[homelab-ntp] {msg}", file=sys.stderr, flush=True)

def _env_ms(name, default):
    """A positive, finite number of milliseconds from the environment; the default (and a log line) if it is blank or not one."""
    raw = os.environ.get(name, "").strip()
    if not raw: return default
    try: v = float(raw)
    except ValueError: v = float("nan")
    if not math.isfinite(v) or v <= 0:
        log(f"{name}={raw!r} is not a positive number of milliseconds; using {default:g}"); return default
    return v
# How far the clock may be off before the dashboard's sync status turns amber (WARN) and red (BAD).
SYNC_WARN_MS, SYNC_BAD_MS = _env_ms("SYNC_WARN_MS", 1.0), _env_ms("SYNC_BAD_MS", 100.0)
if SYNC_WARN_MS >= SYNC_BAD_MS:
    log(f"SYNC_WARN_MS ({SYNC_WARN_MS:g}) must be below SYNC_BAD_MS ({SYNC_BAD_MS:g}); using the defaults 1 and 100")
    SYNC_WARN_MS, SYNC_BAD_MS = 1.0, 100.0

# ---- optional password for every change made from the dashboard ----
# EDIT_PASSWORD (or EDIT_PASSWORD_FILE for a Docker secret) protects renaming/deleting clients, renaming time sources and the Telegram
# test message. Unset = open, as before. The UI sends it in the X-Edit-Password header, percent-encoded so any characters survive.
EDIT_PASSWORD = alerts.secret("EDIT_PASSWORD")
# Guessing is limited per client address, so one device (or someone on the same network) cannot lock the others out:
AUTH_MAX_FAILS, AUTH_WINDOW = 5, 60            # this many wrong guesses from one address within this many seconds lock that address for the rest of the window
AUTH_GLOBAL_MAX = 30                           # backstop against guessing from many addresses at once: this many wrong guesses in total lock everyone for the window
_auth_fails, _auth_all, _auth_lock = {}, deque(), threading.Lock()   # address -> recent wrong-guess times; all wrong-guess times (bounds the dict above to AUTH_GLOBAL_MAX entries)

def client_key(addr):
    """Who a request counts as for lockouts: the IP address, an IPv6 address as its /64 (privacy addresses rotate inside one), IPv4-mapped IPv6 as the IPv4 address."""
    try: ip = ipaddress.ip_address(str(addr).split("%")[0])
    except ValueError: return str(addr)
    if ip.version == 6: return str(ip.ipv4_mapped) if ip.ipv4_mapped else str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)

def _auth_reset():
    with _auth_lock: _auth_fails.clear(); _auth_all.clear()

def password_problem(header, client="-"):
    """None if the request may proceed, else (status, message). Constant-time compare. After AUTH_MAX_FAILS wrong guesses from one
    address that address is locked out (even for the right password) for the rest of the window; AUTH_GLOBAL_MAX wrong guesses in total lock everyone."""
    if not EDIT_PASSWORD: return None
    given, key, note = unquote(header or ""), client_key(client), None
    with _auth_lock:
        now = time.time()
        while _auth_all and now - _auth_all[0] > AUTH_WINDOW: _auth_all.popleft()
        for k in list(_auth_fails):
            d = _auth_fails[k]
            while d and now - d[0] > AUTH_WINDOW: d.popleft()
            if not d: del _auth_fails[k]
        mine = _auth_fails.get(key)
        if mine and len(mine) >= AUTH_MAX_FAILS: return 429, f"too many wrong passwords from this address; try again in {int(AUTH_WINDOW - (now - mine[0])) + 1}s"
        if len(_auth_all) >= AUTH_GLOBAL_MAX: return 429, f"too many wrong passwords across the network; try again in {int(AUTH_WINDOW - (now - _auth_all[0])) + 1}s"
        if given and hmac.compare_digest(given.encode(), EDIT_PASSWORD.encode()):
            _auth_fails.pop(key, None); return None           # the right password clears that address's count
        if given:                                              # an absent password is not a guess (the UI asks before sending)
            d = _auth_fails.setdefault(key, deque()); d.append(now); _auth_all.append(now)
            if len(d) == AUTH_MAX_FAILS: note = ("Repeated wrong passwords", f"{key} entered a wrong password {AUTH_MAX_FAILS} times within {AUTH_WINDOW}s. Changes from that address are blocked for the rest of the window.")
            elif len(_auth_all) == AUTH_GLOBAL_MAX: note = ("Many wrong passwords across the network", f"{AUTH_GLOBAL_MAX} wrong passwords within {AUTH_WINDOW}s from {len(_auth_fails)} address(es), the latest being {key}. All changes are blocked for the rest of the window.")
        out = (401, "wrong password" if given else "password required")
    if note:
        log(f"auth: {note[1]}"); record("warn", "security", *note)
    return out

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

def parse_sourcestats(rows):
    """Per-source regression stats, keyed by source name. Columns: name, np, nr, span, freq_ppm, skew_ppm, offset, std_dev.
    Returns (stats_by_name, warnings); bad rows are skipped and reported."""
    out, warns, c = {}, [], "sourcestats"
    for r in rows:
        try:
            _need(r, c, 8)
            out[r[0]] = dict(np=_int(r, 1, c, "samples"), span=_flt(r, 3, c, "span"), freq_ppm=_flt(r, 4, c, "frequency"),
                             skew_ppm=_flt(r, 5, c, "frequency skew"), std_dev=_flt(r, 7, c, "standard deviation"))
        except ParseError as e: warns.append(str(e))
    return out, warns

def parse_activity(rows):
    """Columns: online, offline, burst_online, burst_offline, unresolved (sources whose DNS name has not resolved yet)."""
    if not rows: raise ParseError("chronyc activity: empty output")
    a = rows[0]; c = "activity"; _need(a, c, 5)
    return dict(online=_int(a, 0, c, "online"), offline=_int(a, 1, c, "offline"), burst_online=_int(a, 2, c, "burst online"),
                burst_offline=_int(a, 3, c, "burst offline"), unresolved=_int(a, 4, c, "unresolved"))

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
    return out, warns                       # every client chrony lists; busiest() picks which ones to show

CLIENT_LIMIT = 50                           # rows sent to the page; a pool server has thousands of clients

def busiest(clients, limit=CLIENT_LIMIT):
    """The `limit` busiest clients, busiest first: most requests, then most drops, then most recently heard from, then address
    (so the order is stable between polls). chrony lists clients in its own table order, which says nothing about traffic."""
    return sorted(clients, key=lambda c: (-c["ntp"], -c["drops"], c["last"] if c["last"] is not None else float("inf"), c["host"]))[:limit]

def chronyc(*args, numeric=False, original=False):
    """numeric: print IP addresses (-n, no slow reverse DNS). original: print names as written in chrony.conf (-N)."""
    cmd = " ".join(args)
    try:
        r = subprocess.run(["chronyc", *(["-n"] if numeric else []), *(["-N"] if original else []), "-c", *args], capture_output=True, text=True, timeout=5)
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

HOST_CACHE, HOSTS_AT, HOSTS_BACKOFF = {}, [0.0], [0.0]   # source IP -> name from chrony.conf (`chronyc -N`, chrony >= 4.0)

def source_hosts(rows):
    """Names from chrony.conf for the sources in `rows` (parsed `chronyc -n -c sources`). `-N` is only asked for when a source
    is new to us, and otherwise every minute; the answer is cached, so a failed or racy lookup never loses names.
    If chronyc refuses (too old, or denied) we stop asking for a minute instead of retrying on every poll."""
    now = time.time()
    ips = [r[2] for r in rows if len(r) > 2 and sourcenames.is_ip(r[2])]
    if (any(ip not in HOST_CACHE for ip in ips) or now - HOSTS_AT[0] > 60) and now >= HOSTS_BACKOFF[0]:
        try:
            mapping = sourcenames.join_names(rows, chronyc("sources", original=True))
            if mapping is not None: HOST_CACHE.update(mapping); HOSTS_AT[0] = now   # None: sources changed in between, retry next poll
        except RuntimeError: HOSTS_BACKOFF[0] = now + 60; HOSTS_AT[0] = now
        if len(HOST_CACHE) > 200:
            for k in [k for k in HOST_CACHE if k not in ips]: del HOST_CACHE[k]
    return HOST_CACHE

def read_chrony():
    """tracking/sources are essential (errors abort the poll); sourcestats/activity/serverstats/clients degrade to warnings."""
    out, warns = {}, []
    out["tracking"] = parse_tracking(chronyc("tracking", numeric=True))
    rows = chronyc("sources", numeric=True)
    out["sources"], w = parse_sources(rows); warns += w
    hosts = source_hosts(rows)
    for src in out["sources"]: src["host"] = hosts.get(src["name"], src["name"])
    try: stats, w = parse_sourcestats(chronyc("sourcestats", numeric=True)); warns += w
    except (ParseError, RuntimeError) as e: stats = {}; warns.append(str(e))
    for src in out["sources"]: src["stats"] = stats.get(src["name"])        # None until chrony has stats for it
    try: out["activity"] = parse_activity(chronyc("activity"))
    except (ParseError, RuntimeError) as e: out["activity"] = {}; warns.append(str(e))
    try: out["server"] = parse_serverstats(chronyc("serverstats"))
    except (ParseError, RuntimeError) as e: out["server"] = {}; warns.append(str(e))
    try: out["clients"], w = parse_clients(chronyc("clients", numeric=True)); warns += w
    except (ParseError, RuntimeError) as e: out["clients"] = []; warns.append(str(e))
    out["warnings"] = list(dict.fromkeys(warns))   # de-duplicated, order kept
    return out

# ---- client names and deletions (persisted JSON) ----
def _data_dir():
    for d in (os.environ.get("DATA_DIR"), "/var/lib/chrony", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")):
        if not d: continue
        try:
            os.makedirs(d, exist_ok=True)
            if os.access(d, os.W_OK): return d
        except OSError: pass
    return "."
NAMES_FILE = os.path.join(_data_dir(), "client-names.json")            # {ip: name}
BASELINES_FILE = os.path.join(_data_dir(), "client-baselines.json")    # {ip: {ntp, drops, srv, t}} for deleted clients
SOURCE_NAMES_FILE = os.path.join(_data_dir(), "source-names.json")      # {key: custom name} for time sources
names, baselines, source_names, names_lock = {}, {}, {}, threading.Lock()

def _is_int(v): return isinstance(v, int) and not isinstance(v, bool)
def _valid_name(v): return isinstance(v, str)
def _valid_baseline(v):
    return isinstance(v, dict) and _is_int(v.get("ntp")) and _is_int(v.get("drops")) and (v.get("srv") is None or _is_int(v.get("srv"))) \
        and isinstance(v.get("t"), (int, float))

def _load_dict(path, valid):
    try:
        with open(path) as fh: d = json.load(fh)
    except (OSError, ValueError): return {}
    return {k: v for k, v in d.items() if isinstance(k, str) and valid(v)} if isinstance(d, dict) else {}

def _atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh: json.dump(obj, fh, indent=1, sort_keys=True)
    os.replace(tmp, path)

def _persist():   # caller holds names_lock
    _atomic_write(NAMES_FILE, names); _atomic_write(BASELINES_FILE, baselines); _atomic_write(SOURCE_NAMES_FILE, source_names)

names.update(_load_dict(NAMES_FILE, _valid_name))
baselines.update(_load_dict(BASELINES_FILE, _valid_baseline))
source_names.update(_load_dict(SOURCE_NAMES_FILE, _valid_name))
for _h in [h for h, b in baselines.items() if b["t"] < time.time() - 90 * 86400]: del baselines[_h]   # forget stale tombstones

def _transaction(mutate):
    """Apply `mutate` to names/baselines and save them. If saving fails, restore the previous in-memory state, so the
    dashboard never shows a change (a hidden client, a new name) that was not actually stored. Caller holds names_lock."""
    old = [(d, dict(d)) for d in (names, baselines, source_names)]
    try:
        result = mutate(); _persist(); return result
    except OSError:
        for d, saved in old: d.clear(); d.update(saved)
        raise

def set_name(host, name):
    host, name = str(host).strip()[:64], " ".join(str(name).split())[:40]
    if not host: raise ValueError("host required")
    def mutate():
        if name: names[host] = name
        else: names.pop(host, None)
        return dict(names)
    with names_lock: return _transaction(mutate)

def set_source_name(key, name):
    key, name = str(key).strip()[:128], " ".join(str(name).split())[:40]
    if not key: raise ValueError("key required")
    def mutate():
        if name: source_names[key] = name
        else: source_names.pop(key, None)
        return dict(source_names)
    with names_lock: return _transaction(mutate)

def decorate_chrony(ch):
    """Copy of chrony's data with friendly source names applied (display/key/ip per source, ref_display for the reference)."""
    if not ch.get("sources") and not ch.get("tracking"): return ch
    with names_lock: overrides = dict(source_names)
    srcs = sourcenames.decorate(ch.get("sources") or [], overrides)
    out = {**ch, "sources": srcs}
    t = ch.get("tracking")
    if t:
        ref = next((x for x in srcs if x["name"] == t.get("refid")), None)
        out["tracking"] = {**t, "ref_display": ref["display"] if ref else None}
    return out

# Deleting a client. chronyd keeps its client log in memory and can only reset it for ALL clients (`chronyc clients -r`),
# never for one address. So a per-client delete removes the name and records a baseline of the client's current counters;
# the client is then hidden, and shown again (counting from zero) only once it makes new requests.
def _chrony_snapshot():
    with lock:
        ch = state.get("chrony") or {}
        return list(ch.get("clients", [])), (ch.get("server") or {}).get("ntp_hits")

def _baseline(c, srv): return dict(ntp=c["ntp"], drops=c["drops"], srv=srv, t=round(time.time(), 1))

def forget_client(host):
    host = str(host).strip()[:64]
    if not host: raise ValueError("host required")
    clients, srv = _chrony_snapshot()
    cur = next((c for c in clients if c["host"] == host), None)
    def mutate():
        had_name = names.pop(host, None) is not None
        if cur: baselines[host] = _baseline(cur, srv)
        return dict(names=dict(names), hidden=cur is not None, removed_name=had_name)
    with names_lock: return _transaction(mutate)

def forget_all():
    """Remove every name and reset every client's statistics: in chrony itself when possible, else only in the dashboard."""
    clients, srv = _chrony_snapshot()
    reset, err = False, None
    if not DEMO:
        try: chronyc("clients", "-r", numeric=True); reset = True      # needs chrony >= 3.4
        except (RuntimeError, OSError) as e: err = str(e)
    def mutate():
        removed = len(names); names.clear(); baselines.clear()
        if not reset: baselines.update({c["host"]: _baseline(c, srv) for c in clients})
        return removed
    with names_lock: removed = _transaction(mutate)
    if reset:
        with lock:                                                       # don't flash the old rows until the next poll
            if state.get("chrony"): state["chrony"]["clients"] = []
    return dict(names={}, cleared=len(clients), removed_names=removed, chrony_reset=reset, chrony_error=err)

def visible_clients(clients, srv_now):
    """Applies deletions: hides deleted clients and shows only the requests made since deletion."""
    out, stale = [], []
    with names_lock:
        for c in clients:
            n, d, b = c["ntp"], c["drops"], baselines.get(c["host"])
            if b:
                if n < b["ntp"] or d < b["drops"] or (srv_now is not None and b.get("srv") is not None and srv_now < b["srv"]):
                    stale.append(c["host"])             # chronyd's counters restarted or were reset, the old baseline no longer applies
                else: n, d = n - b["ntp"], d - b["drops"]
            if n == 0 and d == 0: continue              # nothing (left) to show
            out.append({**c, "ntp": n, "drops": d})
        if stale:
            for h in stale: baselines.pop(h, None)
            try: _persist()
            except OSError as e: log(f"cannot save client data: {e}")
    return out

# ---- offset history: down-sampled, persisted ----
def _env_num(name, default, lo=1):
    try: return max(lo, int(float(os.environ.get(name, default))))
    except ValueError: return default
def _env_float(name, default, lo):
    """A finite number of at least `lo` from the environment; the default (and a log line) if it is blank or not one."""
    raw = os.environ.get(name, "").strip()
    if not raw: return default
    try: v = float(raw)
    except ValueError: v = float("nan")
    if not math.isfinite(v) or v < lo:
        log(f"{name}={raw!r} is not a number of at least {lo:g}; using {default:g}"); return default
    return v
HISTORY_INTERVAL = _env_num("HISTORY_INTERVAL", 10)               # seconds per stored sample
HISTORY_PERSIST = os.environ.get("HISTORY_PERSIST", "1") != "0"
HIST_RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600}
RETENTION = max(HIST_RANGES.values())

class History:
    """One sample per `interval` s: (t, mean_us, min_us, max_us, mean_ppm); the min/max keep short spikes visible
    after averaging. Persisted as JSON lines: appended in batches (flush()). Samples older than `retention` are dropped from
    memory and, within COMPACT_EVERY seconds, from the file too (the file is rewritten without them; also at startup)."""
    COMPACT_EVERY = 900          # seconds: how often a file holding expired samples is rewritten without them
    def __init__(self, path, interval, retention=RETENTION):
        self.path, self.interval, self.retention = path, interval, retention
        self.samples, self.pending, self.file_lines, self.acc = deque(), [], 0, None
        self.last_compact = 0.0   # on the data's own timeline (not the wall clock), so it is deterministic in tests
        self.lock = threading.Lock()

    def load(self, now=None):
        now, keep, bad = now or time.time(), [], 0
        if self.path:
            try:
                with open(self.path) as fh:
                    for line in fh:
                        self.file_lines += 1
                        try:
                            r = json.loads(line)
                            if not (isinstance(r, list) and len(r) == 5 and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in r)): raise ValueError
                        except ValueError: bad += 1; continue
                        if r[0] >= now - self.retention: keep.append(tuple(r))
            except OSError: pass
        if bad: log(f"history: ignored {bad} unreadable line(s) in {self.path}")
        keep.sort(); self.samples.extend(keep); self.last_compact = now
        if self.path and self.file_lines > len(keep):       # expired or unreadable lines: clear them from the file right away
            with self.lock:
                try: self._rewrite()
                except OSError as e: log(f"history: cannot clean {self.path}: {e}")
        return len(keep)

    def add(self, t, off_us, ppm):
        with self.lock:
            if self.acc and t - self.acc[0] >= self.interval: self._finish()
            if self.acc is None: self.acc = [t, 0, 0.0, off_us, off_us, 0.0, 0.0]   # start, n, sum_off, lo, hi, sum_ppm, sum_t
            a = self.acc; a[1] += 1; a[2] += off_us; a[3] = min(a[3], off_us); a[4] = max(a[4], off_us); a[5] += ppm; a[6] += t

    def _finish(self):                                      # caller holds the lock
        a, self.acc = self.acc, None
        if not a or not a[1]: return
        smp = (round(a[6] / a[1], 1), round(a[2] / a[1], 3), round(a[3], 3), round(a[4], 3), round(a[5] / a[1], 4))
        self.samples.append(smp); self.pending.append(smp)
        while self.samples and self.samples[0][0] < smp[0] - self.retention: self.samples.popleft()

    def _lines(self, rows): return "".join(json.dumps(list(r), separators=(",", ":")) + "\n" for r in rows)

    def flush(self, now=None):
        """Write pending samples. `now` (the real time, from the poller) also expires old samples when no new ones arrive."""
        with self.lock: self._flush(now)

    def _trim(self, ref):                                   # caller holds the lock
        while self.samples and self.samples[0][0] < ref - self.retention: self.samples.popleft()

    def _rewrite(self):                                     # caller holds the lock: the file becomes exactly the samples in memory
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh: fh.write(self._lines(self.samples)); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, self.path); self.file_lines = len(self.samples)

    def _flush(self, now=None):
        ref = now if now is not None else (self.samples[-1][0] if self.samples else None)
        if ref is not None: self._trim(ref)
        if not self.path: self.pending.clear(); return
        try:
            total = self.file_lines + len(self.pending)
            expired = total - len(self.samples)             # lines on disk whose samples have left the retention window
            if total > 1.25 * max(1, int(self.retention / self.interval)) or (ref is not None and expired > 0 and ref - self.last_compact >= self.COMPACT_EVERY):
                self._rewrite(); self.last_compact = ref if ref is not None else self.last_compact
                self.pending.clear()
            elif self.pending:
                with open(self.path, "a") as fh: fh.write(self._lines(self.pending))
                self.file_lines += len(self.pending)
            self.pending.clear()
        except OSError as e:
            log(f"history: cannot write {self.path}: {e}")
            del self.pending[:-5000]                         # never grow without bound if the disk is unwritable

    def close(self):
        with self.lock: self._finish(); self._flush()

    def query(self, span, max_points=500, now=None):
        """Samples of the last `span` s, averaged into buckets so at most ~max_points are returned."""
        now = now or time.time()
        bucket = max(self.interval, math.ceil(span / max_points / self.interval) * self.interval)
        with self.lock: rows = [r for r in self.samples if r[0] >= now - span]
        out, cur = [], None
        def emit(c): out.append([round(c[6] / c[1], 1), round(c[2] / c[1], 3), c[3], c[4], round(c[5] / c[1], 4)])
        for t, m, lo, hi, f in rows:
            k = int(t // bucket)
            if cur and cur[0] == k: cur[1] += 1; cur[2] += m; cur[3] = min(cur[3], lo); cur[4] = max(cur[4], hi); cur[5] += f; cur[6] += t
            else:
                if cur: emit(cur)
                cur = [k, 1, m, lo, hi, f, t]
        if cur: emit(cur)
        return dict(span=span, now=round(now, 1), interval=self.interval, bucket=bucket, points=out)

def _mount_point(path, mountinfo="/proc/self/mountinfo"):
    """The mount point of the filesystem holding `path` (longest matching entry in mountinfo), or None if it cannot be told."""
    try:
        path, best = os.path.realpath(path), None
        with open(mountinfo) as fh:
            for line in fh:
                f = line.split()
                if len(f) < 5: continue
                mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[4])    # mountinfo escapes spaces etc. as \040
                if (path == mp or path.startswith(mp.rstrip("/") + "/")) and (best is None or len(mp) >= len(best)): best = mp
        return best
    except OSError: return None

def storage_status(path, persist, in_container=None, mountinfo="/proc/self/mountinfo"):
    """Where history lives and whether it outlives the container. durable=False means it sits in the container's own writable
    layer (no volume mounted there), so it survives a restart but not a recreate; None means it cannot be told (not in a container)."""
    d = dict(persist=bool(persist), dir=path, durable=None)
    if not persist: return d
    if in_container is None: in_container = os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")
    if in_container:
        mp = _mount_point(path, mountinfo)
        d["durable"] = None if mp is None else mp != "/"
    return d

HISTORY = History(os.path.join(_data_dir(), "history.jsonl") if HISTORY_PERSIST and not DEMO else None, HISTORY_INTERVAL)
HISTORY_STORAGE = storage_status(_data_dir(), bool(HISTORY.path))
# What each time source reported (one point per measurement chrony took of it), for the per-source chart: the odd one out stands out.
SRCHIST = sourcehistory.SourceHistory(os.path.join(_data_dir(), "source-history.jsonl") if HISTORY_PERSIST and not DEMO else None, RETENTION)

def source_history_payload(span, now=None):
    """SRCHIST.query() plus what the page needs to label each line: a display name (your custom name, a provider, the hostname or the
    IP), the IP, chrony's current state for it, and whether it is still one of chrony's sources."""
    out = SRCHIST.query(span, now=now)
    with lock: ch = dict(state.get("chrony") or {})
    with names_lock: overrides = dict(source_names)
    current = {s["key"]: s for s in sourcenames.decorate(ch.get("sources") or [], overrides)}
    for s in out["series"]:
        c = current.get(s["key"])
        s.update(label=c["display"] if c else (sourcenames.provider_name(s["key"]) or s["key"]), ip=(c or {}).get("ip") or (s["key"] if sourcenames.is_ip(s["key"]) else None),
                 state=c["state"] if c else None, current=bool(c))
    return out
SERVED = served.Served(os.path.join(_data_dir(), "ntp-served.jsonl") if HISTORY_PERSIST and not DEMO else None, log=log)   # requests served, for 1h/24h/7d/30d/Forever

# ---- event log: problems and recoveries, shown in the web UI (see events.py) ----
EVENTS = events.EventLog(None if DEMO or os.environ.get("EVENTS_PERSIST", "1") == "0" else os.path.join(_data_dir(), "events.jsonl"),
                         size=_env_num("EVENT_LOG_SIZE", 500, 10), log=log,
                         flap_window=_env_num("EVENT_FLAP_MINUTES", 30, 0) * 60)      # 0 = never fold repeats
def record(level, kind, title, detail="", key=None):
    """Add to the event log (key: which stream it belongs to, see events.py; default its kind); never raises."""
    try: EVENTS.add(level, kind, title, detail, key=key)
    except Exception as e: log(f"events: {e!r}")

# ---- Telegram alerts (see alerts.py) ----
# The three optional rules have a limit each. Setting a limit is also how you switch its rule on, unless ALERT_ON is given, which then rules alone.
ALERT_OFFSET_MS = _env_ms("ALERT_OFFSET_MS", SYNC_BAD_MS)           # 'offset': clock further than this (ms) from true time; unset = the dashboard's red limit
ALERT_MIN_SATS = _env_num("ALERT_MIN_SATS", alerts.DEFAULT_MIN_SATS, 1)   # 'sats': fewer satellites than this used in the fix
if os.environ.get("ALERT_MIN_SATS", "").strip() and not re.fullmatch(r"\d+(\.0*)?", os.environ["ALERT_MIN_SATS"].strip()):
    log(f"ALERT_MIN_SATS={os.environ['ALERT_MIN_SATS']!r} is not a whole number; using {ALERT_MIN_SATS}")
ALERT_SPIKE_FACTOR = _env_float("ALERT_SPIKE_FACTOR", alerts.DEFAULT_SPIKE_FACTOR, 1.1)      # 'spike': request rate this many times the usual rate...
ALERT_SPIKE_MIN_RPS = _env_float("ALERT_SPIKE_MIN_RPS", alerts.DEFAULT_SPIKE_MIN_RPS, 0)    # ...and at least this many requests per second
_limit_set = {"offset": bool(os.environ.get("ALERT_OFFSET_MS", "").strip()), "sats": bool(os.environ.get("ALERT_MIN_SATS", "").strip()),
              "spike": bool(os.environ.get("ALERT_SPIKE_FACTOR", "").strip())}
if "ALERT_ON" in os.environ:
    ALERT_ON = {x.strip().lower() for x in os.environ["ALERT_ON"].split(",") if x.strip()}
    for _x in sorted(ALERT_ON - set(alerts.RULES)): log(f"ALERT_ON: unknown alert type {_x!r} ignored (known: {', '.join(alerts.RULES)})")
    for _r, _v in (("offset", "ALERT_OFFSET_MS"), ("sats", "ALERT_MIN_SATS"), ("spike", "ALERT_SPIKE_FACTOR")):
        if _limit_set[_r] and _r not in ALERT_ON: log(f"{_v} is set but {_r!r} is not in ALERT_ON, so that alert is off")
else:
    ALERT_ON = {"sync", "gps", "falseticker"} | {r for r, on in _limit_set.items() if on}
GPS_DEVICE = os.environ.get("GPS_DEVICE", "/dev/ttyACM0")
_gps_alert = os.environ.get("ALERT_GPS", "auto").strip().lower()      # auto: only when a GPS device is present (or gpsd is remote)
GPS_EXPECTED = GPS_ENABLED and (True if _gps_alert == "on" else False if _gps_alert == "off" else (os.path.exists(GPS_DEVICE) or GPSD[0] not in ("127.0.0.1", "localhost")))
TELEGRAM = alerts.Telegram(alerts.secret("TELEGRAM_BOT_TOKEN"), alerts.secret("TELEGRAM_CHAT_ID"),
                           api=os.environ.get("TELEGRAM_API_URL", "https://api.telegram.org"), log=log, report=record)
ALERT_NAME = os.environ.get("ALERT_NAME") or socket.gethostname()
def _alert_send(text):
    if TELEGRAM.configured: TELEGRAM.enqueue(text)     # without Telegram, problems still reach the event log, just no message
ALERTS = alerts.Alerts(send=_alert_send, report=record, name=ALERT_NAME, after=_env_num("ALERT_AFTER", 60, 0),
                       recover_after=_env_num("ALERT_RECOVER_AFTER", 30, 0), grace=_env_num("ALERT_STARTUP_GRACE", 600, 0),
                       repeat=_env_num("ALERT_REPEAT_MINUTES", 0, 0) * 60, url=os.environ.get("ALERT_URL", ""),
                       store=os.path.join(_data_dir(), "alerts-active.json"), log=log)
_last_test = [0.0]

def alert_tick():
    """Judge the current state and let the alert state machine announce changes. Never raises."""
    if DEMO: return
    try:
        with lock: snap = dict(state)
        snap["chrony"] = decorate_chrony(snap.get("chrony") or {})
        if "spike" in ALERT_ON: snap["rate"] = {**SERVED.rate_summary(), "was_active": any(a["key"] == "spike" for a in ALERTS.active())}
        res = alerts.evaluate(snap, ALERT_ON, GPS_EXPECTED, limits={"offset_s": ALERT_OFFSET_MS / 1000, "min_sats": ALERT_MIN_SATS,
                                                                    "spike_factor": ALERT_SPIKE_FACTOR, "spike_min_rps": ALERT_SPIKE_MIN_RPS})
        if res: ALERTS.update(*res, context={k: alerts.describe(snap, k) for k, v in res[0].items() if v})
    except Exception as e: log(f"alerts: evaluation failed: {e!r}")

def alert_status():
    on = TELEGRAM.configured
    return dict(configured=on, monitoring=[c for c in alerts.RULES if c in ALERT_ON and (c not in ("gps", "sats") or GPS_EXPECTED)],
                limits={"offset_ms": ALERT_OFFSET_MS, "min_sats": ALERT_MIN_SATS, "spike_factor": ALERT_SPIKE_FACTOR, "spike_min_rps": ALERT_SPIKE_MIN_RPS},
                active=ALERTS.active(), last_sent=TELEGRAM.last_sent, last_error=TELEGRAM.last_error,
                queued=TELEGRAM.q.qsize(), grace_left=max(0, int(ALERTS.grace - (time.time() - ALERTS.t0))) if on else 0)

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

def gps_handle(m):
    """Fold one gpsd JSON message into the shared GPS state. gpsd merges every constellation into one SKY satellite list."""
    if not isinstance(m, dict): return
    c = m.get("class")
    if c == "TPV": gps["tpv"] = m; gps["seen"] = time.time()
    elif c == "SKY" and isinstance(m.get("satellites"), list): gps["sky"] = m
    elif c == "DEVICES" and isinstance(m.get("devices"), list):
        gps["devices"] = {d["path"]: d for d in m["devices"] if isinstance(d, dict) and isinstance(d.get("path"), str)}
    elif c == "DEVICE" and isinstance(m.get("path"), str):        # sent when a device is identified or goes away
        devs = gps.setdefault("devices", {})
        if m.get("activated") == 0: devs.pop(m["path"], None)
        else: devs[m["path"]] = {**devs.get(m["path"], {}), **m}
    elif c == "VERSION": gps["version"] = m.get("release")

def gps_receiver():
    """What gpsd says it is talking to (driver and chip/firmware strings), or None. Tells you which constellations are even possible."""
    devs, clip = gps.get("devices") or {}, lambda v: str(v)[:120] if v not in (None, "") else None
    d = devs.get(GPS_DEVICE) or next(iter(devs.values()), None) or {}
    if not d and not gps.get("version"): return None
    return dict(driver=clip(d.get("driver")), subtype=clip(d.get("subtype")), subtype1=clip(d.get("subtype1")), path=clip(d.get("path")),
                bps=d["bps"] if isinstance(d.get("bps"), int) and not isinstance(d.get("bps"), bool) else None, gpsd=clip(gps.get("version")))

def gps_loop():
    while True:
        try:
            with socket.create_connection(GPSD, timeout=5) as s:
                if gps.pop("error", None): log("gpsd: reconnected"); record("ok", "gpsd", "gpsd connection restored", f"Reading from {GPSD[0]}:{GPSD[1]} again.")
                s.sendall(b'?WATCH={"enable":true,"json":true};\n')
                s.settimeout(30)
                buf = b""
                while True:
                    d = s.recv(4096)
                    if not d: break
                    buf += d
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try: gps_handle(json.loads(line))
                        except ValueError: continue
            msg = "gpsd closed the connection"   # reached only when recv() returned b""
            if gps.get("error") != msg: log("gpsd: " + msg); record("warn", "gpsd", "gpsd connection problem", msg)
            gps["error"] = msg
        except Exception as e:
            msg = f"cannot read from gpsd at {GPSD[0]}:{GPSD[1]}: {e}"
            if gps.get("error") != msg: log("gpsd: " + msg); record("warn", "gpsd", "gpsd connection problem", msg)
            gps["error"] = msg
        time.sleep(3)

def _angle(v, lo, hi):
    """Valid finite angle within [lo, hi], else None (receivers occasionally report junk or omit it)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi else None

def gps_snapshot():
    if "tpv" not in gps: return {"connected": False, "error": gps.get("error", "waiting for data from gpsd"), "receiver": gps_receiver()}
    t, sky = gps["tpv"], gps.get("sky", {})
    sats = [dict(prn=s.get("PRN"), el=_angle(s.get("el"), -90, 90), az=_angle(s.get("az"), 0, 360), snr=s.get("ss", 0), used=bool(s.get("used")),
                 gnss=gnss_id(s), gnss_name=GNSS.get(gnss_id(s), "Unknown")) for s in sky.get("satellites", [])]
    return clean(dict(connected=True, mode=t.get("mode", 0), lat=t.get("lat"), lon=t.get("lon"), alt=t.get("altMSL", t.get("alt")),
        speed=t.get("speed"), time=t.get("time"), epx=t.get("epx"), epy=t.get("epy"), ept=t.get("ept"),
        hdop=sky.get("hdop"), pdop=sky.get("pdop"), used=sum(s["used"] for s in sats), seen=len(sats),
        sats=sats, age=time.time() - gps.get("seen", 0), error=gps.get("error"), receiver=gps_receiver()))

# ---- demo data ----
def demo_offset(t): return 2.2e-6 * math.sin(t / 40) + 1.5e-6 * math.sin(t / 7200) + random.gauss(0, 4e-7)
def demo_freq(t): return -4.213 + 0.01 * math.sin(t / 40) + 0.05 * math.sin(t / 9000)

def seed_demo_events(ev, now=None):
    """A few believable events so the Events panel is not empty in demo mode (oldest first, as real events arrive)."""
    now = now or time.time()
    entries = [
        (5 * 3600 + 40, "error", "sync", "Time sync lost", f"no time source is selected\nSince {events.iso_utc(now - 5 * 3600 - 100)}.\n\n· Reference: none (stratum 0), leap status: Not synchronised\n· 1 of 4 source(s) answering\n• GPS: unreachable, stratum 0, reach 0, never replied\n• time.cloudflare.com: combined, stratum 3, reach 377, last reply 12s ago, offset +1.20 ms"),
        (5 * 3600 - 20, "ok", "sync", "Time sync restored", "Reference GPS, offset +120 ns.\nResolved after 1m 0s."),
        (3 * 3600, "error", "falseticker", "Falseticker: time.google.com (216.239.35.0)", f"chrony excluded it from time selection: its offset (+212.40 ms) disagrees with the other sources.\nSince {events.iso_utc(now - 3 * 3600 - 70)}.\n\n· time.google.com (216.239.35.0): falseticker, stratum 1, reach 377, last reply 9s ago, offset +212.40 ms\n· Agreeing sources: GPS +80 ns"),
        (3 * 3600 - 600, "ok", "falseticker", "Source agrees again: time.google.com (216.239.35.0)", "Resolved after 10m 0s."),
        (3600, "warn", "telegram", "Telegram delivery failing", "cannot reach Telegram: [Errno -3] Temporary failure in name resolution\nWill keep retrying.\nMessage: 🔴 ntp-1 · Time sync lost")]
    flaky, key = "ntp.flaky.example (203.0.113.7)", "falseticker:ntp.flaky.example (203.0.113.7)"
    def flapping():                                                         # a source that keeps dropping out: 7 outages, folded into one row
        for cycle in range(7):
            down = now - 2 * 3600 + cycle * 540
            ev.add("error", "falseticker", f"Falseticker: {flaky}", f"chrony excluded it from time selection: its offset (+{180 + cycle * 7}.00 ms) disagrees with the other sources.", t=down, key=key)
            ev.add("ok", "falseticker", f"Source agrees again: {flaky}", "Resolved after 4m 0s.", t=down + 240, key=key)
    for ago_s, level, kind, title, detail in [e for e in entries if e[0] > 2 * 3600]: ev.add(level, kind, title, detail, t=now - ago_s)
    flapping()
    for ago_s, level, kind, title, detail in [e for e in entries if e[0] <= 2 * 3600]: ev.add(level, kind, title, detail, t=now - ago_s)

RATE_RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600, "7d": 7 * 24 * 3600, "30d": 30 * 24 * 3600}

def request_rate_payload(span, now=None):
    """Request rate over time for the chart, and what the spike alert is doing about it (`alert` is None while that rule is off): the
    usual rate it compares with, and the rate above which it fires, so the chart can draw the limit."""
    out = SERVED.rate_series(span, now=now)
    sm = SERVED.rate_summary(now=now)
    out.update(span=span, now=round(now or time.time(), 1), recent=sm["recent"], recent_s=sm["recent_s"], alert=None)
    if "spike" in ALERT_ON:
        usual = sm["usual"]
        out["alert"] = dict(factor=ALERT_SPIKE_FACTOR, min_rps=ALERT_SPIKE_MIN_RPS, usual=usual, baseline_s=sm["baseline_s"],
                            threshold=None if usual is None else max(ALERT_SPIKE_MIN_RPS, ALERT_SPIKE_FACTOR * usual))
    return out

def seed_demo_served(sv, now=None):
    """Believable request counts: minute by minute for the last 8 days (so the rate chart is smooth up to 7 d), then one entry per hour back 40 days (some of it beyond the retained 30)."""
    now = now or time.time()
    def rate(t): return 40 + 25 * math.sin(t / 86400 * 2 * math.pi)       # requests per minute, busier at some hours
    def burst(k): return 6 if 150 <= k < 158 else 1                          # a short spike, about two and a half hours ago
    for k in range(8 * 24 * 60): sv.add(ntp=int((rate(now - k * 60) + random.randint(-5, 5)) * burst(k)), drops=1 if k % 97 == 0 else 0, nke=1 if k % 211 == 0 else 0, now=now - k * 60)
    for h in range(8 * 24, 40 * 24): sv.add(ntp=int(rate(now - h * 3600) * 60), drops=h % 5, nke=h % 3, now=now - h * 3600)
    sv._fold(now)

def seed_demo_history(h, now=None):
    now = now or time.time()
    for i in range(int(RETENTION / h.interval), 0, -1):
        t = now - i * h.interval; off = demo_offset(t) * 1e6
        h.samples.append((round(t, 1), round(off, 3), round(off - 0.35, 3), round(off + 0.35, 3), round(demo_freq(t), 4)))

# Demo sources: name -> (typical offset s, scatter s, seconds between measurements). The pool server is the odd one out.
DEMO_SOURCES = {"GPS": (0.0, 6e-5, 16), "162.159.200.1": (2.1e-4, 1.1e-4, 64), "216.239.35.0": (-1.4e-4, 1.3e-4, 64),
                "185.125.190.57": (9.0e-4, 2.4e-4, 128), "192.168.1.1": (3.0e-4, 8e-5, 64)}
def demo_measured(name, t): return math.floor(t / DEMO_SOURCES[name][2]) * DEMO_SOURCES[name][2]   # when `name` last took a measurement
def demo_src_offset(name, t_rx):
    """The same answer for the same measurement, so the history and the live table agree (and a repeat poll is not a new sample)."""
    base, scatter, _ = DEMO_SOURCES[name]
    return base + 0.25 * scatter * math.sin(t_rx / 2400 + len(name)) + random.Random(f"{name}:{int(t_rx)}").gauss(0, scatter)

def seed_demo_source_history(sh, now=None):
    now = now or time.time()
    for name, (_, _, every) in DEMO_SOURCES.items():
        key = "us.pool.ntp.org" if name == "185.125.190.57" else {"162.159.200.1": "time.cloudflare.com", "216.239.35.0": "time.google.com"}.get(name, name)
        t = demo_measured(name, now - RETENTION) + every
        while t <= now: sh.series.setdefault(key, deque()).append((float(t), round(demo_src_offset(name, t) * 1e6, 3))); t += every

_DEMO_T0 = time.time()

def demo():
    t = time.time(); ph = t / 40
    off = demo_offset(t)
    def so(n): return demo_src_offset(n, demo_measured(n, t))      # each source: the offset of its latest measurement, and how long ago that was
    def ago(n): return int(t - demo_measured(n, t))
    mix = [0] * 6 + [2] * 4 + [6] * 3 + [3] * 3 + [1]
    sats = [dict(prn=i + 1, el=round(max(5, min(88, random.Random(i).randint(10, 80) + 6 * math.sin(ph / 6 + i))), 1),
                 az=round((random.Random(i + 40).randint(0, 359) + t * 0.02 * (1 + i % 3)) % 360, 1),
                 snr=max(0, int(32 + 10 * math.sin(i + ph / 3))), used=i % 4 != 3, gnss=g, gnss_name=GNSS[g]) for i, g in enumerate(mix)]
    ch = dict(tracking=dict(refid="GPS", stratum=1, offset=off, last_offset=off, rms=9e-7, freq_ppm=demo_freq(t),
              skew=0.012, root_delay=1.2e-4, root_disp=2.1e-4, interval=16, leap="Normal"),
        sources=[dict(mode="#", state="*", name="GPS", stratum=0, poll=4, reach="377", lastrx=ago("GPS"), offset=so("GPS"), error=1e-4,
                      stats=dict(np=30, span=480, freq_ppm=0.004, skew_ppm=0.021, std_dev=9.5e-5)),
                 dict(mode="^", state="+", name="162.159.200.1", host="time.cloudflare.com", stratum=3, poll=6, reach="377", lastrx=ago("162.159.200.1"), offset=so("162.159.200.1"), error=2e-3,
                      stats=dict(np=24, span=1536, freq_ppm=-0.113, skew_ppm=0.092, std_dev=3.1e-4)),
                 dict(mode="^", state="+", name="216.239.35.0", host="time.google.com", stratum=1, poll=6, reach="377", lastrx=ago("216.239.35.0"), offset=so("216.239.35.0"), error=1.8e-3,
                      stats=dict(np=18, span=1210, freq_ppm=0.207, skew_ppm=0.145, std_dev=4.8e-4)),
                 dict(mode="^", state="-", name="185.125.190.57", host="us.pool.ntp.org", stratum=2, poll=7, reach="376", lastrx=ago("185.125.190.57"), offset=so("185.125.190.57"), error=5e-3,
                      stats=dict(np=2, span=130, freq_ppm=0.0, skew_ppm=2000000.0, std_dev=1.2e-3)),
                 dict(mode="^", state="+", name="192.168.1.1", host="192.168.1.1", stratum=2, poll=6, reach="377", lastrx=ago("192.168.1.1"), offset=so("192.168.1.1"), error=1.5e-3,
                      stats=dict(np=20, span=1300, freq_ppm=0.031, skew_ppm=0.07, std_dev=2.2e-4))],
        activity=dict(online=5, offline=0, burst_online=0, burst_offline=0, unresolved=1),
        server=dict(ntp_hits=int(t % 100000), nke_hits=12, cmd_hits=int(t % 5000), ntp_drops=0),
        clients=[dict(host=h, ntp=n + int((t - _DEMO_T0) // k), drops=0, last=l) for h, n, l, k in [("192.168.1.20", 8421, 31, 20), ("192.168.1.31", 3302, 58, 45), ("10.0.0.7", 118, 412, 120)]])
    g = dict(connected=True, mode=3, lat=4.6919, lon=73.0, alt=2.1, speed=0.0, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             epx=3.2, epy=3.8, ept=0.005, hdop=0.9, pdop=1.6, used=sum(s["used"] for s in sats), seen=len(sats), sats=sats, age=0.4,
             receiver=dict(driver="u-blox", subtype="SW 3.01 (107888),HW 00080000", subtype1=None, path="/dev/ttyACM0", bps=9600, gpsd="3.25"))
    if not GPS_ENABLED:   # same fake data minus the GPS source: the network source takes over as reference
        ch["sources"] = [s for s in ch["sources"] if s["name"] != "GPS"]
        ch["sources"][0].update(state="*")
        ch["tracking"].update(refid="162.159.200.1", stratum=4)
        g = {"disabled": True}
    return ch, g

def set_error(msg):
    """Record a backend error (keeps the time it started) and log it once per distinct message."""
    with lock:
        if state.get("error") != msg:
            log("ERROR: " + msg); record("error", "chrony", "Cannot read chrony status", msg)
        if not state.get("error"): state["error_since"] = time.time()
        state["error"] = msg

_seen_warns = set()
def poll_once():
    if CHRONYC_MISSING:
        return set_error("chronyc not found on PATH. Install chrony, or set DEMO=1 to preview the UI with fake data.")
    try:
        ch, g = demo() if DEMO else (read_chrony(), gps_snapshot() if GPS_ENABLED else {"disabled": True})
    except Exception as e:
        return set_error(str(e) or e.__class__.__name__)
    with lock:
        if state.get("error"):
            took = time.time() - state["error_since"]; log(f"recovered after {took:.0f}s")
            record("ok", "chrony", "chrony status readable again", f"Unreadable for {alerts.fmt_dur(took)}.")
        state.update(chrony=ch, gps=g, updated=time.time(), error=None, error_since=None)
        global _seen_warns
        now_warns = set(ch.get("warnings") or [])
        for w in sorted(now_warns - _seen_warns)[:3]: record("warn", "chrony", "chrony output could not be fully read", w)   # once per distinct warning
        _seen_warns = now_warns
        tr = ch["tracking"]
        HISTORY.add(time.time(), tr["offset"] * 1e6, tr["freq_ppm"])
        SRCHIST.observe(time.time(), sourcenames.decorate(ch.get("sources") or [], {}))
        srv = ch.get("server") or {}
        if DEMO: SERVED.add(ntp=random.randint(0, 4), drops=1 if random.random() < 0.02 else 0, nke=1 if random.random() < 0.01 else 0)
        elif all(isinstance(srv.get(k), int) for k in ("ntp_hits", "ntp_drops", "nke_hits")):
            SERVED.observe((srv["ntp_hits"], srv["ntp_drops"], srv["nke_hits"]))

def poller():
    last_flush = time.time()
    while True:
        poll_once(); alert_tick()
        if time.time() - last_flush >= 30: HISTORY.flush(time.time()); SRCHIST.flush(time.time()); SERVED.flush(); last_flush = time.time()
        time.sleep(POLL)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype, cache="no-store"):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", cache); self.end_headers()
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

    POST_ROUTES = ("/api/clients/name", "/api/clients/delete", "/api/clients/clear", "/api/alerts/test", "/api/sources/name", "/api/events/clear")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in self.POST_ROUTES: return self.send(404, b"not found", "text/plain")
        bad = self.csrf_problem()
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        bad = password_problem(self.headers.get("X-Edit-Password"), self.client_address[0])
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 4096: raise ValueError("too large")
            b = json.loads(self.rfile.read(n))
            if not isinstance(b, dict): raise ValueError("body must be a JSON object")
            if path == "/api/clients/name": out = {"names": set_name(b["host"], b.get("name", ""))}
            elif path == "/api/sources/name": out = {"source_names": set_source_name(b["key"], b.get("name", ""))}
            elif path == "/api/clients/delete": out = forget_client(b["host"])
            elif path == "/api/alerts/test":
                if not TELEGRAM.configured: raise ValueError("Telegram is not configured: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
                if time.time() - _last_test[0] < 5: return self.send(429, json.dumps({"error": "wait a few seconds between tests"}).encode(), "application/json")
                _last_test[0] = time.time()
                out = TELEGRAM.send_test(f"✅ <b>{alerts.html.escape(ALERT_NAME)}</b> · test alert\nTelegram alerts are working.")
            elif path == "/api/events/clear":
                n = EVENTS.clear(); log(f"event log cleared ({n} events)")
                record("info", "events", "Event log cleared", f"{n} event{'' if n == 1 else 's'} removed from the Events panel.")   # leaves a trace of who-knows-the-password's action
                out = {"cleared": n, "rev": EVENTS.rev}
            else: out = forget_all()
            self.send(200, json.dumps(out).encode(), "application/json")
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, json.dumps({"error": str(e)}).encode(), "application/json")
        except OSError as e:   # disk full / read-only volume: say so instead of dropping the connection
            log(f"POST {path} failed: {e}")
            self.send(500, json.dumps({"error": f"could not save: {e}"}).encode(), "application/json")
    def do_GET(self):
        try: self.route_get()
        except Exception as e:
            log(f"GET {self.path} failed: {e!r}")
            try: self.send(500, json.dumps({"error": f"internal error: {e}"}).encode(), "application/json")
            except OSError: pass
    def route_get(self):
        p = self.path.split("?")[0]
        if p == "/api/status":
            with lock: snap = dict(state)
            ch = decorate_chrony(snap.get("chrony") or {})
            if "clients" in ch:      # rank after deletions are applied (counts since deletion), so a deleted client does not take a slot
                vis = visible_clients(ch["clients"], (ch.get("server") or {}).get("ntp_hits"))
                ch = {**ch, "clients": busiest(vis), "clients_total": len(vis)}
            snap["chrony"] = ch
            body = json.dumps({**snap, "now": time.time(), "names": dict(names), "alerts": alert_status(), "edit_locked": bool(EDIT_PASSWORD), "events_rev": EVENTS.rev, "problems": len(ALERTS.active()), "history": HISTORY_STORAGE, "served": SERVED.windows(), "version": VERSION, "sync_thresholds": {"warn_ms": SYNC_WARN_MS, "bad_ms": SYNC_BAD_MS}}).encode()
            return self.send(200, body, "application/json")
        if p == "/api/history":
            r = parse_qs(urlparse(self.path).query).get("range", ["1h"])[0]
            if r not in HIST_RANGES: return self.send(400, json.dumps({"error": "range must be one of: " + ", ".join(HIST_RANGES)}).encode(), "application/json")
            return self.send(200, json.dumps(HISTORY.query(HIST_RANGES[r])).encode(), "application/json")
        if p == "/api/source-history":
            r = parse_qs(urlparse(self.path).query).get("range", ["1h"])[0]
            if r not in HIST_RANGES: return self.send(400, json.dumps({"error": "range must be one of: " + ", ".join(HIST_RANGES)}).encode(), "application/json")
            return self.send(200, json.dumps(clean(source_history_payload(HIST_RANGES[r]))).encode(), "application/json")
        if p == "/api/request-rate":
            r = parse_qs(urlparse(self.path).query).get("range", ["24h"])[0]
            if r not in RATE_RANGES: return self.send(400, json.dumps({"error": "range must be one of: " + ", ".join(RATE_RANGES)}).encode(), "application/json")
            return self.send(200, json.dumps(clean(request_rate_payload(RATE_RANGES[r]))).encode(), "application/json")
        if p == "/api/events":
            q = parse_qs(urlparse(self.path).query)
            try: limit = max(1, min(int(q.get("limit", ["200"])[0]), 1000))
            except ValueError: limit = 200
            levels = {x for x in q.get("level", [""])[0].split(",") if x in events.LEVELS}
            return self.send(200, json.dumps({"rev": EVENTS.rev, "events": EVENTS.query(limit, levels), "active": ALERTS.active()}).encode(), "application/json")
        if p == "/healthz": return self.send(200, b"ok", "text/plain")
        if p in ASSETS:   # fixed whitelist, so no path from the request ever reaches the filesystem
            name, ctype = ASSETS[p]
            try:
                with open(os.path.join(STATIC, name), "rb") as fh: body = fh.read()
            except OSError: return self.send(404, b"not found", "text/plain")
            return self.send(200, body, ctype, cache="public, max-age=86400")
        if p in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as fh: return self.send(200, fh.read(), "text/html; charset=utf-8")
        self.send(404, b"not found", "text/plain")

def _terminate(*_): raise SystemExit(0)   # lets `finally` below save history on `docker stop`

if __name__ == "__main__":
    loaded = HISTORY.load()
    src_loaded = SRCHIST.load()
    served_n = SERVED.load()
    if DEMO: seed_demo_history(HISTORY); seed_demo_source_history(SRCHIST); seed_demo_events(EVENTS); seed_demo_served(SERVED)
    elif HISTORY.path:
        print(f"history: loaded {loaded} samples from {HISTORY.path} (kept for {RETENTION // 3600}h)", flush=True)
        print(f"source history: loaded {src_loaded} points for {len(SRCHIST.series)} source(s) from {SRCHIST.path}", flush=True)
        print(f"served: loaded {served_n} minutes of request counts from {SERVED.path}; {SERVED.total[0]} requests served in total", flush=True)
        if HISTORY_STORAGE["durable"] is False:
            print(f"WARNING: history is stored inside the container ({HISTORY_STORAGE['dir']} is not a mounted volume), so it will be lost when the container is recreated. Mount a volume at {HISTORY_STORAGE['dir']}.", file=sys.stderr, flush=True)
    else: print("history: not persisted (HISTORY_PERSIST=0 or demo mode); it resets when the app restarts", flush=True)
    threading.Thread(target=poller, daemon=True).start()
    if not DEMO and GPS_ENABLED: threading.Thread(target=gps_loop, daemon=True).start()
    if CHRONYC_MISSING:
        print("ERROR: chronyc not found on PATH; the dashboard will show an error instead of data. Set DEMO=1 for fake data.", file=sys.stderr, flush=True)
    print(f"homelab-ntp {VERSION['version']}" + (f" ({VERSION['commit']})" if VERSION["commit"] else ""), flush=True)
    if not DEMO and not CHRONYC_MISSING:
        state["chrony_version"] = chrony_version()
        print(f"using {state['chrony_version'] or 'chronyc (unknown version)'}", flush=True)
    print(f"homelab-ntp on :{PORT} (demo={DEMO}, gps={'on' if GPS_ENABLED else 'disabled'})", flush=True)
    signal.signal(signal.SIGTERM, _terminate)
    try: ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
    finally: HISTORY.close(); SRCHIST.close(); SERVED.close()
