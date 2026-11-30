"""Client deletion tests (stdlib only): python3 -m unittest discover -s tests -v"""
import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app

def client(host, ntp, drops=0, last=5): return dict(host=host, ntp=ntp, drops=drops, last=last)

class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.names_file, self.base_file = os.path.join(d, "n.json"), os.path.join(d, "b.json")
        mock.patch.object(app, "NAMES_FILE", self.names_file).start(); mock.patch.object(app, "BASELINES_FILE", self.base_file).start()
        mock.patch.object(app, "DEMO", False).start(); mock.patch.object(app, "log").start()
        app.names.clear(); app.baselines.clear()
        self.set_clients([client("10.0.0.1", 100, 2), client("10.0.0.2", 50)], srv=1000)
    def tearDown(self): mock.patch.stopall()
    def set_clients(self, cl, srv=1000): app.state["chrony"] = {"clients": cl, "server": {"ntp_hits": srv}}
    def shown(self, cl, srv=1000): return {c["host"]: (c["ntp"], c["drops"]) for c in app.visible_clients(cl, srv)}
    def saved(self, f):
        with open(f) as fh: return json.load(fh)
    def write(self, f, text):
        with open(f, "w") as fh: fh.write(text)

class Forget(Base):
    def test_removes_name_hides_client_and_persists(self):
        app.set_name("10.0.0.1", "TV")
        r = app.forget_client("10.0.0.1")
        self.assertEqual((r["hidden"], r["removed_name"], r["names"]), (True, True, {}))
        self.assertEqual(self.shown(app.state["chrony"]["clients"]), {"10.0.0.2": (50, 0)})
        self.assertEqual(self.saved(self.names_file), {}); self.assertEqual(self.saved(self.base_file)["10.0.0.1"]["ntp"], 100)
    def test_client_returns_counting_from_zero_when_it_makes_new_requests(self):
        app.forget_client("10.0.0.1")
        self.assertEqual(self.shown([client("10.0.0.1", 107, 3)])["10.0.0.1"], (7, 1))
    def test_nothing_new_stays_hidden(self): app.forget_client("10.0.0.1"); self.assertEqual(self.shown([client("10.0.0.1", 100, 2)]), {})
    def test_unknown_host_still_removes_a_name(self):
        app.set_name("10.9.9.9", "ghost"); r = app.forget_client("10.9.9.9")
        self.assertEqual((r["hidden"], r["removed_name"]), (False, True)); self.assertNotIn("10.9.9.9", app.baselines)
    def test_blank_host_rejected(self):
        with self.assertRaises(ValueError): app.forget_client("  ")
    def test_deleting_twice_is_harmless(self): app.forget_client("10.0.0.1"); app.forget_client("10.0.0.1"); self.assertIn("10.0.0.1", app.baselines)

class Baseline(Base):
    def test_baseline_dropped_when_client_counter_goes_backwards(self):
        app.forget_client("10.0.0.1")                                   # chronyd restarted: counters start again from 0
        self.assertEqual(self.shown([client("10.0.0.1", 3)], srv=4)["10.0.0.1"], (3, 0)); self.assertNotIn("10.0.0.1", app.baselines)
    def test_baseline_dropped_when_server_total_goes_backwards_even_if_client_is_busy(self):
        app.forget_client("10.0.0.1")                                   # client already above the old baseline after a restart
        self.assertEqual(self.shown([client("10.0.0.1", 500)], srv=300)["10.0.0.1"], (500, 0)); self.assertNotIn("10.0.0.1", app.baselines)
    def test_zero_activity_rows_are_never_shown(self): self.assertEqual(self.shown([client("10.0.0.5", 0, 0)]), {})
    def test_stale_baselines_are_pruned_on_load(self):
        old = {"10.0.0.1": dict(ntp=1, drops=0, srv=None, t=1.0), "10.0.0.2": dict(ntp=1, drops=0, srv=None, t=app.time.time())}
        self.write(self.base_file, json.dumps(old)); loaded = app._load_dict(self.base_file, app._valid_baseline)
        self.assertEqual(set(loaded), {"10.0.0.1", "10.0.0.2"})        # loader keeps valid entries; module import prunes by age
    def test_loader_rejects_malformed_entries_and_files(self):
        self.write(self.base_file, json.dumps({"a": dict(ntp="x", drops=0, srv=None, t=1), "b": dict(ntp=1, drops=0, srv=None, t=1), "c": 5}))
        self.assertEqual(set(app._load_dict(self.base_file, app._valid_baseline)), {"b"})
        self.write(self.base_file, "not json"); self.assertEqual(app._load_dict(self.base_file, app._valid_baseline), {})
        self.write(self.base_file, "[1,2]"); self.assertEqual(app._load_dict(self.base_file, app._valid_baseline), {})
        self.assertEqual(app._load_dict("/nonexistent/x.json", app._valid_name), {})

