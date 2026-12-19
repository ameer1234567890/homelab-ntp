"""Alert rules 'offset' (clock further than X ms from true time) and 'sats' (too few satellites used), and how they are configured."""
import os, subprocess, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alerts, app

SRC = lambda **k: {**dict(mode="^", state="*", name="1.2.3.4", display="time.example", ip="1.2.3.4", stratum=2, poll=6, reach="377", lastrx=12, offset=0.0002), **k}
TRK = lambda **k: {**dict(refid="1.2.3.4", ref_display="time.example", stratum=3, leap="Normal", offset=0.0, last_offset=0.0, rms=1e-5, root_delay=1e-3, root_disp=2e-3), **k}
GPS = lambda **k: {**dict(connected=True, mode=3, used=8, seen=11, age=1, hdop=1.1, pdop=1.9, receiver=dict(driver="u-blox", path="/dev/ttyACM0", bps=9600)), **k}


def snap(offset=0.0, gps=None, error=None, **trk):
    return dict(chrony=dict(tracking=TRK(offset=offset, **trk), sources=[SRC()]), gps=gps if gps is not None else GPS(), error=error, updated=1000.0)


class FormatLimit(unittest.TestCase):
    def test_units(self):
        for s, want in ((0.1, "100 ms"), (0.005, "5 ms"), (0.0015, "1.5 ms"), (0.00025, "250 µs"), (1.5, "1.5 s"), (2, "2 s"), (0.001, "1 ms")):
            self.assertEqual(alerts.fmt_limit(s), want)


class OffsetRule(unittest.TestCase):
    def ev(self, s, monitored=("offset",), limits=None, gps_expected=False): return alerts.evaluate(s, set(monitored), gps_expected, limits)
    def test_not_judged_unless_monitored(self):
        conds, info, ev = self.ev(snap(5.0), monitored=("sync",)); self.assertNotIn("offset", conds); self.assertNotIn("offset", ev)
    def test_within_the_limit_is_fine_and_is_judged(self):
        conds, info, ev = self.ev(snap(0.05)); self.assertIsNone(conds["offset"]); self.assertIn("offset", ev); self.assertIn("within the ±100 ms limit", info["offset"])
    def test_beyond_the_limit_in_either_direction(self):
        for off in (0.25, -0.25):
            with self.subTest(offset=off):
                msg = self.ev(snap(off))[0]["offset"]; self.assertIn("beyond the ±100 ms limit", msg); self.assertIn(f"{off * 1000:+.2f} ms", msg)
    def test_exactly_at_the_limit_is_not_above_it(self): self.assertIsNone(self.ev(snap(0.1))[0]["offset"]); self.assertIsNotNone(self.ev(snap(0.1000001))[0]["offset"])
    def test_configured_limit(self):
        lim = {"offset_s": 0.005}
        self.assertIsNone(self.ev(snap(0.004), limits=lim)[0]["offset"]); self.assertIn("±5 ms", self.ev(snap(0.006), limits=lim)[0]["offset"])
        self.assertIn("±250 µs", self.ev(snap(0.001), limits={"offset_s": 0.00025})[0]["offset"])
    def test_not_judged_while_chrony_is_unreadable_or_has_nothing_yet(self):
        conds, info, ev = self.ev(snap(5.0, error="Cannot talk to daemon"), monitored=("sync", "offset")); self.assertNotIn("offset", ev)
        self.assertIsNone(alerts.evaluate(dict(chrony={}, error=None), {"offset"}, False))
    def test_alone_it_does_not_touch_the_other_rules(self):
        conds, info, ev = self.ev(snap(0.5)); self.assertEqual((set(conds), ev), ({"offset"}, {"offset"}))


