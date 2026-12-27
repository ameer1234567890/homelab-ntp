"""How the Python modules fit together: chrony.py, demodata.py and httpapi.py never import app.py; the handler works from the context it is bound to."""
import http.client, json, os, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app, demodata, events, httpapi
from sourcehistory import SourceHistory

class Independence(unittest.TestCase):
    def test_the_leaf_modules_import_without_the_application(self):
        out = subprocess.run([sys.executable, "-c", "import sys; import chrony, demodata, durable, gpsd, httpapi, notices, watchdog; print('app' in sys.modules)"], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "False"), out.stderr)
    def test_no_module_other_than_the_application_names_it(self):
        for name in ("chrony.py", "demodata.py", "durable.py", "gpsd.py", "httpapi.py", "notices.py", "watchdog.py", "alerts.py", "events.py", "served.py", "sourcehistory.py", "sourcenames.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh: text = fh.read()
            self.assertNotRegex(text, r"(?m)^\s*(import app\b|from app import)", name)
    def test_the_application_does_not_run_chronyc_itself_any_more(self):
        self.assertFalse(hasattr(app, "chronyc")); self.assertFalse(hasattr(app, "subprocess"))

class Binding(unittest.TestCase):
    def test_the_application_binds_the_handler_to_itself(self):
        self.assertTrue(issubclass(app.H, httpapi.Handler)); self.assertIs(app.H.ctx, app); self.assertEqual(app.H.POST_ROUTES, httpapi.Handler.POST_ROUTES)
    def test_every_handler_class_has_its_own_context(self):
        a, b = SimpleNamespace(name="a"), SimpleNamespace(name="b"); ha, hb = httpapi.make_handler(a), httpapi.make_handler(b)
        self.assertIs(ha.ctx, a); self.assertIs(hb.ctx, b); self.assertIsNone(httpapi.Handler.ctx)
    def test_the_handler_serves_whatever_its_context_holds_when_the_request_arrives(self):
        class Store:                                                      # a stand-in for the history store: no application anywhere
            def query(self, span): return {"span": span, "points": [], "from": "the fake"}
        ctx = SimpleNamespace(HIST_RANGES={"1h": 3600}, HISTORY=Store(), EVENTS=events.EventLog(None), ALLOWED_HOSTS=set(), poll_age=lambda: 0.0, stuck_for=lambda: None, HEALTH_MAX_AGE=30.0, ALERTS=SimpleNamespace(active=lambda: []))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.make_handler(ctx)); threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def get(path):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5); c.request("GET", path); r = c.getresponse(); body = r.read(); c.close(); return r.status, body
            self.assertEqual(json.loads(get("/api/history?range=1h")[1])["from"], "the fake")
            self.assertEqual(get("/api/history?range=24h")[0], 400)           # the ranges come from the context too
            ctx.HIST_RANGES = {"1h": 3600, "24h": 86400}                       # changed after the server started...
            self.assertEqual(get("/api/history?range=24h")[0], 200)           # ...and the next request sees it
            self.assertEqual(get("/healthz"), (200, b"ok")); self.assertEqual(get("/nope")[0], 404)
            self.assertEqual(json.loads(get("/api/events")[1])["active"], [])
        finally: srv.shutdown(); srv.server_close()

class Demo(unittest.TestCase):
    GNSS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 6: "GLONASS"}
    def test_the_demo_data_needs_only_what_it_is_given(self):
        ch, g = demodata.demo(True, self.GNSS); self.assertEqual(ch["sources"][0]["name"], "GPS"); self.assertTrue(g["sats"]); self.assertEqual({s["gnss_name"] for s in g["sats"]} - set(self.GNSS.values()), set())
        ch, g = demodata.demo(False, self.GNSS); self.assertNotIn("GPS", [s["name"] for s in ch["sources"]]); self.assertEqual(g, {"disabled": True}); self.assertEqual(ch["tracking"]["refid"], "162.159.200.1")
    def test_the_seeders_go_back_as_far_as_the_store_keeps(self):
        short, long_ = SourceHistory(None, retention=3600), SourceHistory(None, retention=86400)
        demodata.seed_demo_source_history(short, now=1_800_000_000); demodata.seed_demo_source_history(long_, now=1_800_000_000)
        self.assertLess(short.count(), long_.count() / 20); self.assertGreaterEqual(min(d[0][0] for d in long_.series.values()), 1_800_000_000 - 86400)
    def test_the_application_asks_for_the_demo_with_its_own_settings(self):
        ch, g = demodata.demo(app.GPS_ENABLED, app.GNSS); self.assertEqual(set(ch), {"tracking", "sources", "activity", "server"})

if __name__ == "__main__": unittest.main()
