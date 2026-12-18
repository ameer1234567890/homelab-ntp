"""Parser tests (stdlib only): python3 -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app
from app import ParseError

def rows(*lines): return [l.split(",") for l in lines]
TRACKING = "A9FEA001,GPS,1,1700000000.0,-0.000002,-0.000001,0.000003,-4.2,0.001,0.01,0.0001,0.0002,16.0,Normal"

class Tracking(unittest.TestCase):
    def test_ok(self):
        t = app.parse_tracking(rows(TRACKING))
        self.assertEqual((t["refid"], t["stratum"], t["leap"]), ("GPS", 1, "Normal"))
        self.assertAlmostEqual(t["offset"], -2e-6); self.assertAlmostEqual(t["freq_ppm"], -4.2)
    def test_unsynchronised_has_empty_name(self):
        t = app.parse_tracking(rows("00000000,,0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,Not synchronised"))
        self.assertEqual((t["refid"], t["leap"]), ("00000000", "Not synchronised"))
    def test_extra_columns_from_newer_chrony_are_ignored(self):
        self.assertEqual(app.parse_tracking(rows(TRACKING + ",1,2,3"))["stratum"], 1)
    def test_too_few_columns_is_an_error_not_zeros(self):
        with self.assertRaisesRegex(ParseError, "expected at least 14 columns, got 5"): app.parse_tracking(rows("a,b,1,2,3"))
    def test_garbage_number_is_an_error(self):
        with self.assertRaisesRegex(ParseError, r"column 5 \(system time offset\) is not a number"):
            app.parse_tracking(rows(TRACKING.replace("-0.000002", "oops")))
    def test_nan_is_an_error(self):
        with self.assertRaisesRegex(ParseError, "not finite"): app.parse_tracking(rows(TRACKING.replace("-4.2", "nan")))
    def test_empty_output(self):
        with self.assertRaisesRegex(ParseError, "empty output"): app.parse_tracking([])

class Sources(unittest.TestCase):
    GOOD = ["#,*,GPS,0,4,377,3,-0.000002,-0.000002,0.0001", "^,+,time.google.com,1,6,377,40,-0.00014,-0.00013,0.0018"]
    def test_ok(self):
        s, w = app.parse_sources(rows(*self.GOOD))
        self.assertEqual([x["name"] for x in s], ["GPS", "time.google.com"]); self.assertEqual(w, [])
        self.assertEqual((s[0]["mode"], s[0]["state"], s[0]["reach"], s[0]["lastrx"]), ("#", "*", "377", 3))
    def test_bad_row_is_skipped_and_reported_good_rows_kept(self):
        s, w = app.parse_sources(rows(self.GOOD[0], "garbage", "^,Q,host,1,6,377,1,0,0,0", "^,+,host,1,6,999,1,0,0,0", self.GOOD[1]))
        self.assertEqual(len(s), 2); self.assertEqual(len(w), 3)
        self.assertTrue(any("expected at least 8" in x for x in w)); self.assertTrue(any("unknown source state" in x for x in w))
        self.assertTrue(any("not octal" in x for x in w))
    def test_never_received_is_none(self):
        s, _ = app.parse_sources(rows("^,?,x.example,0,6,0,4294967295,0,0,0"))
        self.assertIsNone(s[0]["lastrx"])
    def test_missing_error_column_is_none_not_zero(self):
        s, _ = app.parse_sources(rows("^,+,h,1,6,377,1,0.001"))
        self.assertIsNone(s[0]["error"])

class ServerStats(unittest.TestCase):
    def test_ok(self): self.assertEqual(app.parse_serverstats(rows("10,2,5,1,0,0,0,0,0"))["ntp_drops"], 1)
    def test_short(self):
        with self.assertRaisesRegex(ParseError, "expected at least 4"): app.parse_serverstats(rows("1,2"))

class Clients(unittest.TestCase):
    def test_ok_and_never(self):
        c, w = app.parse_clients(rows("192.168.1.20,100,0,6,6,31,0,0,-,4294967295", "192.168.1.31,5,0,6,6,4294967295,0,0,-,4294967295"))
        self.assertEqual((c[0]["last"], c[1]["last"], w), (31, None, []))
    def test_bad_rows_skipped(self):
        c, w = app.parse_clients(rows("10.0.0.1,1,0,6,6,3", "short,1", "10.0.0.2,x,0,6,6,3"))
        self.assertEqual([x["host"] for x in c], ["10.0.0.1"]); self.assertEqual(len(w), 2)
    def test_every_row_is_kept_ranking_and_limiting_happen_later(self):       # chrony's table order says nothing about traffic
        c, _ = app.parse_clients(rows(*[f"10.0.0.{i},1,0,6,6,3" for i in range(80)])); self.assertEqual(len(c), 80)

class Helpers(unittest.TestCase):
    def test_ago_secs(self):
        for v, want in (("31", 31), ("0", 0), ("-1", None), ("4294967295", None), ("", None), ("x", None), (None, None)):
            self.assertEqual(app.ago_secs(v), want, v)
    def test_clean_replaces_non_finite(self):
        self.assertEqual(app.clean({"a": float("nan"), "b": [float("inf"), 1.5], "c": "x"}), {"a": None, "b": [None, 1.5], "c": "x"})
    def test_chronyc_failure_and_timeout_messages(self):
        import subprocess
        fail = mock.Mock(returncode=1, stdout="506 Cannot talk to daemon\n", stderr="")
        with mock.patch("subprocess.run", return_value=fail), self.assertRaisesRegex(RuntimeError, "tracking failed: 506 Cannot talk"): app.chronyc("tracking")
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("chronyc", 5)), self.assertRaisesRegex(RuntimeError, "timed out"): app.chronyc("sources")

def fake_chronyc(cmds):
    """cmds[name] is the output of `chronyc name`; cmds[name + '_names'] (optional) is the output of `chronyc -N name`."""
    def run(*a, numeric=False, original=False):
        item = cmds.get(a[0] + "_names", cmds[a[0]]) if original else cmds[a[0]]
        if isinstance(item, Exception): raise item
        return rows(*item)
    return mock.patch.object(app, "chronyc", side_effect=run)

class ReadChrony(unittest.TestCase):
    fake = staticmethod(fake_chronyc)
    def test_optional_commands_degrade_to_warnings(self):
        with self.fake({"tracking": [TRACKING], "sources": ["#,*,GPS,0,4,377,3,0,0,0"], "serverstats": RuntimeError("chronyc serverstats failed: 507 Not authorised"), "clients": ["bad"], "sourcestats": [], "activity": ["1,0,0,0,0"]}):
            out = app.read_chrony()
        self.assertEqual(out["tracking"]["stratum"], 1); self.assertEqual(out["server"], {}); self.assertEqual(out["clients"], [])
        self.assertEqual(len(out["warnings"]), 2)
    def test_essential_failure_aborts(self):
        with self.fake({"tracking": ["a,b"], "sources": [], "serverstats": [], "clients": [], "sourcestats": [], "activity": []}), self.assertRaises(ParseError): app.read_chrony()

class Poller(unittest.TestCase):
    def setUp(self):
        app.state.update(error=None, error_since=None, updated=0, chrony={}, gps={})
        self.demo = mock.patch.object(app, "DEMO", False); self.demo.start()
        self.miss = mock.patch.object(app, "CHRONYC_MISSING", False); self.miss.start()
        self.log = mock.patch.object(app, "log"); self.logged = self.log.start()
    def tearDown(self): mock.patch.stopall()
    GOOD = {"tracking": {"offset": 1e-6, "freq_ppm": 1.0}}
    def test_failure_sets_error_and_keeps_last_good_data(self):
        with mock.patch.object(app, "read_chrony", return_value=self.GOOD), mock.patch.object(app, "gps_snapshot", return_value={}):
            app.poll_once()
        good_at = app.state["updated"]; self.assertIsNone(app.state["error"])
        with mock.patch.object(app, "read_chrony", side_effect=RuntimeError("boom")):
            app.poll_once()
        self.assertEqual(app.state["error"], "boom"); self.assertEqual(app.state["updated"], good_at)
        self.assertEqual(app.state["chrony"], self.GOOD)       # last good data retained, but flagged by the error
    def test_error_since_is_stable_and_logged_once_then_recovery_logged(self):
        with mock.patch.object(app, "read_chrony", side_effect=RuntimeError("boom")):
            app.poll_once(); since = app.state["error_since"]; app.poll_once(); app.poll_once()
        self.assertEqual(app.state["error_since"], since)
        self.assertEqual(sum("ERROR: boom" in c.args[0] for c in self.logged.call_args_list), 1)
        with mock.patch.object(app, "read_chrony", return_value=self.GOOD), mock.patch.object(app, "gps_snapshot", return_value={}):
            app.poll_once()
        self.assertIsNone(app.state["error"]); self.assertIsNone(app.state["error_since"])
        self.assertTrue(any("recovered" in c.args[0] for c in self.logged.call_args_list))
    def test_empty_exception_message_still_reported(self):
        with mock.patch.object(app, "read_chrony", side_effect=KeyError()): app.poll_once()
        self.assertEqual(app.state["error"], "KeyError")
    def test_chronyc_missing(self):
        with mock.patch.object(app, "CHRONYC_MISSING", True): app.poll_once()
        self.assertIn("chronyc not found", app.state["error"])
    def test_gps_snapshot_reports_error_after_data(self):
        app.gps.clear(); app.gps.update(tpv={"mode": 3}, seen=app.time.time() - 40, error="cannot read from gpsd")
        g = app.gps_snapshot(); self.assertEqual(g["error"], "cannot read from gpsd"); self.assertGreater(g["age"], 30); app.gps.clear()

class SkyAngles(unittest.TestCase):
    def test_angles_validated(self):
        for v, lo, hi, want in ((45, -90, 90, 45.0), (-5.5, -90, 90, -5.5), (540, -90, 90, None), (361, 0, 360, None), (-1, 0, 360, None),
                                (None, 0, 360, None), ("12", 0, 360, None), (float("nan"), 0, 360, None), (True, 0, 360, None)):
            self.assertEqual(app._angle(v, lo, hi), want, v)
    def test_snapshot_marks_bad_positions_as_none_but_keeps_satellite(self):
        sky = {"satellites": [{"PRN": 5, "el": 30, "az": 100, "ss": 35, "used": True, "gnssid": 0},
                              {"PRN": 6, "el": 540, "az": 3250, "ss": 20, "used": False, "gnssid": 2}, {"PRN": 7, "ss": 10}]}
        app.gps.clear(); app.gps.update(tpv={"mode": 3}, sky=sky, seen=app.time.time())
        g = app.gps_snapshot(); app.gps.clear()
        self.assertEqual([(x["prn"], x["el"], x["az"]) for x in g["sats"]], [(5, 30.0, 100.0), (6, None, None), (7, None, None)])
        self.assertEqual(g["seen"], 3)

class SourceStats(unittest.TestCase):
    GOOD = ["GPS,30,12,480,0.004,0.021,-0.000002,0.000095", "time.google.com,18,9,1210,0.207,0.145,0.0001,0.00048"]
    def test_ok_keyed_by_name(self):
        st, w = app.parse_sourcestats(rows(*self.GOOD)); self.assertEqual(w, [])
        g = st["GPS"]; self.assertEqual((g["np"], g["span"]), (30, 480))
        self.assertAlmostEqual(g["freq_ppm"], 0.004); self.assertAlmostEqual(g["skew_ppm"], 0.021); self.assertAlmostEqual(g["std_dev"], 95e-6)
    def test_extra_columns_ignored(self): self.assertIn("x", app.parse_sourcestats(rows(self.GOOD[0].replace("GPS", "x") + ",9,9"))[0])
    def test_bad_rows_skipped_and_reported(self):
        st, w = app.parse_sourcestats(rows(self.GOOD[0], "short,1,2", "bad,3,1,10,oops,0,0,0", "nan,3,1,10,nan,0,0,0"))
        self.assertEqual(list(st), ["GPS"]); self.assertEqual(len(w), 3)
        self.assertTrue(any("expected at least 8" in x for x in w)); self.assertTrue(any("frequency" in x and "not a number" in x for x in w))
    def test_empty_is_fine(self): self.assertEqual(app.parse_sourcestats([]), ({}, []))

class Activity(unittest.TestCase):
    def test_ok(self): self.assertEqual(app.parse_activity(rows("4,1,0,2,3")), dict(online=4, offline=1, burst_online=0, burst_offline=2, unresolved=3))
    def test_short(self):
        with self.assertRaisesRegex(ParseError, "expected at least 5 columns, got 2"): app.parse_activity(rows("1,2"))
    def test_not_a_number(self):
        with self.assertRaisesRegex(ParseError, r"column 5 \(unresolved\)"): app.parse_activity(rows("1,2,3,4,x"))
    def test_empty(self):
        with self.assertRaisesRegex(ParseError, "empty output"): app.parse_activity([])

class ReadChronyExtras(unittest.TestCase):
    fake = staticmethod(fake_chronyc)
    BASE = {"tracking": [TRACKING], "sources": ["#,*,GPS,0,4,377,3,0,0,0", "^,+,time.google.com,1,6,377,4,0,0,0", "^,?,new.example,2,6,0,4294967295,0,0,0"],
            "serverstats": ["1,0,0,0"], "clients": []}
    def test_stats_joined_by_name_and_missing_is_none(self):
        cmds = {**self.BASE, "sourcestats": ["GPS,30,12,480,0.004,0.021,0,0.000095"], "activity": ["2,0,0,0,1"]}
        with self.fake(cmds): out = app.read_chrony()
        by = {s["name"]: s for s in out["sources"]}
        self.assertEqual(by["GPS"]["stats"]["np"], 30); self.assertIsNone(by["time.google.com"]["stats"]); self.assertIsNone(by["new.example"]["stats"])
        self.assertEqual(out["activity"]["unresolved"], 1); self.assertEqual(out["warnings"], [])
    def test_sourcestats_and_activity_failures_degrade_to_warnings(self):
        cmds = {**self.BASE, "sourcestats": RuntimeError("chronyc sourcestats failed: 507 Not authorised"), "activity": ["1,2"]}
        with self.fake(cmds): out = app.read_chrony()
        self.assertEqual(out["tracking"]["stratum"], 1); self.assertEqual(out["activity"], {})
        self.assertTrue(all(s["stats"] is None for s in out["sources"])); self.assertEqual(len(out["warnings"]), 2)

if __name__ == "__main__": unittest.main()
