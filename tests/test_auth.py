"""EDIT_PASSWORD: every dashboard change needs it; reads stay open (stdlib only)."""
import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import quote
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app

PW = "s3cret pässword/ü"
ROUTES = {"/api/clients/name": {"host": "10.0.0.1", "name": "x"}, "/api/clients/delete": {"host": "10.0.0.1"}, "/api/clients/clear": {},
          "/api/alerts/test": {}, "/api/sources/name": {"key": "a", "name": "b"}, "/api/events/clear": {}}


class Auth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        mock.patch.object(app, "log").start(); mock.patch.object(app, "EDIT_PASSWORD", PW).start(); app._auth_fails.clear()
    def tearDown(self): mock.patch.stopall(); app._auth_fails.clear()
    def call(self, method, path, body=None, pw=None):
        h = {"Content-Type": "application/json"}
        if pw is not None: h["X-Edit-Password"] = quote(pw)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse(); data = r.read(); c.close()
        try: return r.status, json.loads(data)
        except ValueError: return r.status, data

    def test_every_change_endpoint_requires_the_password(self):
        for path, body in ROUTES.items():
            with self.subTest(path=path):
                st, out = self.call("POST", path, body); self.assertEqual((st, out["error"]), (401, "password required"))
        self.assertEqual(len(app._auth_fails), 0)          # a missing password is not a guess
    def test_wrong_password_rejected(self):
        for path, body in ROUTES.items():
            with self.subTest(path=path):
                st, out = self.call("POST", path, body, pw="nope"); self.assertEqual((st, out["error"]), (401, "wrong password"))
                app._auth_fails.clear()
    def test_correct_password_passes_the_check_including_non_ascii(self):
        with mock.patch.object(app, "set_source_name", return_value={}) as m:
            st, out = self.call("POST", "/api/sources/name", ROUTES["/api/sources/name"], pw=PW)
        self.assertEqual(st, 200); m.assert_called_once()
    def test_reading_needs_no_password_and_status_says_locked_without_leaking_it(self):
        st, d = self.call("GET", "/api/status"); self.assertEqual(st, 200); self.assertTrue(d["edit_locked"]); self.assertNotIn(PW, json.dumps(d))
    def test_lockout_after_repeated_wrong_guesses_even_for_the_right_password(self):
        for _ in range(app.AUTH_MAX_FAILS): self.assertEqual(self.call("POST", "/api/clients/clear", {}, pw="bad")[0], 401)
        st, out = self.call("POST", "/api/clients/clear", {}, pw=PW); self.assertEqual(st, 429); self.assertIn("too many", out["error"])
    def test_lockout_expires(self):
        for _ in range(app.AUTH_MAX_FAILS): self.call("POST", "/api/clients/clear", {}, pw="bad")
        app._auth_fails.clear(); app._auth_fails.extend([0.0] * app.AUTH_MAX_FAILS)       # all guesses long ago
        with mock.patch.object(app, "forget_all", return_value={"ok": True}):
            self.assertEqual(self.call("POST", "/api/clients/clear", {}, pw=PW)[0], 200)
    def test_csrf_check_still_comes_first(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api/clients/clear", body="{}", headers={"Content-Type": "text/plain", "X-Edit-Password": quote(PW)})
        self.assertEqual(c.getresponse().status, 415)


class Unset(unittest.TestCase):
    def test_no_password_means_open(self):
        with mock.patch.object(app, "EDIT_PASSWORD", ""):
            self.assertIsNone(app.password_problem(None)); self.assertIsNone(app.password_problem("anything"))