class SatsRule(unittest.TestCase):
    def ev(self, g, monitored=("sats",), limits=None, gps_expected=True): return alerts.evaluate(snap(gps=g), set(monitored), gps_expected, limits)
    def test_enough_satellites_is_fine(self):
        conds, info, ev = self.ev(GPS(used=8)); self.assertIsNone(conds["sats"]); self.assertIn("sats", ev); self.assertIn("8 of 11 satellites used (minimum 4)", info["sats"])
    def test_too_few(self):
        msg = self.ev(GPS(used=3, mode=2))[0]["sats"]; self.assertEqual(msg, "only 3 of 11 satellites used in the fix (minimum 4)")
    def test_exactly_the_minimum_is_enough(self): self.assertIsNone(self.ev(GPS(used=4))[0]["sats"]); self.assertIsNotNone(self.ev(GPS(used=3))[0]["sats"])
    def test_configured_minimum(self):
        self.assertIsNone(self.ev(GPS(used=6), limits={"min_sats": 6})[0]["sats"]); self.assertIn("minimum 7", self.ev(GPS(used=6), limits={"min_sats": 7})[0]["sats"])
    def test_without_a_fix_it_leaves_the_judging_to_the_gps_alert(self):
        for g in (GPS(mode=1, used=0), GPS(mode=0, used=0), GPS(mode=None, used=0)):
            conds, info, ev = self.ev(g, monitored=("sats", "gps")); self.assertNotIn("sats", ev); self.assertNotIn("sats", conds); self.assertIn("no fix", conds["gps"])
    def test_not_judged_when_gpsd_is_down_stale_or_erroring(self):
        for g in (GPS(connected=False, used=0), GPS(age=60, used=1), GPS(error="connection lost", used=1), {}):
            with self.subTest(g=g): self.assertNotIn("sats", self.ev(g)[2])
    def test_not_judged_when_no_gps_is_expected_or_the_rule_is_off(self):
        self.assertNotIn("sats", self.ev(GPS(used=1), gps_expected=False)[2]); self.assertNotIn("sats", self.ev(GPS(used=1), monitored=("gps",))[2])


class Lifecycle(unittest.TestCase):
    """Through the real alert state machine: titles, the details that come with them, the event log, and recovery."""
    def setUp(self):
        self.sent, self.ev, self.t = [], [], [10_000.0]
        self.a = alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, now=lambda: self.t[0], report=lambda *x: self.ev.append(x))
    def run_tick(self, s, monitored, gps_expected=True, **limits):
        conds, info, evaluated = alerts.evaluate(s, set(monitored), gps_expected, limits or None)
        self.a.update(conds, info, evaluated, now=self.t[0], context={k: alerts.describe(s, k) for k, v in conds.items() if v})
    def test_offset_alert_and_recovery(self):
        bad = snap(0.4); self.run_tick(bad, ["offset"], offset_s=0.1)
        self.assertIn("Clock offset too large", self.sent[0]); self.assertIn("+400.00 ms is beyond the ±100 ms limit", self.sent[0])
        self.assertIn("Reference: time.example", self.sent[0]); self.assertIn("time.example (1.2.3.4): selected", self.sent[0])      # diagnostic details, like the sync alert
        self.assertEqual(self.ev[0][:3], ("error", "offset", "Clock offset too large"))
        self.t[0] += 120; self.run_tick(snap(0.0004), ["offset"], offset_s=0.1)
        self.assertIn("Clock offset back within limit", self.sent[1]); self.assertIn("Resolved after 2m 0s", self.sent[1]); self.assertEqual(self.ev[1][:3], ("ok", "offset", "Clock offset back within limit"))
    def test_sats_alert_carries_the_gps_details(self):
        s = snap(gps=GPS(used=2, seen=9, mode=2, hdop=6.5)); self.run_tick(s, ["sats"], min_sats=4)
        m = self.sent[0]; self.assertIn("Few GPS satellites", m); self.assertIn("only 2 of 9 satellites used", m); self.assertIn("HDOP 6.5", m); self.assertIn("u-blox /dev/ttyACM0", m)
        self.t[0] += 60; self.run_tick(snap(gps=GPS(used=9)), ["sats"], min_sats=4); self.assertIn("GPS satellites back to normal", self.sent[1]); self.assertIn("9 of 11 satellites used", self.sent[1])
        self.assertEqual([e[1] for e in self.ev], ["sats", "sats"])
    def test_losing_the_fix_does_not_look_like_a_recovery_of_the_satellite_alert(self):
        self.run_tick(snap(gps=GPS(used=2, mode=2)), ["sats", "gps"], min_sats=4); self.assertEqual(len(self.sent), 1)                  # low satellites
        self.t[0] += 60; self.run_tick(snap(gps=GPS(used=0, mode=1)), ["sats", "gps"], min_sats=4)                                      # then the fix is gone: the gps alert speaks
        self.assertEqual([m.split("·")[1].split("\n")[0].strip() for m in self.sent], ["Few GPS satellites", "GPS fix lost"])         # no bogus "satellites back to normal"
        self.assertEqual(sorted(a["title"] for a in self.a.active()), ["Few GPS satellites", "GPS fix lost"])
    def test_one_alert_per_problem_not_one_per_tick(self):
        for _ in range(5): self.run_tick(snap(0.4), ["offset"]); self.t[0] += 10
        self.assertEqual(len(self.sent), 1)
    def test_both_rules_together_with_the_old_ones(self):
        s = snap(0.4, gps=GPS(used=1, mode=2)); self.run_tick(s, ["sync", "gps", "falseticker", "offset", "sats"])
        self.assertEqual(sorted(a["title"] for a in self.a.active()), ["Clock offset too large", "Few GPS satellites"])


