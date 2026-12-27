"""The dashboard's HTTP interface: the JSON API, the page and its static files (stdlib only).

This module knows how to speak HTTP and nothing else. It reaches the application (state, stores, settings, alert wiring) only through
`self.ctx`, which app.py binds with make_handler(), so it never imports the application and can be read on its own.
"""
import base64, gzip, hashlib, html, ipaddress, json, os, re, time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse
import events

# ---- compression ----
# Text compresses to about a third (the page, stylesheet and script go from 75 KB to 26 KB; the 24 h per-source history from 75 KB to 22 KB), so responses are
# gzipped when the browser says it accepts it. Images are left alone (PNG and ICO barely shrink), and so is anything too small to be worth the extra header.
COMPRESSIBLE = ("text/", "application/json", "application/javascript", "image/svg+xml")
MIN_COMPRESS = 500        # bytes
GZIP_LEVEL = 6            # 2.4 ms for the largest payload; level 9 gains about 1% for three times that

def compressible(ctype): return ctype.lower().startswith(COMPRESSIBLE)

def accepts_gzip(header):
    """Does an Accept-Encoding header allow gzip? 'gzip' (or 'x-gzip') with a quality above 0 does; so does '*' unless gzip itself is refused with q=0."""
    weights = {}
    for part in (header or "").split(","):
        coding, _, params = part.strip().partition(";")
        coding = coding.strip().lower()
        if not coding: continue
        m = re.search(r"(?:^|;)\s*q\s*=\s*([^;\s]*)", params, re.I)
        try: weights[coding] = float(m.group(1)) if m else 1.0
        except ValueError: weights[coding] = 0.0                       # an unreadable weight is not an offer
    weight = weights.get("gzip", weights.get("x-gzip", weights.get("*")))
    return weight is not None and weight > 0

def gzip_if_useful(body, ctype, accept_encoding):
    """-> (body to send, True if it is gzipped). Compresses only text-like types of at least MIN_COMPRESS bytes for a client that accepts gzip, and
    only keeps the result if it is smaller. mtime=0 so the same input always gives the same bytes."""
    if len(body) < MIN_COMPRESS or not compressible(ctype) or not accepts_gzip(accept_encoding): return body, False
    packed = gzip.compress(body, compresslevel=GZIP_LEVEL, mtime=0)
    return (packed, True) if len(packed) < len(body) else (body, False)

# ---- security headers ----
# Sent with every response. The page itself also gets a Content-Security-Policy (see page_csp).
SECURITY_HEADERS = (("X-Content-Type-Options", "nosniff"),        # a browser must not guess that JSON or a script is something else
                    ("Referrer-Policy", "no-referrer"))             # a link out of the dashboard does not reveal where it is hosted

# one origin allowed to embed the dashboard in a frame: scheme://host with an optional leading *. and an optional port
_FRAME_ORIGIN = re.compile(r"^[a-z][a-z0-9+.-]*://(?:\*\.)?(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::(?:\d{1,5}|\*))?$")

def frame_policy(value):
    """Who may show the dashboard in a frame (ALLOWED_FRAME_ANCESTORS): -> (CSP source list, X-Frame-Options value or None, rejected words).
    Words are separated by spaces or commas: self, none, * or an origin such as https://ha.example.lan:8123. Anything else is rejected (it would
    end up in a response header). A value with any mistake in it is ignored as a whole and the default applies, never half of it: a typo must not
    be able to leave a stray * behind. Empty means only this site itself ('self'). X-Frame-Options cannot express a list, so it is sent only for
    the two cases it can (it would otherwise contradict the CSP, and the browser applies both)."""
    words = [w.strip("'\"") if w.strip("'\"").lower() in ("self", "none") else w for w in re.split(r"[\s,]+", (value or "").strip()) if w]
    rejected = [w for w in words if w.lower() not in ("self", "none", "*") and not _FRAME_ORIGIN.match(w)]
    if rejected: return "'self'", "SAMEORIGIN", rejected
    if any(w.lower() == "none" for w in words): return "'none'", "DENY", rejected
    if "*" in words: return "*", None, rejected
    sources = ["'self'" if w.lower() == "self" else w for w in dict.fromkeys(words)]
    if not sources: return "'self'", "SAMEORIGIN", rejected
    return " ".join(sources), ("SAMEORIGIN" if sources == ["'self'"] else None), rejected

