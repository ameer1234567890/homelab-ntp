"""History tests (stdlib only): python3 -m unittest discover -s tests -v"""
import json, os, sys, tempfile, unittest
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app
import demodata
from app import History

T0 = 1_800_000_000.0   # fixed "now" so tests are deterministic

def fill(h, start, count, step=10, f=lambda i: float(i)):
    for i in range(count):
        h.add(start + i * step, f(i), -4.0)   # one poll per sample interval
    h.add(start + count * step, 0.0, -4.0)     # a later poll closes the last accumulator

class Aggregation(unittest.TestCase):
    def test_polls_within_an_interval_are_averaged_with_min_max(self):
        h = History(None, 10)
        for dt, off in ((0, 1.0), (2, 5.0), (4, 3.0)): h.add(T0 + dt, off, -4.0)
        h.add(T0 + 10, 0.0, -4.0)                             # starts the next interval, finishing the first
        t, mean, lo, hi, ppm = h.samples[0]
        self.assertEqual((mean, lo, hi, ppm), (3.0, 1.0, 5.0, -4.0)); self.assertAlmostEqual(t, T0 + 2, places=1)
    def test_a_gap_produces_no_samples(self):
        h = History(None, 10); fill(h, T0, 3); fill(h, T0 + 1000, 3)
        ts = [s[0] for s in h.samples]; self.assertTrue(any(b - a > 900 for a, b in zip(ts, ts[1:])))
    def test_retention_prunes_old_samples(self):
        h = History(None, 10, retention=100); fill(h, T0, 40)
        self.assertLessEqual(h.samples[-1][0] - h.samples[0][0], 100)

class Persistence(unittest.TestCase):
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "history.jsonl")
    def test_roundtrip_across_restart(self):
        h = History(self.path, 10); fill(h, T0, 20); h.close()
        h2 = History(self.path, 10); n = h2.load(now=T0 + 300)
        self.assertEqual(n, len(h.samples)); self.assertEqual(list(h2.samples), list(h.samples))
    def test_nothing_written_until_flush(self):
        h = History(self.path, 10); fill(h, T0, 5)
        self.assertFalse(os.path.exists(self.path)); h.flush(); self.assertTrue(os.path.exists(self.path))
    def test_old_samples_dropped_on_load(self):
        h = History(self.path, 10); fill(h, T0, 20); h.close()
        self.assertEqual(History(self.path, 10).load(now=T0 + 10 * 86400), 0)
    def test_corrupt_lines_are_skipped_not_fatal(self):
        good = json.dumps([T0, 1.0, 0.5, 1.5, -4.0])
        with open(self.path, "w") as fh:
            fh.write("\n".join([good, "not json", "[1,2,3]", '[1,2,3,4,"x"]', "[NaN,1,2,3,4]", '[true,1,2,3,4]', "", good.replace(str(T0), str(T0 + 10))]) + "\n")
        h = History(self.path, 10); self.assertEqual(h.load(now=T0 + 20), 2)
    def test_missing_file_is_fine(self): self.assertEqual(History(self.path, 10).load(), 0)
    def test_unwritable_path_does_not_raise_or_grow_forever(self):
        h = History("/nonexistent-dir/x/history.jsonl", 10); fill(h, T0, 50); h.flush()
        self.assertLessEqual(len(h.pending), 5000)
    def test_file_is_compacted_when_it_grows_past_twice_retention(self):
        h = History(self.path, 10, retention=100)      # cap = 10 samples -> compact above 20 lines
        for burst in range(6): fill(h, T0 + burst * 1000, 8); h.flush()
        with open(self.path) as fh: lines = fh.readlines()
        self.assertLessEqual(len(lines), 2 * 10 + 8); self.assertEqual(h.file_lines, len(lines))
        self.assertEqual(History(self.path, 10, retention=100).load(now=h.samples[-1][0]), len(h.samples))

