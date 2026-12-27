"""Restarts by the supervisor reach the event log, and Telegram if asked to."""
import os, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app, events, notices

class Notices(unittest.TestCase):
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "n")
    def test_taken_once_in_order(self):
        notices.post(self.path, "gpsd", "a"); notices.post(self.path, "chronyd", "b")
        self.assertEqual(notices.take(self.path), [("gpsd", "a"), ("chronyd", "b")]); self.assertEqual(notices.take(self.path), [])
    def test_a_damaged_line_is_skipped(self):
        with open(self.path, "w") as fh: fh.write("{not json\n[1]\n")
        notices.post(self.path, "gpsd", "a"); self.assertEqual(notices.take(self.path), [("gpsd", "a")])
    def test_posting_never_raises(self):
        with mock.patch("builtins.print"): notices.post(os.path.join(self.path, "no", "such"), "gpsd", "a")

class Reports(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "n"); self.t = [5.0]; self.sent = []
        for target, name, value in ((app, "RESTART_NOTICES", self.path), (app, "EVENTS", events.EventLog(None)), (app, "ALERT_ON", {"restart"}),
                                    (app.ALERTS, "send", self.sent.append), (app.time, "monotonic", lambda: self.t[0])):
            mock.patch.object(target, name, value).start()
        mock.patch.dict(app._restart_told, clear=True).start(); self.addCleanup(mock.patch.stopall)
    def restart(self, service="gpsd"):
        notices.post(self.path, service, "It exited with code 1."); app.report_restarts()
    def rows(self): return app.EVENTS.items
    def test_it_is_logged_and_sent(self):
        self.restart(); self.assertEqual((self.rows()[0]["kind"], self.rows()[0]["title"]), ("restart", "gpsd restarted"))
        self.assertIn("gpsd restarted", self.sent[0]); self.assertIn("code 1", self.sent[0])
    def test_a_crash_loop_is_one_row_and_one_message_an_hour(self):
        for _ in range(3): self.restart()
        self.assertEqual((len(self.rows()), self.rows()[0]["count"], len(self.sent)), (1, 3, 1))
        self.restart("chronyd"); self.assertEqual(len(self.sent), 2)
        self.t[0] += 3600; self.restart(); self.assertEqual(len(self.sent), 3)
    def test_no_message_unless_asked_for(self):
        with mock.patch.object(app, "ALERT_ON", {"sync"}): self.restart()
        self.assertEqual((len(self.rows()), self.sent), (1, []))

if __name__ == "__main__": unittest.main()