def inline_script_hashes(page):
    """CSP hashes ('sha256-...') of the page's inline <script> elements, computed from the file itself so they cannot drift out of date.
    A hash covers the exact text between the tags. Scripts loaded with src= are covered by 'self' instead."""
    return ["'sha256-%s'" % base64.b64encode(hashlib.sha256(m.group(1)).digest()).decode()
            for m in re.finditer(rb"<script(?![^>]*\ssrc\s*=)[^>]*>(.*?)</script>", page, re.S | re.I) if m.group(1).strip()]

def page_csp(page, frame_sources="'self'"):
    """The Content-Security-Policy for the page (bytes of index.html). Everything comes from this server and nothing is evaluated: scripts are the
    external file plus the page's own inline script(s) by hash; styles are the external file, and only style="" attributes may be inline (the page
    sets colours and bar heights that way); no plugins, no <base>, no form posts."""
    return "; ".join(["default-src 'self'", "script-src " + " ".join(["'self'"] + inline_script_hashes(page)), "style-src 'self'", "style-src-attr 'unsafe-inline'",
                      "img-src 'self'", "connect-src 'self'", "object-src 'none'", "base-uri 'none'", "form-action 'none'", "frame-ancestors " + frame_sources])

# ---- which names the dashboard answers to ----
# A web page on another site can point its own domain name at this machine (DNS rebinding) and then read and use the dashboard through the
# visitor's browser. Its requests carry that domain in Host, so names that anyone could register are refused unless listed.
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".localhost")   # none can be registered publicly

def host_name(host):
    """'Name.LAN:8080' -> 'name.lan', '[::1]:80' -> '::1'."""
    host = host.strip().lower()
    if host.startswith("["): return host[1:].partition("]")[0]
    return (host.rpartition(":")[0] if host.count(":") == 1 else host).rstrip(".")

def host_allowed(host, extra=()):
    """May a request with this Host header be served? No header (not a browser), an IP address, a name without a dot, a local suffix,
    or a name in `extra` ('*' there allows everything)."""
    if host is None or "*" in extra: return True
    name = host_name(host)
    try: ipaddress.ip_address(name.partition("%")[0]); return True
    except ValueError: pass
    return bool(name) and ("." not in name or name.endswith(LOCAL_SUFFIXES) or name in extra)

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

ASSETS = {"/icon.svg": ("icon.svg", "image/svg+xml"), "/favicon.svg": ("favicon.svg", "image/svg+xml"),
          "/favicon.ico": ("favicon.ico", "image/x-icon"), "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png")}

PAGE_FILES = {"/app.js": ("app.js", "text/javascript; charset=utf-8"),         # the files the page is made of besides index.html; unlike the icons
              "/style.css": ("style.css", "text/css; charset=utf-8")}           # they are never cached (see route_get)

