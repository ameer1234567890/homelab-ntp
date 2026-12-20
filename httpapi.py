"""The dashboard's HTTP interface: the JSON API, the page and its static files (stdlib only).

This module knows how to speak HTTP and nothing else. It reaches the application (state, stores, settings, alert wiring) only through
`self.ctx`, which app.py binds with make_handler(), so it never imports the application and can be read on its own.
"""
import html, json, os, time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse
import events

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

ASSETS = {"/icon.svg": ("icon.svg", "image/svg+xml"), "/favicon.svg": ("favicon.svg", "image/svg+xml"),
          "/favicon.ico": ("favicon.ico", "image/x-icon"), "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
          "/icon-512.png": ("icon-512.png", "image/png")}

PAGE_FILES = {"/app.js": ("app.js", "text/javascript; charset=utf-8"),         # the files the page is made of besides index.html; unlike the icons
              "/style.css": ("style.css", "text/css; charset=utf-8")}           # they are never cached (see route_get)

class Handler(BaseHTTPRequestHandler):
    ctx = None      # the application (its module): state, stores and settings, read at request time. Bound by make_handler().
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
            if not (same or origin.rstrip("/") in self.ctx.ALLOWED_ORIGINS):
                return 403, "origin not allowed"
        return None

    POST_ROUTES = ("/api/alerts/test", "/api/sources/name", "/api/events/clear")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in self.POST_ROUTES: return self.send(404, b"not found", "text/plain")
        bad = self.csrf_problem()
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        bad = self.ctx.password_problem(self.headers.get("X-Edit-Password"), self.client_address[0])
        if bad: return self.send(bad[0], json.dumps({"error": bad[1]}).encode(), "application/json")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 4096: raise ValueError("too large")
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
        except OSError as e:   # disk full / read-only volume: say so instead of dropping the connection
            self.ctx.log(f"POST {path} failed: {e}")
            self.send(500, json.dumps({"error": f"could not save: {e}"}).encode(), "application/json")
    def do_GET(self):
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
        if p == "/healthz": return self.send(200, b"ok", "text/plain")
        if p in ASSETS or p in PAGE_FILES:   # fixed whitelists, so no path from the request ever reaches the filesystem
            name, ctype = ASSETS.get(p) or PAGE_FILES[p]
            try:
                with open(os.path.join(STATIC, name), "rb") as fh: body = fh.read()
            except OSError: return self.send(404, b"not found", "text/plain")
            # Icons rarely change and may be cached for a day. The script and the stylesheet must match the page that loads them, and the page is
            # never cached, so a copy cached from before an upgrade would run or style new markup wrongly: they are fetched fresh every time, like the page.
            return self.send(200, body, ctype, cache="no-store" if p in PAGE_FILES else "public, max-age=86400")
        if p in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as fh: return self.send(200, fh.read(), "text/html; charset=utf-8")
        self.send(404, b"not found", "text/plain")


def make_handler(ctx):
    """A request handler class bound to `ctx`, the application module. Everything the handler needs from the application (state, the stores,
    settings, the payload builders) is looked up on it when a request arrives, so what the application changes later is what gets served."""
    return type("H", (Handler,), {"ctx": ctx})
