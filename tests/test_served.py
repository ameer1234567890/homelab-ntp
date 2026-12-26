"""NTP requests served: counting across chronyd restarts, 1h/24h/7d/30d/Forever windows, persistence (stdlib only)."""
import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app, served
import demodata
from served import Served

T0 = 1_800_000_000 - (1_800_000_000 % 60)      # a whole minute, a fixed "now"
MIN, HOUR, DAY = 60, 3600, 86400


def on_disk(path, **kw):
    """A counter backed by a file, on the tests' clock: close() and any other call without `now` would otherwise use the real one,
    and minutes around T0 would be folded away or not depending on the day the tests are run."""
    return Served(path, now=lambda: T0, **kw)


class Counting(unittest.TestCase):
    def test_first_reading_counts_everything_then_only_differences(self):
        s = Served(None)
        self.assertEqual(s.observe((10, 1, 2), now=T0), [10, 1, 2])
        self.assertEqual(s.observe((15, 1, 2), now=T0 + 2), [5, 0, 0])
        self.assertEqual(s.observe((15, 1, 2), now=T0 + 4), [0, 0, 0])
        self.assertEqual(s.windows(T0 + 5)["forever"], [15, 1, 2])
    def test_a_counter_going_down_means_chronyd_restarted(self):
        s = Served(None); s.observe((1000, 5, 3), now=T0)
        self.assertEqual(s.observe((7, 0, 0), now=T0 + MIN), [7, 0, 0])             # new chronyd: its whole value is new
        self.assertEqual(s.observe((9, 0, 0), now=T0 + 2 * MIN), [2, 0, 0])
        self.assertEqual(s.windows(T0 + 2 * MIN)["forever"], [1009, 5, 3])          # nothing lost, nothing counted twice
    def test_each_counter_resets_independently(self):
        s = Served(None); s.observe((100, 10, 5), now=T0)
        self.assertEqual(s.observe((110, 2, 5), now=T0 + 10), [10, 2, 0])
    def test_garbage_is_clamped(self): self.assertEqual(Served(None).observe((-5, 0, 0), now=T0), [0, 0, 0])


class Windows(unittest.TestCase):
    def test_each_interval_covers_exactly_its_span(self):
        s = Served(None)
        for age_min, n in [(0, 1), (59, 10), (60, 100), (1439, 1000), (1440, 10000), (7 * 1440 - 1, 100000), (7 * 1440, 1000000), (30 * 1440 - 1, 10000000), (30 * 1440, 100000000)]:
            s.add(ntp=n, now=T0 - age_min * MIN)
        w = s.windows(T0 + 30)                                                       # 30 s into the current minute
        self.assertEqual(w["1h"][0], 11); self.assertEqual(w["24h"][0], 1111); self.assertEqual(w["7d"][0], 111111)
        self.assertEqual(w["30d"][0], 11111111); self.assertEqual(w["forever"][0], 111111111)
    def test_drops_and_nke_follow_the_same_windows(self):
        s = Served(None); s.add(ntp=5, drops=2, nke=1, now=T0 - 2 * HOUR); s.add(ntp=3, drops=1, nke=4, now=T0)
        w = s.windows(T0); self.assertEqual(w["1h"], [3, 1, 4]); self.assertEqual(w["24h"], [8, 3, 5])
    def test_empty(self):
        w = Served(None).windows(T0); self.assertEqual((w["1h"], w["forever"], w["since"]), ([0, 0, 0], [0, 0, 0], None))
    def test_since_is_when_counting_began(self):
        s = Served(None); s.add(ntp=1, now=T0 - 3 * DAY); s.add(ntp=1, now=T0); self.assertEqual(s.windows(T0)["since"], T0 - 3 * DAY)
    def test_results_update_when_something_is_added_within_the_same_minute(self):
        s = Served(None); self.assertEqual(s.windows(T0)["1h"][0], 0); s.add(ntp=4, now=T0 + 1); self.assertEqual(s.windows(T0 + 2)["1h"][0], 4)
    def test_clock_going_backwards_does_not_break_anything(self):
        s = Served(None); s.add(ntp=1, now=T0 + 5 * MIN); self.assertEqual(s.windows(T0)["1h"][0], 1)


