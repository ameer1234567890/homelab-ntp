"""The poll loop outlives unexpected errors: nothing restarts its thread."""
import os, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app

class Stop(BaseException): pass     # ends the endless loop; not an Exception, so the guard lets it through

class Poller(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]; self.rounds = 0; self.limit = 3
        def sleep(_):
            self.rounds += 1; self.clock[0] += 31      # every round is due for a flush
            if self.rounds >= self.limit: raise Stop
        mock.patch.object(app.time, "sleep", sleep).start(); mock.patch.object(app.time, "time", lambda: self.clock[0]).start()
        self.log = mock.patch.object(app, "log").start(); mock.patch.dict(app._poll_errors, clear=True).start()
        self.steps = {n: mock.patch.object(o, a).start() for n, o, a in (("poll", app, "poll_once"), ("alerts", app, "alert_tick"),
                      ("history", app.HISTORY, "flush"), ("sources", app.SRCHIST, "flush"), ("served", app.SERVED, "flush"))}
    def tearDown(self): mock.patch.stopall()
    def run_loop(self):
        with self.assertRaises(Stop): app.poller()
    def logged(self): return [c.args[0] for c in self.log.call_args_list]

    def test_a_failure_in_any_step_stops_neither_the_loop_nor_the_other_steps(self):
        for broken in self.steps:
            with self.subTest(step=broken):
                for m in self.steps.values(): m.reset_mock(side_effect=True)
                self.rounds = 0; self.steps[broken].side_effect = RuntimeError("boom"); self.run_loop()
                self.assertEqual({n: m.call_count for n, m in self.steps.items()}, {"poll": 3, "alerts": 3, "history": 2, "sources": 2, "served": 2})   # no save is due on the first round
    def test_a_repeating_failure_is_logged_once_with_its_traceback(self):
        self.steps["poll"].side_effect = RuntimeError("boom"); self.run_loop()
        self.assertEqual(len(self.logged()), 1); self.assertIn("Traceback", self.logged()[0]); self.assertIn("boom", self.logged()[0])
    def test_recovery_is_logged(self):
        self.steps["poll"].side_effect = [RuntimeError("boom"), None, None]; self.run_loop()
        self.assertEqual(self.logged()[1:], ["poller: poll works again"])

if __name__ == "__main__": unittest.main()