def config(**env):
    """(ALERT_ON, ALERT_OFFSET_MS, ALERT_MIN_SATS, SYNC_BAD_MS, stderr) as computed in a fresh interpreter."""
    e = {k: v for k, v in os.environ.items() if not k.startswith(("ALERT_", "SYNC_"))}
    e.update(DATA_DIR=tempfile.mkdtemp(), **env)
    r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {ROOT!r}); import app; print(sorted(app.ALERT_ON), app.ALERT_OFFSET_MS, app.ALERT_MIN_SATS, app.SYNC_BAD_MS)"],
                       capture_output=True, text=True, env=e, check=True)
    on, rest = r.stdout.split("]", 1); return eval(on + "]"), *[float(x) for x in rest.split()], r.stderr


class Configuration(unittest.TestCase):
    def test_defaults_change_nothing_for_existing_installs(self):
        on, off_ms, sats, bad, err = config(); self.assertEqual(on, ["falseticker", "gps", "sync"]); self.assertEqual((off_ms, sats), (100.0, 4.0)); self.assertEqual(err, "")
    def test_setting_a_limit_switches_its_rule_on(self):
        self.assertEqual(config(ALERT_OFFSET_MS="5")[0], ["falseticker", "gps", "offset", "sync"]); self.assertEqual(config(ALERT_MIN_SATS="5")[0], ["falseticker", "gps", "sats", "sync"])
        on, off_ms, sats, *_ = config(ALERT_OFFSET_MS="2.5", ALERT_MIN_SATS="6"); self.assertEqual((on, off_ms, sats), (["falseticker", "gps", "offset", "sats", "sync"], 2.5, 6.0))
    def test_without_a_limit_the_offset_rule_follows_the_dashboards_red_limit(self):
        self.assertEqual(config(ALERT_ON="sync,offset")[2:4], (4.0, 100.0)); self.assertEqual(config(ALERT_ON="offset", SYNC_BAD_MS="40")[1], 40.0)
    def test_alert_on_given_explicitly_rules_alone(self):
        self.assertEqual(config(ALERT_ON="sync,offset,sats")[0], ["offset", "sats", "sync"]); self.assertEqual(config(ALERT_ON=" Sync , GPS ")[0], ["gps", "sync"])
        self.assertEqual(config(ALERT_ON="")[0], [])                                                                      # (as before: blank means nothing is watched)
    def test_a_limit_without_its_rule_in_alert_on_is_called_out(self):
        on, *_, err = config(ALERT_ON="sync", ALERT_OFFSET_MS="5", ALERT_MIN_SATS="5"); self.assertEqual(on, ["sync"])
        self.assertIn("ALERT_OFFSET_MS is set but 'offset' is not in ALERT_ON", err); self.assertIn("ALERT_MIN_SATS is set but 'sats' is not in ALERT_ON", err)
    def test_typos_in_alert_on_are_reported_not_silent(self):
        on, *_, err = config(ALERT_ON="sync,offest,satelites"); self.assertEqual(on, ["offest", "satelites", "sync"]); self.assertIn("unknown alert type 'offest'", err); self.assertIn("known: sync, gps, falseticker, offset, sats", err)
    def test_junk_limits_fall_back_and_say_so(self):
        for bad in ("abc", "-3", "0", "nan"):
            with self.subTest(value=bad):
                *_, err = config(ALERT_OFFSET_MS=bad); self.assertIn("ALERT_OFFSET_MS", err)
        on, off_ms, sats, bad, err = config(ALERT_MIN_SATS="many"); self.assertEqual(sats, 4.0); self.assertIn("ALERT_MIN_SATS='many' is not a whole number; using 4", err)
        self.assertEqual(config(ALERT_MIN_SATS="0")[2], 1.0)                                                               # at least one satellite makes sense; zero would never fire
        self.assertEqual(config(ALERT_MIN_SATS="5.0")[2], 5.0)