class ForgetAll(Base):
    def test_chrony_reset_succeeds(self):
        app.set_name("10.0.0.1", "TV")
        with mock.patch.object(app, "chronyc", return_value=[]) as c: r = app.forget_all()
        c.assert_called_once_with("clients", "-r", numeric=True)
        self.assertEqual((r["chrony_reset"], r["chrony_error"], r["cleared"], r["removed_names"]), (True, None, 2, 1))
        self.assertEqual((app.names, app.baselines), ({}, {})); self.assertEqual(app.state["chrony"]["clients"], [])
    def test_chrony_reset_unavailable_falls_back_to_dashboard_only(self):
        with mock.patch.object(app, "chronyc", side_effect=RuntimeError("chronyc clients -r failed: 519 Client logging is not active in the daemon")):
            r = app.forget_all()
        self.assertFalse(r["chrony_reset"]); self.assertIn("519", r["chrony_error"]); self.assertEqual(set(app.baselines), {"10.0.0.1", "10.0.0.2"})
        self.assertEqual(self.shown(app.state["chrony"]["clients"]), {})
    def test_chronyc_missing_is_a_fallback_not_a_crash(self):
        with mock.patch.object(app, "chronyc", side_effect=FileNotFoundError("chronyc")): r = app.forget_all()
        self.assertFalse(r["chrony_reset"]); self.assertEqual(len(app.baselines), 2)
    def test_demo_mode_never_calls_chronyc(self):
        with mock.patch.object(app, "DEMO", True), mock.patch.object(app, "chronyc") as c: app.forget_all()
        c.assert_not_called()

class Rollback(Base):
    """If the data cannot be saved, memory must not keep a change that was never stored."""
    def setUp(self):
        super().setUp(); app.set_name("10.0.0.1", "TV")
        self.bad = mock.patch.object(app, "NAMES_FILE", "/nonexistent-dir/n.json"); self.bad.start()
    def test_forget_client_rolls_back(self):
        with self.assertRaises(OSError): app.forget_client("10.0.0.1")
        self.assertEqual(app.names, {"10.0.0.1": "TV"}); self.assertEqual(app.baselines, {})
        self.assertEqual(self.shown(app.state["chrony"]["clients"]), {"10.0.0.1": (100, 2), "10.0.0.2": (50, 0)})
    def test_set_name_rolls_back(self):
        with self.assertRaises(OSError): app.set_name("10.0.0.2", "NAS")
        self.assertEqual(app.names, {"10.0.0.1": "TV"})
        with self.assertRaises(OSError): app.set_name("10.0.0.1", "")                       # removing a name must roll back too
        self.assertEqual(app.names, {"10.0.0.1": "TV"})
    def test_forget_all_rolls_back_stores_and_keeps_rows(self):
        with mock.patch.object(app, "chronyc", side_effect=RuntimeError("no")), self.assertRaises(OSError): app.forget_all()
        self.assertEqual(app.names, {"10.0.0.1": "TV"}); self.assertEqual(app.baselines, {})
        self.assertEqual(len(app.state["chrony"]["clients"]), 2)
    def test_recovers_once_storage_works_again(self):
        with self.assertRaises(OSError): app.forget_client("10.0.0.1")
        self.bad.stop(); r = app.forget_client("10.0.0.1")
        self.assertEqual((r["hidden"], r["names"]), (True, {}))