class Query(unittest.TestCase):
    def full_day(self):
        h = History(None, 10); fill(h, T0 - 86400, 8640); return h
    def test_ranges_return_a_bounded_number_of_points(self):
        h = self.full_day()
        for name, span in app.HIST_RANGES.items():
            q = h.query(span, now=T0); self.assertLessEqual(len(q["points"]), 520, name); self.assertGreater(len(q["points"]), 300, name)
            self.assertGreaterEqual(q["bucket"], 10); self.assertEqual(q["span"], span)
    def test_1h_is_not_aggregated_24h_is(self):
        h = self.full_day()
        self.assertEqual(h.query(3600, now=T0)["bucket"], 10); self.assertGreater(h.query(86400, now=T0)["bucket"], 100)
    def test_a_short_spike_survives_aggregation_in_max(self):
        h = History(None, 10); fill(h, T0 - 86400, 8640, f=lambda i: 1000.0 if i == 4000 else 1.0)
        self.assertEqual(max(p[3] for p in h.query(86400, now=T0)["points"]), 1000.0)
    def test_only_requested_window_returned(self):
        h = self.full_day(); q = h.query(3600, now=T0)
        self.assertTrue(all(p[0] >= T0 - 3600 for p in q["points"]))
    def test_empty_history(self): self.assertEqual(History(None, 10).query(3600, now=T0)["points"], [])
    def test_points_are_time_ordered_with_min_le_mean_le_max(self):
        h = self.full_day(); pts = h.query(21600, now=T0)["points"]
        self.assertEqual([p[0] for p in pts], sorted(p[0] for p in pts)); self.assertTrue(all(p[2] <= p[1] <= p[3] for p in pts))

class Demo(unittest.TestCase):
    def test_seed_fills_24h(self):
        h = History(None, 10); demodata.seed_demo_history(h, now=T0)
        self.assertEqual(len(h.samples), 8640); self.assertGreater(len(h.query(86400, now=T0)["points"]), 300)

if __name__ == "__main__": unittest.main()


