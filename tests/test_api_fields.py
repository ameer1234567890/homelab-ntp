"""Every field the JSON API returns is either read by the page or documented in the README or docs/api.md: nothing is sent that nobody uses."""
import http.client, json, os, re, sys, tempfile, threading, time, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app, chrony, demodata, events, served
from sourcehistory import SourceHistory

def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh: return fh.read()
JS, DOCS = read("static/app.js"), read("README.md") + read("docs/api.md")

def keys(value, path=""):
    """Every key path in a JSON value, as dotted names; lists of objects contribute the union of their items' keys."""
    out = set()
    if isinstance(value, dict):
        for k, v in value.items(): out.add((path + "." + k).lstrip(".")); out |= keys(v, path + "." + k)
    elif isinstance(value, list):
        for item in value: out |= keys(item, path + "[]")
    return out

def mentioned(name, text): return re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", text) is not None

class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]; threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        hist = app.History(None, 10); demodata.seed_demo_history(hist); srcs = SourceHistory(None); demodata.seed_demo_source_history(srcs); sv = served.Served(None); demodata.seed_demo_served(sv)
        log = events.EventLog(None); demodata.seed_demo_events(log); ch, g = demodata.demo(True, app.GNSS)
        for p in (mock.patch.object(app, "EVENTS", log), mock.patch.object(app, "HISTORY", hist), mock.patch.object(app, "SRCHIST", srcs), mock.patch.object(app, "SERVED", sv),
                  mock.patch.object(app, "ALERT_ON", {"sync", "gps", "falseticker", "offset", "sats", "spike"}), mock.patch.dict(app.state, {"chrony": ch, "gps": g, "error": None})): p.start()
    def tearDown(self): mock.patch.stopall()
    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", path); r = c.getresponse(); body = r.read(); c.close(); self.assertEqual(r.status, 200, path); return json.loads(body)
    ENDPOINTS = ["/api/status", "/api/history?range=1h", "/api/source-history?range=24h", "/api/request-rate?range=24h", "/api/events"]

    def test_the_fields_that_were_removed_stay_removed(self):
        k = keys(self.get("/api/status"))
        for gone in ("gps.epx", "gps.epy", "gps.speed", "chrony.server.cmd_hits", "alerts.last_sent", "alerts.limits.spike_min_rps"): self.assertNotIn(gone, k, gone)
    def test_what_the_other_endpoint_still_carries_for_the_floor(self):
        self.assertIn("min_rps", self.get("/api/request-rate?range=24h")["alert"])                 # the page reads it there
    def test_every_field_is_read_by_the_page_or_documented(self):
        unused = {}
        for ep in self.ENDPOINTS:
            for k in sorted(keys(self.get(ep))):
                leaf = re.split(r"[.\[\]]+", k)[-1] or k
                if not mentioned(leaf, JS) and not mentioned(leaf, DOCS): unused.setdefault(ep, []).append(k)
        self.assertEqual(unused, {}, "sent to the browser but read nowhere in app.js or the README: remove it, or document it in the table in docs/api.md if it is meant for other clients")
    def test_the_check_has_something_to_look_at(self):
        total = sum(len(keys(self.get(ep))) for ep in self.ENDPOINTS); self.assertGreater(total, 100)

def unread(value):
    """The key paths in `value` that neither the page nor the docs mention."""
    return sorted(k for k in keys(value) if not any(mentioned(w, JS) or mentioned(w, DOCS) for w in [re.split(r"[.\[\]]+", k)[-1] or k]))

class RealCodePaths(unittest.TestCase):
    """The tests above run on the demo module's data. These run the code that builds the same fields from real chrony and gpsd output."""
    TRACKING = "A9FEA001,GPS,1,1700000000.0,-0.000002,-0.000001,0.000003,-4.2,0.001,0.01,0.0001,0.0002,16.0,Normal"
    @staticmethod
    def rows(*lines): return [l.split(",") for l in lines]
    def test_what_the_chrony_parsers_produce_is_all_used(self):
        r = self.rows
        for label, value in (("tracking", chrony.parse_tracking(r(self.TRACKING))), ("sources", chrony.parse_sources(r("#,*,GPS,0,4,377,3,0,0,0", "^,+,162.159.200.1,3,6,377,10,0.0001,0.0002,0.0003"))[0]),
                             ("sourcestats", chrony.parse_sourcestats(r("GPS,10,5,300,-0.001,0.050,0.000001,0.000002"))[0]["GPS"]), ("activity", chrony.parse_activity(r("5,0,0,0,1"))),
                             ("serverstats", chrony.parse_serverstats(r("100,5,7,3")))):
            self.assertEqual(unread(value), [], f"chrony.parse_{label} produces fields nothing reads")
    def test_serverstats_is_the_three_counters_the_app_uses_whatever_chrony_version(self):
        for row in ("100,5,7,3", "100,5,7,3,0,0,0,1,0,0,0"):                                    # newer chrony versions append columns
            self.assertEqual(set(chrony.parse_serverstats(self.rows(row))), {"ntp_hits", "nke_hits", "ntp_drops"})
    def test_what_a_gps_fix_exposes_is_all_used(self):
        tpv = {"class": "TPV", "device": "/dev/ttyACM0", "mode": 3, "time": "2026-12-01T10:00:00.000Z", "ept": 0.005, "lat": 4.69, "lon": 73.0, "altMSL": 2.0, "altHAE": 3.1, "track": 12.0, "magtrack": 11.0,
               "speed": 0.1, "climb": 0.0, "epx": 3.2, "epy": 3.8, "epv": 5.0, "eps": 0.5, "epd": 20.0, "epc": 1.0, "geoidSep": -1.1, "eph": 4.0, "sep": 5.0}
        sky = {"class": "SKY", "hdop": 0.9, "vdop": 1.2, "pdop": 1.6, "nSat": 2, "uSat": 1,
               "satellites": [{"PRN": 5, "el": 45, "az": 90, "ss": 40, "used": True, "gnssid": 0, "svid": 5}, {"PRN": 71, "el": 20, "az": 200, "ss": 31, "used": False, "gnssid": 6, "svid": 7}]}
        with mock.patch.dict(app.GPS.data, {"tpv": tpv, "sky": sky, "seen": time.time()}, clear=True): snapshot = app.gps_snapshot()
        self.assertTrue(snapshot["connected"] and snapshot["sats"]); self.assertEqual(unread(snapshot), [], "app.gps_snapshot exposes fields nothing reads")
        for gone in ("speed", "epx", "epy"): self.assertNotIn(gone, snapshot)

if __name__ == "__main__": unittest.main()
