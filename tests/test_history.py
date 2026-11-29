"""History tests (stdlib only): python3 -m unittest discover -s tests -v"""
import json, os, sys, tempfile, unittest
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app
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
        h = History(None, 10); app.seed_demo_history(h, now=T0)
        self.assertEqual(len(h.samples), 8640); self.assertGreater(len(h.query(86400, now=T0)["points"]), 300)

if __name__ == "__main__": unittest.main()
