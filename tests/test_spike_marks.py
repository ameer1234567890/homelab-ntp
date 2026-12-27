"""Spikes marked on the rate chart while the spike alert is off: the alert's own rule, applied to the stored counts."""
import os, random, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts, app, served

T = 1_800_000_000
def counts(per_minute, minutes=600):
    """A counter whose minute `ago` minutes before T saw per_minute(ago) requests/s (None: nothing recorded)."""
    s = served.Served(now=lambda: T)
    for ago in range(minutes, 0, -1):
        r = per_minute(ago)
        if r is not None: s.add(ntp=int(r * 60), now=T - ago * 60)
    return s

class Spikes(unittest.TestCase):
    def test_one_burst_is_one_spike_with_a_start_and_an_end(self):
        (start, end, peak, usual), = counts(lambda a: 20 if 100 < a <= 110 else 1).spikes(86400, 3, 5, now=T)
        self.assertEqual((peak, usual), (20, 1)); self.assertTrue(T - 110 * 60 < start <= T - 105 * 60); self.assertTrue(T - 100 * 60 < end <= T - 95 * 60)
    def test_one_still_going_has_no_end(self): self.assertIsNone(counts(lambda a: 20 if a <= 10 else 1).spikes(3600, 3, 5, now=T)[0][1])
    def test_below_the_floor_or_the_factor_is_not_a_spike(self):
        self.assertEqual(counts(lambda a: 4 if a < 50 else 0.5).spikes(86400, 3, 5, now=T), [])
        self.assertEqual(counts(lambda a: 20 if a < 50 else 10).spikes(86400, 3, 5, now=T), [])
    def test_nothing_is_judged_before_an_hour_of_history(self): self.assertEqual(counts(lambda a: 20 if a < 10 else 1, 50).spikes(3600, 3, 5, now=T), [])
    def test_a_spike_that_ended_before_the_range_is_left_out(self): self.assertEqual(counts(lambda a: 20 if 100 < a <= 110 else 1).spikes(3600, 3, 5, now=T), [])
    def test_no_data(self): self.assertEqual(served.Served().spikes(3600, 3, 5, now=T), [])
    def test_it_agrees_with_the_alert_rule_minute_by_minute(self):
        rnd = random.Random(1)
        rates = {a: None if rnd.random() < .05 else (rnd.uniform(10, 40) if (a // 37) % 5 == 0 else rnd.uniform(0, 4)) for a in range(1, 3001)}
        s = counts(rates.get, 3000); found = s.spikes(2000 * 60, 3, 5, now=T); active, want = False, []
        for t in range(T - 3000 * 60, T + 60, 60):
            r = {**s.rate_summary(now=t), "was_active": active}
            conds = alerts.evaluate(dict(rate=r, chrony=dict(tracking={"refid": "GPS"}, sources=[])), {"spike"}, False, limits={"spike_factor": 3, "spike_min_rps": 5})[0]
            now_on = bool(conds.get("spike")) if r["usual"] is not None else active
            if now_on != active: want.append(t); active = now_on
        got = [x for a, b, _, _ in found for x in (a, b) if x is not None]
        self.assertGreater(len(got), 4); self.assertEqual(got, [t for t in want if t >= got[0]])

class Cache(unittest.TestCase):
    def setUp(self): self.s = counts(lambda a: 20 if 100 < a <= 110 else 1)
    def scan(self, now=T, span=86400, factor=3): return self.s.spikes(span, factor, 5, now=now)
    def test_reused_within_the_minute(self):
        first = self.scan(); self.assertIs(self.scan(now=T + 59), first)
        self.s.add(ntp=50, now=T + 30); self.assertIs(self.scan(now=T + 59), first)     # the minute in progress is not judged yet
    def test_redone_for_a_new_minute_or_other_settings(self):
        first = self.scan()
        self.assertIsNot(self.scan(now=T + 60), first); self.assertEqual(self.scan(factor=30), [])
    def test_each_range_has_its_own(self):
        day = self.scan(); self.assertEqual(self.scan(span=3600), []); self.assertIs(self.scan(), day)
    def test_redone_when_an_earlier_minute_changes(self):
        self.assertEqual(len(self.scan()), 1); self.s.add(ntp=60000, now=T - 30 * 60); self.assertEqual(len(self.scan()), 2)

class UsualRateOfZero(unittest.TestCase):
    def judge(self, recent, floor=5, **rate):
        snap = dict(rate=dict(recent=recent, usual=0, **rate), chrony=dict(tracking={"refid": "GPS"}, sources=[]))
        return alerts.evaluate(snap, {"sync", "spike"}, False, limits={"spike_factor": 3, "spike_min_rps": floor})
    def test_traffic_over_the_floor_is_a_spike_and_the_other_rules_are_still_judged(self):
        conds, info, judged = self.judge(10)
        self.assertIn("far above the usual", conds["spike"]); self.assertIn("sync", conds); self.assertIn("spike", judged)
    def test_below_the_floor_is_not(self): self.assertIsNone(self.judge(4)[0]["spike"])
    def test_silence_is_not_even_with_no_floor(self): self.assertIsNone(self.judge(0, floor=0)[0]["spike"])
    def test_the_chart_agrees(self): self.assertEqual(len(counts(lambda a: 20 if a <= 10 else 0).spikes(3600, 3, 5, now=T)), 1)

class Payload(unittest.TestCase):
    def test_found_spikes_are_sent_only_while_the_alert_is_off(self):
        with mock.patch.object(app, "SERVED", counts(lambda a: 20 if a <= 10 else 1)):
            with mock.patch.object(app, "ALERT_ON", {"sync"}): self.assertEqual(len(app.request_rate_payload(3600, now=T)["detected"]["spikes"]), 1)
            with mock.patch.object(app, "ALERT_ON", {"spike"}): self.assertIsNone(app.request_rate_payload(3600, now=T)["detected"])

if __name__ == "__main__": unittest.main()