class Http(Base):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Content-Type": "application/json", **(headers or {})}
        c.request(method, path, body=None if body is None else (body if isinstance(body, str) else json.dumps(body)), headers=h)
        r = c.getresponse(); data = r.read(); c.close()
        try: return r.status, json.loads(data)
        except ValueError: return r.status, data
    def status_clients(self): return [c["host"] for c in self.call("GET", "/api/status")[1]["chrony"]["clients"]]
    def test_delete_endpoint_end_to_end(self):
        self.call("POST", "/api/clients/name", {"host": "10.0.0.1", "name": "TV"})
        self.assertEqual(self.status_clients(), ["10.0.0.1", "10.0.0.2"])
        st, out = self.call("POST", "/api/clients/delete", {"host": "10.0.0.1"})
        self.assertEqual((st, out["hidden"], out["removed_name"], out["names"]), (200, True, True, {}))
        self.assertEqual(self.status_clients(), ["10.0.0.2"]); self.assertEqual(self.call("GET", "/api/status")[1]["names"], {})
    def test_clear_endpoint(self):
        with mock.patch.object(app, "chronyc", return_value=[]): st, out = self.call("POST", "/api/clients/clear", {})
        self.assertEqual((st, out["chrony_reset"], out["cleared"]), (200, True, 2)); self.assertEqual(self.status_clients(), [])
    def test_bad_requests(self):
        self.assertEqual(self.call("POST", "/api/clients/delete", {})[0], 400)               # missing host
        self.assertEqual(self.call("POST", "/api/clients/delete", {"host": ""})[0], 400)
        self.assertEqual(self.call("POST", "/api/clients/delete", "[1]")[0], 400)            # not an object
        self.assertEqual(self.call("POST", "/api/clients/clear", "")[0], 400)                # empty body
        self.assertEqual(self.call("POST", "/api/clients/nope", {})[0], 404)
    def test_csrf_protection_applies_to_the_new_endpoints(self):
        for path, body in (("/api/clients/delete", {"host": "10.0.0.1"}), ("/api/clients/clear", {})):
            self.assertEqual(self.call("POST", path, body, {"Origin": "http://evil.example"})[0], 403, path)
            self.assertEqual(self.call("POST", path, body, {"Sec-Fetch-Site": "cross-site"})[0], 403, path)
            self.assertEqual(self.call("POST", path, json.dumps(body), {"Content-Type": "text/plain"})[0], 415, path)
            self.assertEqual(self.call("POST", path, body, {"Origin": f"http://127.0.0.1:{self.port}"})[0], 200, path)
    def test_rejected_requests_change_nothing(self):
        self.call("POST", "/api/clients/name", {"host": "10.0.0.1", "name": "TV"})
        self.call("POST", "/api/clients/delete", {"host": "10.0.0.1"}, {"Origin": "http://evil.example"})
        self.assertEqual(app.names, {"10.0.0.1": "TV"}); self.assertEqual(app.baselines, {})
    def test_unwritable_storage_returns_a_json_error_not_a_dropped_connection(self):
        with mock.patch.object(app, "NAMES_FILE", "/nonexistent-dir/n.json"):
            for path, body in (("/api/clients/name", {"host": "10.0.0.1", "name": "x"}), ("/api/clients/delete", {"host": "10.0.0.1"})):
                st, out = self.call("POST", path, body); self.assertEqual(st, 500, path); self.assertIn("could not save", out["error"])

if __name__ == "__main__": unittest.main()
