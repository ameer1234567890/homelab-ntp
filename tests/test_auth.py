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
        mock.patch.object(app, "log").start(); mock.patch.object(app, "EDIT_PASSWORD", PW).start(); app._auth_reset()
    def tearDown(self): mock.patch.stopall(); app._auth_reset()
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
                app._auth_reset()
    def test_correct_password_passes_the_check_including_non_ascii(self):
        with mock.patch.object(app, "set_source_name", return_value={}) as m:
            st, out = self.call("POST", "/api/sources/name", ROUTES["/api/sources/name"], pw=PW)
        self.assertEqual(st, 200); m.assert_called_once()
    def test_reading_needs_no_password_and_status_says_locked_without_leaking_it(self):
        st, d = self.call("GET", "/api/status"); self.assertEqual(st, 200); self.assertTrue(d["edit_locked"]); self.assertNotIn(PW, json.dumps(d))
    def test_lockout_after_repeated_wrong_guesses_even_for_the_right_password(self):
        for _ in range(app.AUTH_MAX_FAILS): self.assertEqual(self.call("POST", "/api/clients/clear", {}, pw="bad")[0], 401)
        st, out = self.call("POST", "/api/clients/clear", {}, pw=PW); self.assertEqual(st, 429); self.assertIn("too many", out["error"])
    def test_lockout_expires_after_the_window(self):
        for _ in range(app.AUTH_MAX_FAILS): self.assertEqual(self.call("POST", "/api/clients/clear", {}, pw="bad")[0], 401)
        self.assertEqual(self.call("POST", "/api/clients/clear", {}, pw=PW)[0], 429)
        later = app.time.time() + app.AUTH_WINDOW + 1
        with mock.patch.object(app.time, "time", return_value=later): self.assertIsNone(app.password_problem(quote(PW), "127.0.0.1"))
    def test_csrf_check_still_comes_first(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api/clients/clear", body="{}", headers={"Content-Type": "text/plain", "X-Edit-Password": quote(PW)})
        self.assertEqual(c.getresponse().status, 415)


class Unset(unittest.TestCase):
    def test_no_password_means_open(self):
        with mock.patch.object(app, "EDIT_PASSWORD", ""):
            self.assertIsNone(app.password_problem(None)); self.assertIsNone(app.password_problem("anything"))


class PerAddress(unittest.TestCase):
    """Each client address is locked out on its own; a backstop covers guessing from many addresses at once."""
    def setUp(self):
        self.t = [1000.0]; app._auth_reset(); mock.patch.object(app, "EDIT_PASSWORD", PW).start(); mock.patch.object(app, "log").start()
        self.ev = []; mock.patch.object(app, "record", lambda *a: self.ev.append(a)).start(); mock.patch.object(app.time, "time", lambda: self.t[0]).start()
    def tearDown(self): mock.patch.stopall(); app._auth_reset()
    def guess(self, ip, pw="nope"): return app.password_problem(quote(pw), ip)
    def lock(self, ip):
        for _ in range(app.AUTH_MAX_FAILS): self.assertEqual(self.guess(ip)[0], 401)

    def test_one_address_locked_does_not_affect_another(self):
        self.lock("10.0.0.5")
        st, msg = self.guess("10.0.0.5", PW); self.assertEqual(st, 429); self.assertIn("from this address", msg)          # even the right password is refused for the locked address
        self.assertIsNone(self.guess("10.0.0.6", PW))                                                                      # a neighbour is unaffected
        self.assertEqual(self.guess("10.0.0.7")[0], 401)
    def test_the_wait_shown_counts_down(self):
        self.lock("10.0.0.5"); self.t[0] += 20; self.assertIn("try again in 41s", self.guess("10.0.0.5")[1])
    def test_lock_ends_after_the_window(self):
        self.lock("10.0.0.5"); self.t[0] += app.AUTH_WINDOW + 1; self.assertIsNone(self.guess("10.0.0.5", PW))
    def test_guesses_age_out_one_by_one(self):
        for _ in range(4): self.guess("10.0.0.5")
        self.t[0] += app.AUTH_WINDOW + 1; self.assertEqual(self.guess("10.0.0.5")[0], 401)        # 4 old guesses expired: this is only the first of a new window
        self.assertEqual(len(app._auth_fails["10.0.0.5"]), 1)
    def test_the_right_password_clears_that_addresss_count(self):
        for _ in range(4): self.guess("10.0.0.5")
        self.assertIsNone(self.guess("10.0.0.5", PW))
        for _ in range(4): self.assertEqual(self.guess("10.0.0.5")[0], 401)                       # 4 more are fine: the count restarted
    def test_a_missing_password_is_not_a_guess(self):
        for _ in range(20): self.assertEqual(app.password_problem(None, "10.0.0.5"), (401, "password required"))
        self.assertEqual((len(app._auth_fails), len(app._auth_all)), (0, 0))
    def test_unset_password_never_locks(self):
        with mock.patch.object(app, "EDIT_PASSWORD", ""):
            for _ in range(50): self.assertIsNone(self.guess("10.0.0.5"))

    def test_ipv6_privacy_addresses_share_one_count_per_64(self):
        for i in range(app.AUTH_MAX_FAILS): self.guess(f"2001:db8:1:2:{i:x}::{i + 1:x}")           # a different address in the same /64 every time
        self.assertEqual(self.guess("2001:db8:1:2:ffff::1")[0], 429)
        self.assertEqual(self.guess("2001:db8:1:3::1")[0], 401)                                    # the next /64 is someone else
    def test_address_normalisation(self):
        k = app.client_key
        self.assertEqual(k("192.168.1.9"), "192.168.1.9"); self.assertEqual(k("::ffff:192.168.1.9"), "192.168.1.9")
        self.assertEqual(k("fe80::1%eth0"), "fe80::/64"); self.assertEqual(k("2001:DB8:0:0:0:0:0:1"), k("2001:db8::99"))
        self.assertEqual(k("not an ip"), "not an ip"); self.assertEqual(k(None), "None")

    def test_many_addresses_hit_the_backstop(self):
        per = app.AUTH_MAX_FAILS - 1                                                              # each address stays just under its own limit
        for n in range(app.AUTH_GLOBAL_MAX // per): [self.guess(f"10.0.1.{n}") for _ in range(per)]
        while len(app._auth_all) < app.AUTH_GLOBAL_MAX: self.guess("10.0.2.1")
        st, msg = self.guess("10.0.9.9", PW); self.assertEqual(st, 429); self.assertIn("across the network", msg)
        self.t[0] += app.AUTH_WINDOW + 1; self.assertIsNone(self.guess("10.0.9.9", PW))
    def test_memory_stays_bounded(self):
        for n in range(500): self.guess(f"10.9.{n // 250}.{n % 250}")
        self.assertLessEqual(len(app._auth_fails), app.AUTH_GLOBAL_MAX); self.assertLessEqual(len(app._auth_all), app.AUTH_GLOBAL_MAX)
        self.t[0] += app.AUTH_WINDOW + 1; self.guess("10.0.0.1"); self.assertEqual(len(app._auth_fails), 1)            # old entries are purged

    def test_a_lockout_leaves_one_event_without_the_password(self):
        self.lock("10.0.0.5"); [self.guess("10.0.0.5") for _ in range(3)]
        self.assertEqual(len(self.ev), 1); level, kind, title, detail = self.ev[0]
        self.assertEqual((level, kind, title), ("warn", "security", "Repeated wrong passwords")); self.assertIn("10.0.0.5", detail); self.assertNotIn("nope", detail); self.assertNotIn(PW, detail)
    def test_the_backstop_leaves_its_own_event(self):
        for n in range(app.AUTH_GLOBAL_MAX): self.guess(f"10.1.{n // 4}.{n % 4}")
        self.assertIn("Many wrong passwords across the network", [e[2] for e in self.ev])