class Retention24h(unittest.TestCase):
    """History is kept for 24 h, older data is cleared from memory AND from disk, and a restart/recreation loses nothing else."""
    DAY = 24 * 3600
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "history.jsonl")
    def lines(self):
        with open(self.path) as fh: return [json.loads(x) for x in fh]
    def test_retention_is_24_hours(self): self.assertEqual(app.RETENTION, self.DAY)
    def test_data_older_than_24h_is_not_loaded_and_is_removed_from_the_file_at_startup(self):
        old, new = T0, T0 + 2 * self.DAY                                    # a file written before the container was down for 2 days
        with open(self.path, "w") as fh:
            for i in range(5): fh.write(json.dumps([old + i * 10, 1.0, 0.5, 1.5, -4.0]) + "\n")
            for i in range(3): fh.write(json.dumps([new + i * 10, 1.0, 0.5, 1.5, -4.0]) + "\n")
        h = History(self.path, 10, retention=self.DAY); n = h.load(now=new + 100)
        self.assertEqual(n, 3); self.assertEqual([r[0] for r in self.lines()], [new, new + 10, new + 20]); self.assertEqual(h.file_lines, 3)
    def test_startup_also_cleans_unreadable_lines(self):
        with open(self.path, "w") as fh: fh.write("junk\n" + json.dumps([T0, 1.0, 0.5, 1.5, -4.0]) + "\n")
        History(self.path, 10).load(now=T0 + 10); self.assertEqual(len(self.lines()), 1)
    def test_expired_samples_leave_the_file_within_the_compaction_interval_while_running(self):
        h = History(self.path, 10, retention=self.DAY); h.load(now=T0)
        fill(h, T0, 20); h.flush()                                                                       # a burst at T0
        t = T0 + self.DAY + 60                                                                           # a day later it has expired
        fill(h, t, 5); h.flush()                                                                         # too soon after the last compaction? it was at T0, so no
        self.assertTrue(all(r[0] >= t - self.DAY for r in self.lines()), "expired lines must not stay in the file")
        self.assertEqual(len(self.lines()), len(h.samples))
    def test_file_never_holds_much_more_than_24h(self):
        h = History(self.path, 10, retention=3600); h.load(now=T0); t = T0
        for _ in range(8 * 120):                                                                         # 8 hours of continuous polling, flushed every 30 s
            for _ in range(3): h.add(t, 1.0, -4.0); t += 10
            h.flush(t)
        self.assertLessEqual(t - self.lines()[0][0], 3600 + History.COMPACT_EVERY + 60)                  # on disk: retention + one compaction interval at most
        self.assertLessEqual(len(self.lines()), len(h.samples) + History.COMPACT_EVERY // 10 + 6)
    def test_expiry_happens_even_if_no_new_samples_arrive(self):          # chrony down for a day: the poller still calls flush(now)
        h = History(self.path, 10, retention=self.DAY); h.load(now=T0); fill(h, T0, 20); h.flush()
        self.assertEqual(len(h.samples), 20)
        h.flush(T0 + 3 * self.DAY); self.assertEqual(len(h.samples), 0); self.assertEqual(len(self.lines()), 0)
    def test_survives_restart_and_recreation_with_the_same_volume(self):
        h = History(self.path, 10, retention=self.DAY); h.load(now=T0); fill(h, T0, 50); h.close(); want = list(h.samples)   # container stopped (SIGTERM -> close)
        for _ in range(3):                                                                               # restarted / recreated three times
            h = History(self.path, 10, retention=self.DAY); n = h.load(now=T0 + 600); self.assertEqual(n, len(want)); h.close()
        h = History(self.path, 10, retention=self.DAY); h.load(now=T0 + 600); self.assertEqual(list(h.samples), want)
    def test_pending_samples_survive_a_crash_after_a_flush(self):
        h = History(self.path, 10); fill(h, T0, 10); h.flush(); fill(h, T0 + 200, 5)                      # killed here: the last 5 were never flushed
        self.assertEqual(History(self.path, 10).load(now=T0 + 300), 10)        # only what was flushed
    def test_rewrite_is_atomic_no_tmp_left_behind(self):
        h = History(self.path, 10, retention=100)
        for burst in range(6): fill(h, T0 + burst * 1000, 8); h.flush()
        self.assertFalse(os.path.exists(self.path + ".tmp"))


class Storage(unittest.TestCase):
    MI = ("22 1 0:21 / / rw - overlay overlay rw\n"
          "30 22 8:1 /home/me/chrony-state /var/lib/chrony rw - ext4 /dev/sda1 rw\n"
          "31 22 8:1 /x /data/with\\040space rw - ext4 /dev/sda1 rw\n")
    def mi(self): 
        p = os.path.join(tempfile.mkdtemp(), "mountinfo")
        with open(p, "w") as f: f.write(self.MI)
        return p
    def test_mounted_volume_is_durable(self):
        st = app.storage_status("/var/lib/chrony", True, in_container=True, mountinfo=self.mi())
        self.assertEqual((st["persist"], st["durable"]), (True, True))
    def test_unmounted_dir_inside_the_container_is_not_durable(self):
        self.assertIs(app.storage_status("/app/data", True, in_container=True, mountinfo=self.mi())["durable"], False)
    def test_subdirectory_of_a_volume_is_durable_and_escaped_mount_points_work(self):
        self.assertIs(app.storage_status("/var/lib/chrony/sub", True, in_container=True, mountinfo=self.mi())["durable"], True)
        self.assertEqual(app._mount_point("/data/with space/x", self.mi()), "/data/with space")
    def test_unknown_outside_a_container_or_without_mountinfo(self):
        self.assertIsNone(app.storage_status("/x", True, in_container=False)["durable"])
        self.assertIsNone(app.storage_status("/x", True, in_container=True, mountinfo="/nonexistent")["durable"])
    def test_not_persisting(self):
        st = app.storage_status("/var/lib/chrony", False, in_container=True, mountinfo=self.mi()); self.assertEqual((st["persist"], st["durable"]), (False, None))