class Handler(BaseHTTPRequestHandler):
    ctx = None      # the application (its module): state, stores and settings, read at request time. Bound by make_handler().
    timeout = 30    # seconds a connection may sit silent before it is closed, so idle ones cannot pile up threads
    def log_message(self, *a): pass
    def send(self, code, body, ctype, cache="no-store", headers=()):
        extra = []
        if compressible(ctype):
            extra.append(("Vary", "Accept-Encoding"))                  # on every such response, compressed or not, so a cache in between keeps the two apart
            body, packed = gzip_if_useful(body, ctype, self.headers.get("Accept-Encoding"))
            if packed: extra.append(("Content-Encoding", "gzip"))
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", cache)
        for name, value in SECURITY_HEADERS + tuple(headers) + tuple(extra): self.send_header(name, value)
        self.end_headers()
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
            if not (same or origin.rstrip("/") in self.ctx.ALLOWED_ORIGINS):
                return 403, "origin not allowed"
        return None

    def refuse_host(self):
        """True, having answered, if the request is for a name this dashboard does not answer to."""
        host = self.headers.get("Host")
        if host_allowed(host, self.ctx.ALLOWED_HOSTS): return False
        self.send(421, f"Host '{host_name(host)[:100]}' is not allowed. Add it to ALLOWED_HOSTS to reach the dashboard by this name.".encode(), "text/plain; charset=utf-8")
        return True

    POST_ROUTES = ("/api/alerts/test", "/api/sources/name", "/api/events/clear")

    def do_POST(self):
        path = self.path.split("?")[0]
        if self.refuse_host(): return
        if path not in self.POST_ROUTES: return self.send(404, b"not found", "text/plain")
        bad = self.csrf_problem()
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        bad = self.ctx.password_problem(self.headers.get("X-Edit-Password"), self.client_address[0])
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 <= n <= 4096: raise ValueError("Content-Length must be from 0 to 4096")   # a negative one would read without limit
            b = json.loads(self.rfile.read(n))
            if not isinstance(b, dict): raise ValueError("body must be a JSON object")
            if path == "/api/sources/name": out = {"source_names": self.ctx.set_source_name(b["key"], b.get("name", ""))}
            elif path == "/api/alerts/test":
                if not self.ctx.TELEGRAM.configured: raise ValueError("Telegram is not configured: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
                if time.time() - self.ctx._last_test[0] < 5: return self.send(429, json.dumps({"error": "wait a few seconds between tests"}).encode(), "application/json")
                self.ctx._last_test[0] = time.time()
                out = self.ctx.TELEGRAM.send_test(f"✅ <b>{html.escape(self.ctx.ALERT_NAME)}</b> · test alert\nTelegram alerts are working.")
            elif path == "/api/events/clear":
                n = self.ctx.EVENTS.clear(); self.ctx.log(f"event log cleared ({n} events)")
                self.ctx.record("info", "events", "Event log cleared", f"{n} event{'' if n == 1 else 's'} removed from the Events panel.")   # leaves a trace of who-knows-the-password's action
                out = {"cleared": n, "rev": self.ctx.EVENTS.rev}
            else: raise ValueError("unsupported request")
            self.send(200, json.dumps(out).encode(), "application/json")
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, json.dumps({"error": str(e)}).encode(), "application/json")
        except TimeoutError: self.close_connection = True      # the body never arrived
        except OSError as e:   # disk full / read-only volume: say so instead of dropping the connection
            self.ctx.log(f"POST {path} failed: {e}")
            self.send(500, json.dumps({"error": f"could not save: {e}"}).encode(), "application/json")
    def do_GET(self):
        if self.refuse_host(): return
        try: self.route_get()
        except Exception as e:
            self.ctx.log(f"GET {self.path} failed: {e!r}")
            try: self.send(500, json.dumps({"error": f"internal error: {e}"}).encode(), "application/json")
            except OSError: pass
    def route_get(self):
        p = self.path.split("?")[0]
        if p == "/api/status":
            with self.ctx.lock: snap = dict(self.ctx.state)
            ch = self.ctx.decorate_chrony(snap.get("chrony") or {})
            snap["chrony"] = ch
            body = json.dumps({**snap, "now": time.time(), "alerts": self.ctx.alert_status(), "edit_locked": bool(self.ctx.EDIT_PASSWORD), "events_rev": self.ctx.EVENTS.rev, "problems": len(self.ctx.ALERTS.active()), "history": self.ctx.HISTORY_STORAGE, "served": self.ctx.SERVED.windows(), "version": self.ctx.VERSION, "sync_thresholds": {"warn_ms": self.ctx.SYNC_WARN_MS, "bad_ms": self.ctx.SYNC_BAD_MS}}).encode()
            return self.send(200, body, "application/json")
        if p == "/api/history":
            r = parse_qs(urlparse(self.path).query).get("range", ["1h"])[0]
            if r not in self.ctx.HIST_RANGES: return self.send(400, json.dumps({"error": "range must be one of: " + ", ".join(self.ctx.HIST_RANGES)}).encode(), "application/json")
            return self.send(200, json.dumps(self.ctx.HISTORY.query(self.ctx.HIST_RANGES[r])).encode(), "application/json")
        if p == "/api/source-history":
            r = parse_qs(urlparse(self.path).query).get("range", ["1h"])[0]
            if r not in self.ctx.HIST_RANGES: return self.send(400, json.dumps({"error": "range must be one of: " + ", ".join(self.ctx.HIST_RANGES)}).encode(), "application/json")
            return self.send(200, json.dumps(self.ctx.clean(self.ctx.source_history_payload(self.ctx.HIST_RANGES[r]))).encode(), "application/json")
        if p == "/api/request-rate":
            r = parse_qs(urlparse(self.path).query).get("range", ["24h"])[0]
            if r not in self.ctx.RATE_RANGES: return self.send(400, json.dumps({"error": "range must be one of: " + ", ".join(self.ctx.RATE_RANGES)}).encode(), "application/json")
            return self.send(200, json.dumps(self.ctx.clean(self.ctx.request_rate_payload(self.ctx.RATE_RANGES[r]))).encode(), "application/json")
        if p == "/api/events":
            q = parse_qs(urlparse(self.path).query)
            try: limit = max(1, min(int(q.get("limit", ["200"])[0]), 1000))
            except ValueError: limit = 200
            levels = {x for x in q.get("level", [""])[0].split(",") if x in events.LEVELS}
            return self.send(200, json.dumps({"rev": self.ctx.EVENTS.rev, "events": self.ctx.EVENTS.query(limit, levels), "active": self.ctx.ALERTS.active()}).encode(), "application/json")
        if p == "/healthz":
            stuck = self.ctx.stuck_for()
            if stuck is not None: return self.send(503, f"stuck: the poll loop has not run for {stuck:.0f}s".encode(), "text/plain")
            age = self.ctx.poll_age()
            if age > self.ctx.HEALTH_MAX_AGE: return self.send(503, f"stale: no successful chrony poll for {age:.0f}s".encode(), "text/plain")
            return self.send(200, b"ok", "text/plain")
        if p in ASSETS or p in PAGE_FILES:   # fixed whitelists, so no path from the request ever reaches the filesystem
            name, ctype = ASSETS.get(p) or PAGE_FILES[p]
            try:
                with open(os.path.join(STATIC, name), "rb") as fh: body = fh.read()
            except OSError: return self.send(404, b"not found", "text/plain")
            # Icons rarely change and may be cached for a day. The script and the stylesheet must match the page that loads them, and the page is
            # never cached, so a copy cached from before an upgrade would run or style new markup wrongly: they are fetched fresh every time, like the page.
            return self.send(200, body, ctype, cache="no-store" if p in PAGE_FILES else "public, max-age=86400")
        if p in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as fh: page = fh.read()
            headers = [("Content-Security-Policy", page_csp(page, self.ctx.FRAME_SOURCES))]
            if self.ctx.FRAME_XFO: headers.append(("X-Frame-Options", self.ctx.FRAME_XFO))      # for browsers that predate frame-ancestors
            return self.send(200, page, "text/html; charset=utf-8", headers=headers)
        self.send(404, b"not found", "text/plain")


def make_handler(ctx):
    """A request handler class bound to `ctx`, the application module. Everything the handler needs from the application (state, the stores,
    settings, the payload builders) is looked up on it when a request arrives, so what the application changes later is what gets served."""
    return type("H", (Handler,), {"ctx": ctx})