class Persistence(unittest.TestCase):
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "served.jsonl")
    def lines(self):
        with open(self.path) as fh: return [json.loads(x) for x in fh]
    def test_survives_a_restart_and_does_not_double_count_when_only_the_app_restarted(self):
        a = on_disk(self.path); a.observe((100, 4, 1), now=T0); a.observe((130, 4, 1), now=T0 + 10); a.close()
        b = on_disk(self.path); self.assertEqual(b.load(now=T0 + 60), 1)
        self.assertEqual(b.windows(T0 + 60)["forever"], [130, 4, 1])
        self.assertEqual(b.observe((140, 4, 1), now=T0 + 70), [10, 0, 0])                # chronyd kept running: only the new 10
    def test_container_recreated_chronyd_starts_from_zero(self):
        a = on_disk(self.path); a.observe((500, 7, 2), now=T0); a.close()
        b = on_disk(self.path); b.load(now=T0 + HOUR)                                      # the new container reads the same volume
        self.assertEqual(b.observe((3, 0, 0), now=T0 + HOUR + 5), [3, 0, 0]); b.close()
        c = on_disk(self.path); c.load(now=T0 + 2 * HOUR); w = c.windows(T0 + 2 * HOUR)
        self.assertEqual((w["forever"], w["24h"], w["1h"]), ([503, 7, 2], [503, 7, 2], [0, 0, 0]))
    def test_repeated_restarts_keep_the_totals(self):
        t, raw = T0, 0
        for i in range(5):
            s = on_disk(self.path); s.load(now=t)
            raw = 0 if i % 2 else raw                                                     # every other restart also restarts chronyd
            for _ in range(3): raw += 10; s.observe((raw, 0, 0), now=t); t += 10
            s.close(); t += 120
        s = on_disk(self.path); s.load(now=t); self.assertEqual(s.windows(t)["forever"][0], 150)
    def test_a_zero_first_reading_is_remembered(self):
        a = on_disk(self.path); a.observe((0, 0, 0), now=T0); a.close()
        b = on_disk(self.path); b.load(now=T0 + 10); self.assertEqual(b.last_raw, [0, 0, 0]); self.assertEqual(b.observe((4, 0, 0), now=T0 + 20), [4, 0, 0])
    def test_nothing_written_until_flush_and_idle_polls_write_nothing(self):
        s = on_disk(self.path); s.observe((5, 0, 0), now=T0); self.assertFalse(os.path.exists(self.path)); s.flush(T0); n = len(self.lines())
        s.observe((5, 0, 0), now=T0 + 2); s.flush(T0 + 4); self.assertEqual(len(self.lines()), n)
    def test_old_minutes_are_folded_into_forever_and_removed_from_the_file(self):
        a = on_disk(self.path); a.add(ntp=1000, now=T0 - 45 * DAY); a.flush(T0 - 45 * DAY); a.add(ntp=7, now=T0 - 2 * DAY); a.observe((50, 0, 0), now=T0); a.close()
        b = on_disk(self.path); kept = b.load(now=T0 + 60)
        w = b.windows(T0 + 60); self.assertEqual(w["30d"][0], 57); self.assertEqual(w["forever"][0], 1057); self.assertEqual(kept, 2)
        rows = self.lines(); self.assertEqual(rows[0]["base"], [1000, 0, 0]); self.assertTrue(all(isinstance(r, list) and r[0] >= (T0 - 31 * DAY) // 60 for r in rows[1:]))
        c = on_disk(self.path); c.load(now=T0 + 120); self.assertEqual(c.windows(T0 + 120)["forever"][0], 1057)        # and it stays that way
    def test_since_survives_folding(self):
        a = on_disk(self.path); a.add(ntp=1, now=T0 - 60 * DAY); a.add(ntp=1, now=T0); a.flush(T0 - 59 * DAY)   # written while the old minute is still inside retention
        b = on_disk(self.path); b.load(now=T0 + 1); self.assertEqual(b.windows(T0 + 1)["since"], T0 - 60 * DAY)
    def test_duplicate_minutes_are_merged_at_startup(self):
        a = on_disk(self.path); a.load(now=T0)
        for i in range(5): a.observe((10 * (i + 1), 0, 0), now=T0 + i * 5); a.flush(T0 + i * 5)                         # one minute, five appended lines
        self.assertGreaterEqual(len(self.lines()), 5)
        b = on_disk(self.path); b.load(now=T0 + 60); self.assertLessEqual(len(self.lines()), 2)               # base line + the one merged minute
        self.assertEqual(b.windows(T0 + 60)["forever"][0], 50)
    def test_corrupt_lines_are_skipped_and_cleaned(self):
        with open(self.path, "w") as f:
            f.write("junk\n" + json.dumps([T0 // 60, 5, 1, 0, 5, 1, 0]) + "\n" + '[1,2]\n[-1,2,3,4]\n[true,1,1,1]\n{"base":"x"}\n')
        s = on_disk(self.path, log=lambda *a: None); self.assertEqual(s.load(now=T0 + 10), 1)
        self.assertEqual(s.windows(T0 + 10)["forever"], [5, 1, 0]); self.assertEqual(len(self.lines()), 2)
    def test_file_is_compacted_while_running(self):
        s = on_disk(self.path); s.load(now=T0); t = T0
        for i in range(8 * 60):                                                       # 8 hours, a reading every minute, flushed every 30 s
            s.observe((i + 1, 0, 0), now=t); s.flush(t); s.flush(t + 30); t += MIN
        self.assertLessEqual(len(self.lines()), len(s.buckets) + 1 + served.COMPACT_EVERY // MIN * 2 + 2)
        b = on_disk(self.path); b.load(now=t); self.assertEqual(b.windows(t)["forever"][0], 8 * 60)
    def test_no_tmp_file_left_behind(self):
        s = on_disk(self.path); s.add(ntp=1, now=T0 - 45 * DAY); s.add(ntp=1, now=T0); s.flush(T0); s.load(now=T0); s._rewrite(T0); self.assertFalse(os.path.exists(self.path + ".tmp"))
    def test_unwritable_path_and_no_path_never_raise(self):
        s = Served("/nonexistent-dir/x/s.jsonl", log=lambda *a: None); s.observe((5, 0, 0), now=T0); s.flush(T0); self.assertEqual(s.windows(T0)["forever"][0], 5)
        t = Served(None); t.observe((5, 0, 0), now=T0); t.flush(T0); t.close(); self.assertEqual(t.load(), 0)
    def test_missing_file_is_fine(self): self.assertEqual(on_disk(self.path).load(now=T0), 0)


class Wiring(unittest.TestCase):
    def setUp(self):
        self.sv = Served(None); mock.patch.object(app, "SERVED", self.sv).start(); mock.patch.object(app, "log").start()
        mock.patch.object(app, "CHRONYC_MISSING", False).start(); mock.patch.object(app.HISTORY, "add").start(); mock.patch.object(app, "gps_snapshot", return_value={}).start()
        self.old = dict(app.state)
    def tearDown(self): mock.patch.stopall(); app.state.clear(); app.state.update(self.old)
    def chrony(self, hits, drops=0, nke=0):
        return dict(tracking=dict(refid="GPS", offset=0.0, freq_ppm=0.0), sources=[], server=dict(ntp_hits=hits, ntp_drops=drops, nke_hits=nke))
    def test_poll_counts_the_difference_between_polls(self):
        for h in (10, 25, 25, 40):
            with mock.patch.object(app, "read_chrony", return_value=self.chrony(h)): app.poll_once()
        self.assertEqual(self.sv.total, [40, 0, 0])
    def test_a_chrony_restart_between_polls_is_handled(self):
        for h in (100, 130, 4, 9):
            with mock.patch.object(app, "read_chrony", return_value=self.chrony(h)): app.poll_once()
        self.assertEqual(self.sv.total, [130 + 4 + 5, 0, 0])
    def test_missing_or_odd_server_stats_do_not_break_polling(self):
        for srv in (None, {}, dict(ntp_hits="x", ntp_drops=0, nke_hits=0)):
            ch = self.chrony(1); ch["server"] = srv
            with mock.patch.object(app, "read_chrony", return_value=ch): app.poll_once()
        self.assertEqual(self.sv.total, [0, 0, 0])


class Endpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def test_status_carries_all_intervals(self):
        sv = Served(None); sv.add(ntp=12, drops=1, nke=2)
        with mock.patch.object(app, "SERVED", sv):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", "/api/status"); d = json.loads(c.getresponse().read()); c.close()
        w = d["served"]; self.assertEqual([w[k] for k in ("1h", "24h", "7d", "30d", "forever")], [[12, 1, 2]] * 5); self.assertIsNotNone(w["since"])


class Demo(unittest.TestCase):
    def test_seed_gives_sensible_nested_intervals_and_more_than_30_days(self):
        sv = Served(None); demodata.seed_demo_served(sv, now=T0); w = sv.windows(T0)
        self.assertTrue(0 < w["1h"][0] < w["24h"][0] < w["7d"][0] < w["30d"][0] < w["forever"][0]); self.assertGreater(sv.base[0], 0)


def brute(s, now):
    """The definition, computed the slow way: every bucket, every window."""
    nm = int(now // 60); out = {k: [0, 0, 0] for k in served.WINDOWS}
    for m, v in s.buckets.items():
        age = max(0, nm - m)
        for k, span in served.WINDOWS.items():
            if age < span:
                for i in range(3): out[k][i] += v[i]
    return out


class IncrementalWindows(unittest.TestCase):
    """windows() keeps running sums instead of scanning ~43,000 minutes on every poll; it must still agree with the definition."""
    def check(self, s, now, msg=""):
        got = s.windows(now); want = brute(s, now)
        for k in served.WINDOWS: self.assertEqual(got[k], want[k], f"{k} at {now} {msg}")
        tot = [s.base[i] + sum(v[i] for v in s.buckets.values()) for i in range(3)]; self.assertEqual(got["forever"], tot)

    def test_random_workload_agrees_with_the_definition(self):
        import random
        for seed in range(8):
            rnd = random.Random(seed); s = Served(None); cur, raw = T0, [0, 0, 0]
            for step in range(500):
                op = rnd.random()
                if op < 0.30: s.add(ntp=rnd.randint(0, 9), drops=rnd.randint(0, 2), nke=rnd.randint(0, 1), now=cur + rnd.randint(-40 * DAY, 2 * HOUR))
                elif op < 0.55:
                    raw = [0, 0, 0] if rnd.random() < 0.05 else [raw[0] + rnd.randint(0, 20), raw[1] + rnd.randint(0, 2), raw[2] + rnd.randint(0, 1)]
                    s.observe(raw, now=cur)
                elif op < 0.62: s.flush(cur + rnd.choice([0, 5 * MIN, 3 * HOUR, 31 * DAY]))                         # folds old minutes into the base total
                r = rnd.random()
                cur += rnd.randint(0, 3 * MIN) if r < 0.80 else rnd.randint(0, 3 * DAY) if r < 0.93 else -rnd.randint(0, 2 * DAY)   # mostly forward, sometimes a jump, sometimes back
                self.check(s, cur, f"seed {seed} step {step}")

    def test_steady_state_reads_do_not_scan_the_buckets(self):
        class Counting(dict):
            scans = 0
            def items(self): Counting.scans += 1; return super().items()
            def values(self): Counting.scans += 1; return super().values()
            def __iter__(self): Counting.scans += 1; return super().__iter__()
        s = Served(None)
        for m in range(43200): s.add(ntp=2, now=T0 - m * MIN)
        s.windows(T0); s.buckets = Counting(s.buckets); Counting.scans = 0                                           # warm: the first read builds the sums
        t = T0
        for i in range(300):                                                                                         # every poll adds requests and time moves on, crossing many minute boundaries
            t += 10; s.observe((i * 3, 0, 0), now=t); s.windows(t)
        self.assertEqual(Counting.scans, 0, "windows() must not pass over all buckets once the sums exist")
        s.buckets = dict(s.buckets); self.check(s, t)                                                                # ...and the cheap answer is still the right one

    def test_going_back_in_time_or_a_long_gap_just_recounts(self):
        s = Served(None)
        for m in range(0, 5 * DAY // MIN): s.add(ntp=1, now=T0 - m * MIN)
        for t in (T0, T0 - 3 * HOUR, T0 + 10 * DAY, T0 + 10 * DAY + 5 * MIN, T0 - 6 * DAY, T0): self.check(s, t, f"t={t - T0}")
    def test_folding_with_a_clock_ahead_of_the_last_read_keeps_the_sums_right(self):
        s = Served(None); s.add(ntp=7, now=T0); s.windows(T0)                                                        # sums exist for "now = T0"
        old = T0 - (served.WINDOWS["30d"] - 10) * MIN                                                                # still inside the 30-day window as seen from T0...
        s.add(ntp=100, now=old); self.assertEqual(s.windows(T0)["30d"][0], 107)
        s.flush(T0 + 3 * HOUR)                                                                                       # ...but the flush clock is later: that minute is now past retention and folded away
        self.assertNotIn(int(old // 60), s.buckets); self.check(s, T0); self.check(s, T0 + 3 * HOUR)
        self.assertEqual(s.windows(T0)["forever"][0], 107)                                                           # nothing is lost from Forever
    def test_the_caller_cannot_corrupt_the_sums_through_the_returned_value(self):
        s = Served(None); s.add(ntp=5, now=T0); w = s.windows(T0); w["1h"][0] = 999; w["forever"][0] = 999
        self.assertEqual(s.windows(T0)["1h"][0], 5); self.assertEqual(s.windows(T0)["forever"][0], 5)
    def test_load_rebuilds_the_sums(self):
        path = os.path.join(tempfile.mkdtemp(), "s.jsonl"); a = on_disk(path); a.observe((10, 0, 0), now=T0); a.windows(T0); a.close()
        b = on_disk(path); b.windows(T0); b.load(now=T0 + 5)                                                          # windows() before load(): the sums must not go stale
        self.assertEqual(b.windows(T0 + 5)["1h"][0], 10); self.check(b, T0 + 5)
