"""A hung dashboard is restarted; one that only cannot read chrony is left alone."""
import os, socket, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app, supervisor, watchdog

class Decision(unittest.TestCase):
    def setUp(self):
        self.t = [0.0]; self.answer = "no answer"
        self.dog = watchdog.Watchdog(1, log=lambda m: None, now=lambda: self.t[0], probe=lambda port: self.answer)
    def check(self, after):
        self.t[0] += after; return self.dog.should_restart()
    def test_nothing_is_checked_during_the_grace_period(self): self.assertFalse(self.check(59)); self.assertEqual(self.dog.failures, 0)
    def test_three_failures_in_a_row_restart_it(self): self.assertEqual([self.check(60), self.check(30), self.check(30)], [False, False, True])
    def test_a_good_answer_starts_the_count_again(self):
        self.check(60); self.check(30); self.answer = None; self.check(30); self.answer = "x"
        self.assertEqual([self.check(30), self.check(30), self.check(30)], [False, False, True])
    def test_a_restart_gets_a_new_grace_period(self):
        self.check(60); self.check(30); self.check(30); self.dog.reset(); self.assertFalse(self.check(59)); self.assertEqual(self.dog.failures, 0)

class Chrony(unittest.TestCase):
    def setUp(self):
        self.t = [0.0]; self.answer = "506 Cannot talk to daemon"
        self.dog = watchdog.Watchdog(None, log=lambda m: None, now=lambda: self.t[0], probe=lambda _: self.answer, only_after_success=True)
    def check(self, after=60):
        self.t[0] += after; return self.dog.should_restart()
    def test_one_that_never_answered_is_left_alone(self): self.assertEqual([self.check() for _ in range(6)], [False] * 6)
    def test_one_that_stops_answering_is_restarted_even_across_restarts(self):
        hung, self.answer = self.answer, None; self.check(); self.answer = hung
        self.assertEqual([self.check(), self.check(), self.check()], [False, False, True])
        self.dog.reset(); self.assertEqual([self.check(), self.check(), self.check()], [False, False, True])
    def test_probe(self):
        done = lambda rc: mock.patch.object(watchdog.subprocess, "run", return_value=mock.Mock(returncode=rc, stdout="506 Cannot talk to daemon\n", stderr=""))
        with done(0): self.assertIsNone(watchdog.probe_chrony())
        with done(1): self.assertEqual(watchdog.probe_chrony(), "506 Cannot talk to daemon")
        with mock.patch.object(watchdog.subprocess, "run", side_effect=watchdog.subprocess.TimeoutExpired("chronyc", 8)):
            self.assertIn("no answer", watchdog.probe_chrony())

class HungFromTheStart(unittest.TestCase):
    def setUp(self):
        self.t, self.answer, self.said = [0.0], "no answer", []
        self.dog = watchdog.Watchdog(None, log=self.said.append, now=lambda: self.t[0], probe=lambda _: self.answer,
                                     only_after_success=True, startup_limit=600)
    def seconds_until_restart(self, at_most=3600):
        began = self.t[0]
        while self.t[0] - began < at_most:
            self.t[0] += 30
            if self.dog.should_restart(): return self.t[0] - began
    def test_restarted_after_the_longer_limit_three_times_then_left_alone(self):
        for _ in range(3):
            self.assertEqual(self.seconds_until_restart(), 600); self.dog.reset()
        self.assertIsNone(self.seconds_until_restart(86400)); self.assertIn("left alone", self.said[-1])
    def test_once_it_answers_the_usual_count_applies(self):
        self.seconds_until_restart(); self.dog.reset(); self.answer = None; self.assertIsNone(self.seconds_until_restart(120))
        self.answer = "gone"; self.assertEqual(self.seconds_until_restart(), 90)
    def test_only_chronyd_gets_it(self):
        dogs = supervisor.watchdogs({"gpsd": [], "chronyd": [], "dashboard": []})
        self.assertEqual({n: d.startup_limit for n, d in dogs.items()}, {"dashboard": None, "chronyd": 600, "gpsd": None})

class Gpsd(unittest.TestCase):
    def listen(self):
        s = socket.socket(); self.addCleanup(s.close); s.bind(("127.0.0.1", 0)); s.listen(); return s
    def test_one_that_greets_is_alive(self):
        s = self.listen()
        def greet():
            c, _ = s.accept()
            with c: c.sendall(b'{"class":"VERSION"}\n')
        threading.Thread(target=greet, daemon=True).start()
        self.assertIsNone(watchdog.probe_gpsd(s.getsockname()[1]))
    def test_one_that_accepts_and_says_nothing_is_not(self):
        self.assertIn("no greeting", watchdog.probe_gpsd(self.listen().getsockname()[1], timeout=0.2))
    def test_it_is_watched_only_when_it_runs(self):
        self.assertIn("gpsd", supervisor.watchdogs({"gpsd": [], "dashboard": []}))
        self.assertNotIn("gpsd", supervisor.watchdogs({"dashboard": []}))

class Delay(unittest.TestCase):
    def setUp(self):
        self.t = [1000.0]; self.b = watchdog.Backoff(now=lambda: self.t[0])
    def run_for(self, seconds):
        self.b.started(); self.t[0] += seconds; return self.b.exited()
    def test_quick_exits_double_the_delay_up_to_a_minute(self): self.assertEqual([self.run_for(1) for _ in range(8)], [3, 6, 12, 24, 48, 60, 60, 60])
    def test_a_service_that_stayed_up_starts_over(self):
        for _ in range(5): self.run_for(1)
        self.assertEqual([self.run_for(60), self.run_for(1)], [3, 6])

class Probe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        mock.patch.object(app, "poll_age", return_value=0.0).start(); mock.patch.object(app, "_beat", [None]).start(); self.addCleanup(mock.patch.stopall)
    def test_healthy(self): self.assertIsNone(watchdog.probe(self.port))
    def test_chrony_being_unreadable_is_not_a_hang(self):
        with mock.patch.object(app, "poll_age", return_value=9999.0): self.assertIsNone(watchdog.probe(self.port))
    def test_a_stopped_poll_loop_is(self):
        app._beat[0] = app.time.monotonic() - app.STUCK_AFTER - 5
        self.assertTrue(watchdog.probe(self.port).startswith("stuck: "))
    def test_a_server_that_never_answers_is(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); s.listen()
            self.assertIn("no answer", watchdog.probe(s.getsockname()[1], timeout=0.2))

if __name__ == "__main__": unittest.main()
