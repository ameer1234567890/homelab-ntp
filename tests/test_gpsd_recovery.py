"""gpsd counts as recovered when receiver data arrives, not when a connection opens."""
import json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import gpsd

class Stop(BaseException): pass     # ends the reader's endless loop; not an Exception, so it is not caught there

class Conn:
    """One connection: gives each of the messages, then times out."""
    def __init__(self, messages): self.chunks = [(json.dumps(m) + "\n").encode() for m in messages]
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def sendall(self, b): pass
    def settimeout(self, t): pass
    def recv(self, n):
        if self.chunks: return self.chunks.pop(0)
        raise TimeoutError("timed out")

GREETING = [{"class": "VERSION", "release": "3.25"}, {"class": "DEVICES", "devices": []}, {"class": "WATCH"}]

class Recovery(unittest.TestCase):
    def read(self, *connections):
        events = []
        g = gpsd.Gpsd(("127.0.0.1", 2947), "/dev/x", log=lambda m: None, record=lambda level, *a: events.append(level))
        with mock.patch.object(gpsd.socket, "create_connection", side_effect=[Conn(c) for c in connections] + [Stop]), \
                mock.patch.object(gpsd.time, "sleep"), self.assertRaises(Stop): g.run()
        return events, g.data.get("error")
    def test_a_silent_gpsd_is_reported_once_and_stays_a_problem(self):
        events, error = self.read([], [], [])
        self.assertEqual(events, ["warn"]); self.assertIn("timed out", error)
    def test_a_greeting_without_receiver_data_is_not_recovery(self): self.assertEqual(self.read(GREETING, GREETING, GREETING)[0], ["warn"])
    def test_position_or_satellite_data_is(self):
        for kind in ("TPV", "SKY"):
            with self.subTest(kind):
                events, _ = self.read([], GREETING + [{"class": kind}])
                self.assertEqual(events, ["warn", "ok", "warn"])     # down, back, down again when it falls silent

if __name__ == "__main__": unittest.main()