class Status(unittest.TestCase):
    def test_monitoring_lists_the_new_rules_and_hides_gps_ones_without_gps(self):
        with mock.patch.object(app, "ALERT_ON", {"sync", "offset", "sats"}), mock.patch.object(app, "GPS_EXPECTED", False):
            self.assertEqual(app.alert_status()["monitoring"], ["sync", "offset"])
        with mock.patch.object(app, "ALERT_ON", set(alerts.RULES)), mock.patch.object(app, "GPS_EXPECTED", True):
            st = app.alert_status(); self.assertEqual(st["monitoring"], list(alerts.RULES)); self.assertEqual(set(st["limits"]), {"offset_ms", "min_sats", "spike_factor", "spike_min_rps"})
    def test_alert_tick_passes_the_configured_limits(self):
        with mock.patch.object(app, "DEMO", False), mock.patch.object(app, "ALERT_OFFSET_MS", 5.0), mock.patch.object(app, "ALERT_MIN_SATS", 6), \
             mock.patch.object(app, "ALERT_ON", {"offset", "sats"}), mock.patch.object(app, "GPS_EXPECTED", True), mock.patch.object(app.alerts, "evaluate", return_value=None) as ev:
            app.alert_tick()
        self.assertEqual(ev.call_args.kwargs["limits"], {"offset_s": 0.005, "min_sats": 6, "spike_factor": app.ALERT_SPIKE_FACTOR, "spike_min_rps": app.ALERT_SPIKE_MIN_RPS})


class EndToEnd(unittest.TestCase):
    """The dashboard's live state -> alert_tick() -> a message, with the limits from the configuration."""
    def setUp(self):
        self.sent = []
        a = alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, store=None, report=lambda *x: None)
        for p in (mock.patch.object(app, "ALERTS", a), mock.patch.object(app, "DEMO", False), mock.patch.object(app, "GPS_EXPECTED", True), mock.patch.object(app, "log")): p.start()
        self.saved = dict(app.state)
    def tearDown(self): mock.patch.stopall(); app.state.clear(); app.state.update(self.saved)
    def set_state(self, offset, gps):
        with app.lock: app.state.update(chrony=dict(tracking=TRK(offset=offset), sources=[SRC()]), gps=gps, error=None, updated=1000.0)
    def test_offset_limit_from_the_configuration_decides(self):
        with mock.patch.object(app, "ALERT_ON", {"offset"}), mock.patch.object(app, "ALERT_OFFSET_MS", 5.0), mock.patch.object(app, "ALERT_MIN_SATS", 4):
            self.set_state(0.004, GPS()); app.alert_tick(); self.assertEqual(self.sent, [])                     # 4 ms: inside a 5 ms limit
            self.set_state(0.007, GPS()); app.alert_tick(); self.assertEqual(len(self.sent), 1)
            self.assertIn("Clock offset too large", self.sent[0]); self.assertIn("+7.00 ms is beyond the ±5 ms limit", self.sent[0]); self.assertIn("1.2.3.4: selected", self.sent[0])
    def test_satellite_minimum_from_the_configuration_decides(self):
        with mock.patch.object(app, "ALERT_ON", {"sats"}), mock.patch.object(app, "ALERT_OFFSET_MS", 100.0), mock.patch.object(app, "ALERT_MIN_SATS", 6):
            self.set_state(0.0, GPS(used=7)); app.alert_tick(); self.assertEqual(self.sent, [])
            self.set_state(0.0, GPS(used=5, seen=12)); app.alert_tick()
            self.assertEqual(len(self.sent), 1); self.assertIn("Few GPS satellites", self.sent[0]); self.assertIn("only 5 of 12 satellites used in the fix (minimum 6)", self.sent[0])
    def test_rules_that_are_not_switched_on_stay_silent(self):
        with mock.patch.object(app, "ALERT_ON", {"sync", "gps", "falseticker"}):
            self.set_state(5.0, GPS(used=1, mode=2)); app.alert_tick(); self.assertEqual(self.sent, [])
