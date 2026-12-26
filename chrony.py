"""Talking to chronyd: run `chronyc` and turn its CSV output into dictionaries (stdlib only).

Everything here is about chrony and nothing about this application: no settings, no shared state except a small cache of
source host names. The application (app.py) calls read_chrony() on every poll.
"""
import math, re, subprocess, time
import sourcenames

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
                ntp_drops=_int(s, 3, c, "NTP drops"))                    # (column 2 is the number of command packets: nothing uses it)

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
    """tracking/sources are essential (errors abort the poll); sourcestats/activity/serverstats degrade to warnings."""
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
    out["warnings"] = list(dict.fromkeys(warns))   # de-duplicated, order kept
    return out
