"""/healthz: 200 while chrony is being read, 503 once the last successful poll is too old."""
import http.client, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app

class Health(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        self.t = [1000.0]; mock.patch.object(app.time, "monotonic", lambda: self.t[0]).start()
        mock.patch.object(app, "_polled_at", [self.t[0]]).start(); mock.patch.object(app, "HEALTH_MAX_AGE", 30.0).start()
        mock.patch.object(app, "log").start(); mock.patch.object(app, "record").start(); mock.patch.object(app, "CHRONYC_MISSING", False).start()
        mock.patch.object(app, "DEMO", False).start(); mock.patch.object(app, "GPS_ENABLED", False).start()
        mock.patch.object(app.HISTORY, "add").start(); mock.patch.object(app.SRCHIST, "observe").start()
        mock.patch.dict(app.state).start()
    def tearDown(self): mock.patch.stopall()
    def health(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", "/healthz"); r = c.getresponse(); out = r.status, r.read(); c.close(); return out
    def poll(self, ok=True):
        ch = dict(tracking=dict(refid="GPS", offset=0.0, freq_ppm=0.0), sources=[], server={})
        with mock.patch.object(app, "read_chrony", **({"return_value": ch} if ok else {"side_effect": RuntimeError("down")})): app.poll_once()

    def test_healthy_until_the_limit_then_503(self):
        self.t[0] += 30; self.assertEqual(self.health(), (200, b"ok"))
        self.t[0] += 1; self.assertEqual(self.health(), (503, b"stale: no successful chrony poll for 31s"))
    def test_failed_polls_do_not_count_and_a_good_one_recovers(self):
        self.t[0] += 31; self.poll(ok=False); self.assertEqual(self.health()[0], 503)
        self.poll(); self.assertEqual(self.health(), (200, b"ok"))
    def test_a_wall_clock_step_does_not_matter(self):
        with mock.patch.object(app.time, "time", return_value=4e9): self.assertEqual(self.health()[0], 200)

if __name__ == "__main__": unittest.main()
