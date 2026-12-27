"""A file that replaces another is on disk first, so a power cut cannot leave it empty."""
import os, stat, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts, app, durable, events, served, sourcehistory

class SyncedBeforeReplace(unittest.TestCase):
    def check(self, write, path):
        """Run write(); at the moment of the fsync the new file must already be complete and not yet renamed."""
        seen, real_replace = [], os.replace
        def fsync(fd):
            st = os.fstat(fd); seen.append(("folder",) if stat.S_ISDIR(st.st_mode) else ("fsync", st.st_size))
        def replace(a, b): seen.append(("replace", os.path.getsize(a))); real_replace(a, b)
        with mock.patch.object(os, "fsync", fsync), mock.patch.object(os, "replace", replace): write()
        size = os.path.getsize(path)
        self.assertGreater(size, 0); self.assertEqual(seen, [("fsync", size), ("replace", size), ("folder",)])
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

    def test_source_history_compaction(self):
        h = sourcehistory.SourceHistory(self.path); h.series = {"a": [(1.0, 2.0)]}
        self.check(h._rewrite, self.path)
    def test_request_counts_compaction(self):
        s = served.Served(self.path, now=lambda: 1000.0); s.add(ntp=1)
        self.check(lambda: s._rewrite(1000.0), self.path)

class Appends(unittest.TestCase):
    def test_each_new_event_is_synced_and_the_folder_once_when_the_file_is_new(self):
        path, seen = os.path.join(tempfile.mkdtemp(), "e"), []
        with mock.patch.object(os, "fsync", lambda fd: seen.append("folder" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")):
            log = events.EventLog(path); log.add("ok", "a", "one"); log.add("ok", "b", "two")
        self.assertEqual(seen, ["file", "folder", "file"])
    def test_a_filesystem_that_cannot_sync_folders_is_not_an_error(self):
        with mock.patch.object(os, "fsync", side_effect=OSError("unsupported")): durable.sync_folder("/tmp/x")

if __name__ == "__main__": unittest.main()
