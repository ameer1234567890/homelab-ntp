"""What the server refuses: bad lengths, foreign host names, silent connections, endless source names, a broken password file."""
import http.client, json, os, socket, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app, httpapi

class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        mock.patch.object(app, "EDIT_PASSWORD", "").start(); mock.patch.object(app, "ALLOWED_HOSTS", set()).start(); self.addCleanup(mock.patch.stopall)
    def call(self, method, path, host="127.0.0.1", body=None, length=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); self.addCleanup(c.close)
        c.putrequest(method, path, skip_host=True); c.putheader("Host", host)
        if body is not None:
            c.putheader("Content-Type", "application/json"); c.putheader("Content-Length", str(len(body) if length is None else length))
        c.endheaders(body); r = c.getresponse(); return r.status, r.read()

    def test_a_length_outside_the_limit_is_refused_without_reading(self):
        for n in (-1, 4097, "x"):
            with self.subTest(n): self.assertEqual(self.call("POST", "/api/sources/name", body=b"", length=n)[0], 400)
    def test_a_foreign_name_is_refused_for_reading_and_changing(self):
        for method, path, body in (("GET", "/", None), ("GET", "/api/status", None), ("POST", "/api/events/clear", b"{}")):
            with self.subTest(path): self.assertEqual(self.call(method, path, "evil.example:8080", body)[0], 421)
    def test_a_listed_name_is_served(self):
        with mock.patch.object(app, "ALLOWED_HOSTS", {"ntp.example.com"}): self.assertEqual(self.call("GET", "/", "NTP.example.com.:443")[0], 200)
    def test_which_names_work_without_listing(self):
        for host in ("192.168.1.5", "192.168.1.5:8080", "[fd00::1]:8080", "localhost:80", "atticpi", "atticpi.local", "ntp.lan:5433", "x.home.arpa", None):
            with self.subTest(host): self.assertTrue(httpapi.host_allowed(host))
        for host in ("evil.example", "192.168.1.5.evil.example", "local.evil.com", "evil.local.com", ""):
            with self.subTest(host): self.assertFalse(httpapi.host_allowed(host))
        self.assertTrue(httpapi.host_allowed("evil.example", {"*"}))
    def test_a_silent_connection_is_closed(self):
        self.assertEqual(app.H.timeout, 30)
        with mock.patch.object(app.H, "timeout", 0.2), socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            self.assertEqual(s.recv(1), b"")
    def test_source_names_are_limited_but_can_still_be_changed_and_removed(self):
        with mock.patch.dict(app.source_names, clear=True), mock.patch.object(app, "MAX_SOURCE_NAMES", 2), mock.patch.object(app, "_persist"):
            app.set_source_name("a", "A"); app.set_source_name("b", "B")
            with self.assertRaises(ValueError): app.set_source_name("c", "C")
            app.set_source_name("a", "A2"); app.set_source_name("b", ""); app.set_source_name("c", "C")
            self.assertEqual(app.source_names, {"a": "A2", "c": "C"})

class PasswordFile(unittest.TestCase):
    """Read at import time, so each case uses a fresh interpreter."""
    def problem(self, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("EDIT_PASSWORD")}
        code = "import app, json; print(json.dumps(app.password_problem(None)))"
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**base, "DATA_DIR": tempfile.mkdtemp(), **env}, capture_output=True, text=True, timeout=60, check=True).stdout
        return json.loads(out.strip().splitlines()[-1])
    def test_missing_or_empty_blocks_changes(self):
        empty = os.path.join(tempfile.mkdtemp(), "e"); open(empty, "w").close()
        for path in ("/nonexistent/secret", empty):
            with self.subTest(path): self.assertEqual(self.problem(EDIT_PASSWORD_FILE=path)[0], 503)
    def test_unset_stays_open(self): self.assertIsNone(self.problem())

if __name__ == "__main__": unittest.main()
