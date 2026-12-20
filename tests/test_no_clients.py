"""The clients list (and its renaming, deleting, paging and counters) is gone: nothing asks chrony for clients, nothing sends them to the page."""
import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app
import demodata
import chrony

TRACKING = "A9FEA001,GPS,1,1700000000.0,-0.000002,-0.000001,0.000003,-4.2,0.001,0.01,0.0001,0.0002,16.0,Normal"
def _page():
    """The dashboard as the browser receives it: the markup (index.html), its script (app.js) and its styles (style.css)."""
    out = []
    for name in ("index.html", "app.js", "style.css"):
        with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: out.append(fh.read())
    return "\n".join(out)
PAGE = _page()
with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as _fh: SOURCE = _fh.read()

class Poll(unittest.TestCase):
    def test_chrony_is_never_asked_for_clients(self):
        asked = []
        def run(*a, **kw):
            asked.append(a[0])
            out = {"tracking": [TRACKING], "sources": ["#,*,GPS,0,4,377,3,0,0,0"], "sourcestats": [], "activity": ["1,0,0,0,0"], "serverstats": ["1,0,0,0"]}[a[0]]
            return [r.split(",") for r in out]                    # chronyc() returns split CSV rows
        with mock.patch.object(chrony, "chronyc", side_effect=run): out = chrony.read_chrony()
        self.assertNotIn("clients", asked); self.assertEqual(set(asked), {"activity", "serverstats", "sources", "sourcestats", "tracking"})      # (`sources` is asked twice: addresses, then configured hostnames)
        self.assertNotIn("clients", out)
    def test_the_demo_has_no_clients(self): self.assertNotIn("clients", demodata.demo(True, app.GNSS)[0])

class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]; threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def call(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
        r = c.getresponse(); data = r.read(); c.close(); return r.status, data
    def test_the_status_carries_no_client_data_even_if_chrony_data_somehow_had_some(self):
        st, data = self.call("GET", "/api/status"); d = json.loads(data); self.assertEqual(st, 200)
        self.assertNotIn("names", d); self.assertFalse({"clients", "clients_total"} & set(d.get("chrony") or {}))
    def test_the_client_endpoints_are_gone(self):
        for path, body in (("/api/clients/name", {"host": "10.0.0.1", "name": "x"}), ("/api/clients/delete", {"host": "10.0.0.1"}), ("/api/clients/clear", {})):
            with self.subTest(path=path): self.assertEqual(self.call("POST", path, body)[0], 404)
    def test_the_other_change_endpoints_are_still_there(self): self.assertEqual(app.H.POST_ROUTES, ("/api/alerts/test", "/api/sources/name", "/api/events/clear"))

class Storage(unittest.TestCase):
    def test_only_the_source_names_are_stored(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(app, "SOURCE_NAMES_FILE", os.path.join(d, "source-names.json")):
            app.source_names.clear(); app.set_source_name("time.google.com", "Big G")
        self.assertEqual(os.listdir(d), ["source-names.json"]); app.source_names.clear()
    def test_the_old_helpers_do_not_exist(self):
        for name in ("parse_clients", "busiest", "visible_clients", "forget_client", "forget_all", "set_name", "NAMES_FILE", "BASELINES_FILE", "names", "baselines", "CLIENT_LIMIT"):
            self.assertFalse(hasattr(app, name), name)

class Page(unittest.TestCase):
    def test_no_clients_card_or_code(self):
        for needle in ('id="cli"', 'id="clrAll"', 'id="cps"', 'id="cpager"', "/api/clients", "renderClients", "clientAction", "dropLocally", "clientPageSize", "clients_total", "<span>Clients</span>"):
            self.assertNotIn(needle, PAGE, needle)
    def test_the_shared_pieces_are_still_there(self):                 # source renaming, clearing events and the Telegram test use them
        for needle in ("async function post(", "/api/sources/name", "/api/events/clear", "/api/alerts/test", 'class="cip"', 'id="evMore"'): self.assertIn(needle, PAGE, needle)
    def test_the_backend_no_longer_calls_chronyc_clients(self): self.assertNotIn('chronyc("clients"', SOURCE)

if __name__ == "__main__": unittest.main()
