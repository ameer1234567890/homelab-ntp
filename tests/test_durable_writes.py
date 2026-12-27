"""A file that replaces another is on disk first, so a power cut cannot leave it empty."""
import os, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts, app, events

class SyncedBeforeReplace(unittest.TestCase):
    def check(self, write, path):
        """Run write(); at the moment of the fsync the new file must already be complete and not yet renamed."""
        seen, real_replace = [], os.replace
        def fsync(fd): seen.append(("fsync", os.fstat(fd).st_size))
        def replace(a, b): seen.append(("replace", os.path.getsize(a))); real_replace(a, b)
        with mock.patch.object(os, "fsync", fsync), mock.patch.object(os, "replace", replace): write()
        size = os.path.getsize(path)
        self.assertGreater(size, 0); self.assertEqual(seen, [("fsync", size), ("replace", size)])
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "f")
    def test_source_names(self): self.check(lambda: app._atomic_write(self.path, {"a": "b"}), self.path)
    def test_alert_state(self):
        a = alerts.Alerts(None, "test", store=self.path, log=lambda m: None)
        a.keys = {"sync": dict(active=True, began=1.0, text="lost")}
        self.check(a._save, self.path)
    def test_event_log_compaction(self):
        log = events.EventLog(None); log.path = self.path
        log.items = [dict(id=1, t=1.0, level="ok", kind="x")]
        self.check(log._rewrite, self.path)

if __name__ == "__main__": unittest.main()
