"""NTP request rate over time (chart) and the request-spike alert."""
import http.client, json, os, re, shutil, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alerts, app
import demodata
from served import Served

def _page():
    """The dashboard as the browser receives it: the markup (index.html), its script (app.js) and its styles (style.css)."""
    out = []
    for name in ("index.html", "app.js", "style.css"):
        with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: out.append(fh.read())
    return "\n".join(out)
HTML = _page()
T = 1_800_000_030.0                   # 30 s into a minute
M = int(T // 60)                      # that minute

def filled(per_minute=60, drops=0, minutes=200, upto=M - 1, start=None):
    """A counter with `per_minute` requests in each of `minutes` whole minutes ending at minute `upto`."""
    sv = Served(None, now=lambda: T)
    for m in range(upto - minutes + 1, upto + 1): sv.add(ntp=per_minute, drops=drops, now=m * 60 + 5)
    return sv

class Series(unittest.TestCase):
    def test_a_steady_load_is_a_flat_rate(self):
        sv = filled(60, drops=6, upto=M); sv.add(ntp=30, drops=3, now=M * 60 + 5)      # the minute in progress: 30 requests in its first 30 s... counted for 30 s
        r = sv.rate_series(3600, now=T)
        self.assertEqual(r["bucket"], 60); self.assertEqual(len(r["points"]), 60)
        for t, rps, dps in r["points"][:-1]: self.assertEqual((rps, dps), (1.0, 0.1))
        self.assertAlmostEqual(r["points"][-1][1], 3.0, places=3)                       # the minute in progress was already full: 60+30 in 30 s
    def test_the_minute_in_progress_counts_for_the_seconds_that_have_passed(self):
        sv = filled(60, upto=M - 1); sv.add(ntp=15, now=M * 60 + 1)                     # 15 requests in the 30 s so far = 0.5 req/s
        self.assertAlmostEqual(sv.rate_series(3600, now=T)["points"][-1][1], 0.5, places=3)
    def test_the_minute_in_progress_is_left_out_while_it_has_under_20_seconds(self):
        now = M * 60 + 10; sv = filled(60, upto=M - 1); pts = sv.rate_series(3600, now=now)["points"]
        self.assertEqual(len(pts), 60); self.assertTrue(all(p[1] == 1.0 for p in pts)); self.assertLess(pts[-1][0], M * 60)
    def test_minutes_with_nothing_counted_are_zero(self):
        sv = Served(None, now=lambda: T)
        for m in range(M - 60, M, 2): sv.add(ntp=120, now=m * 60 + 5)                  # every other minute
        pts = sv.rate_series(3600, now=T)["points"]; self.assertEqual({p[1] for p in pts[:-1]}, {0.0, 2.0})
    def test_an_empty_counter_gives_zeros_not_errors(self):
        r = Served(None, now=lambda: T).rate_series(3600, now=T); self.assertTrue(r["points"]); self.assertEqual({p[1] for p in r["points"]}, {0.0})
    def test_long_spans_are_averaged_into_whole_minute_buckets_with_a_bounded_count(self):
        sv = filled(60, minutes=30 * 24 * 60, upto=M - 1)
        for span, minutes in ((6 * 3600, 2), (24 * 3600, 6), (7 * 86400, 42), (30 * 86400, 180)):
            r = sv.rate_series(span, now=T); self.assertEqual(r["bucket"], minutes * 60, span); self.assertLessEqual(len(r["points"]), 241, span)
            self.assertTrue(all(abs(p[1] - 1.0) < 1e-9 for p in r["points"][:-1]), span)    # averaging a flat load changes nothing
    def test_averaging_keeps_the_total_a_spike_does_not_vanish(self):
        sv = filled(60, minutes=24 * 60, upto=M - 1); sv.add(ntp=6000, now=(M - 300) * 60 + 5)        # one minute at 100 req/s inside a 6-minute bucket
        peak = max(p[1] for p in sv.rate_series(24 * 3600, now=T)["points"]); self.assertGreater(peak, 1.0 + 99 / 6 - 0.5)
    def test_points_are_in_order_and_inside_the_span(self):
        pts = filled(60).rate_series(3 * 3600, now=T)["points"]
        self.assertEqual([p[0] for p in pts], sorted(p[0] for p in pts)); self.assertGreaterEqual(pts[0][0], T - 3 * 3600 - 60); self.assertLessEqual(pts[-1][0], T)
    def test_dropped_requests_have_their_own_rate(self):
        self.assertEqual(filled(60, drops=30).rate_series(3600, now=T)["points"][5][2], 0.5)

class Summary(unittest.TestCase):
    def test_the_recent_rate_is_the_last_five_whole_minutes_and_ignores_the_minute_in_progress(self):
        sv = filled(60, minutes=200, upto=M - 6)
        for m in range(M - 5, M): sv.add(ntp=600, drops=60, now=m * 60 + 5)
        sv.add(ntp=999_999, now=M * 60 + 5)                                                  # the unfinished minute must not leak in
        r = sv.rate_summary(now=T); self.assertEqual((r["recent"], r["drops"], r["peak"], r["recent_s"]), (10.0, 1.0, 10.0, 300))
    def test_the_usual_rate_is_the_median_minute_before_the_recent_window(self):
        r = filled(60, minutes=200, upto=M - 6).rate_summary(now=T); self.assertEqual(r["usual"], 1.0)
    def test_an_earlier_spike_does_not_move_the_usual_rate(self):
        sv = filled(60, minutes=200, upto=M - 6)
        for m in range(M - 40, M - 30): sv.add(ntp=60_000, now=m * 60 + 6)                  # ten minutes at 1000x
        self.assertEqual(sv.rate_summary(now=T)["usual"], 1.0)
    def test_the_recent_window_is_not_part_of_the_usual_rate(self):
        sv = filled(60, minutes=200, upto=M - 6)
        for m in range(M - 5, M): sv.add(ntp=60_000, now=m * 60 + 5)
        self.assertEqual(sv.rate_summary(now=T)["usual"], 1.0)
    def test_still_learning_below_an_hour_of_data(self):
        self.assertIsNone(filled(60, minutes=59, upto=M - 6).rate_summary(now=T)["usual"])
        self.assertEqual(filled(60, minutes=60, upto=M - 6).rate_summary(now=T)["usual"], 1.0)
    def test_minutes_with_no_data_are_not_counted_as_zero_in_the_usual_rate(self):
        sv = Served(None, now=lambda: T)
        for m in range(M - 400, M - 6, 5): sv.add(ntp=60, now=m * 60 + 5)                   # only every fifth minute has data (the app was not always running)
        self.assertEqual(sv.rate_summary(now=T)["usual"], 1.0)
    def test_the_usual_rate_looks_back_at_most_a_day(self):
        sv = filled(6000, minutes=200, upto=M - 24 * 60 - 10)                                # a hundred times busier, but more than a day ago
        for m in range(M - 24 * 60 + 1, M - 5): sv.add(ntp=60, now=m * 60 + 5)
        self.assertEqual(sv.rate_summary(now=T)["usual"], 1.0)
    def test_nothing_counted_recently_is_a_rate_of_zero(self): self.assertEqual(filled(60, minutes=200, upto=M - 20).rate_summary(now=T)["recent"], 0.0)

def snap(recent, usual, was=False, drops=0.0, error=None):
    s = {"chrony": {"tracking": {"offset": 0.0}}, "rate": dict(recent=recent, usual=usual, drops=drops, peak=recent, recent_s=300, baseline_s=86400, was_active=was)}
    if error: s["error"] = error
    return s
LIM = {"spike_factor": 3.0, "spike_min_rps": 5.0}

class Rule(unittest.TestCase):
    def judge(self, s, limits=LIM, monitored=("spike",)): return alerts.evaluate(s, set(monitored), False, limits=limits)
    def test_fires_at_the_factor_and_not_below(self):
        self.assertIsNotNone(self.judge(snap(30, 10))[0]["spike"]); self.assertIsNone(self.judge(snap(29.9, 10))[0]["spike"])
    def test_a_big_ratio_at_a_tiny_rate_is_not_worth_a_message(self):
        self.assertIsNone(self.judge(snap(4.9, 0.1))[0]["spike"]); self.assertIsNotNone(self.judge(snap(5.0, 0.1))[0]["spike"])
    def test_once_raised_it_holds_until_the_rate_is_well_back_down(self):          # factor 3: holds while at least 2x, clears below
        self.assertIsNotNone(self.judge(snap(20.5, 10, was=True))[0]["spike"]); self.assertIsNone(self.judge(snap(19.5, 10, was=True))[0]["spike"])
        self.assertIsNone(self.judge(snap(20.5, 10, was=False))[0]["spike"])        # ...but it takes the full factor to raise it
    def test_the_floor_still_applies_while_holding(self): self.assertIsNone(self.judge(snap(4, 0.5, was=True))[0]["spike"])
    def test_not_judged_while_still_learning_what_is_usual(self):
        res = self.judge(snap(500, None)); self.assertNotIn("spike", res[0]); self.assertNotIn("spike", res[2])
    def test_not_judged_without_rate_data(self):
        res = self.judge({"chrony": {"tracking": {"offset": 0.0}}}); self.assertNotIn("spike", res[0]); self.assertNotIn("spike", res[2])
    def test_only_when_the_rule_is_on(self):
        self.assertNotIn("spike", self.judge(snap(500, 1), monitored=("sync",))[0])
    def test_not_judged_while_chrony_cannot_be_read(self):           # the counters stop moving then; a "rate" would mean nothing
        res = self.judge(snap(0.0, 100, error="chronyc failed"), monitored=("spike", "sync")); self.assertNotIn("spike", res[2])
    def test_defaults_are_3x_and_5_req_per_s(self):
        self.assertEqual((alerts.DEFAULT_SPIKE_FACTOR, alerts.DEFAULT_SPIKE_MIN_RPS), (3.0, 5.0))
        self.assertIsNotNone(self.judge(snap(30, 10), limits={})[0]["spike"]); self.assertIsNone(self.judge(snap(29, 10), limits={})[0]["spike"])
    def test_the_message_says_what_happened(self):
        msg = self.judge(snap(48.2, 15.0))[0]["spike"]
        for part in ("48.2 req/s", "5m", "3.2×", "15.0 req/s", "limit 3×", "5.00 req/s"): self.assertIn(part, msg)
    def test_the_titles_and_diagnostic_lines(self):
        self.assertEqual(alerts._titles("spike"), ("NTP request spike", "NTP request rate back to normal"))
        lines = alerts.describe(snap(48.2, 15.0, drops=3.1), "spike"); text = "\n".join(lines)
        for part in ("48.2 req/s", "Usual: 15.0 req/s", "3.10 req/s", "dropped"): self.assertIn(part, text)
        self.assertIn("None of it was dropped", "\n".join(alerts.describe(snap(48.2, 15.0, drops=0.0), "spike")))
    def test_it_is_one_of_the_rules(self): self.assertIn("spike", alerts.RULES)
    def test_rates_read_well(self): self.assertEqual([alerts.fmt_rate(v) for v in (0.421, 9.99, 48.2, 1234.5)], ["0.42 req/s", "9.99 req/s", "48.2 req/s", "1,234 req/s"])

class Announcing(unittest.TestCase):
    def test_a_lasting_spike_is_announced_once_and_its_end_too(self):
        now, sent = [1000.0], []
        a = alerts.Alerts(send=sent.append, name="ntp-1", after=60, recover_after=30, grace=0, now=lambda: now[0])
        def tick(s):
            res = alerts.evaluate(s, {"spike"}, False, limits=LIM); a.update(*res, context={"spike": alerts.describe(s, "spike")} if res[0]["spike"] else None)
        tick(snap(60, 10)); self.assertEqual(sent, [])                                 # not yet: it must last 60 s
        now[0] += 61; tick(snap(60, 10, was=False)); self.assertEqual(len(sent), 1); self.assertIn("NTP request spike", sent[0]); self.assertIn("req/s", sent[0])
        now[0] += 10; tick(snap(60, 10, was=True)); self.assertEqual(len(sent), 1)     # still the same alert, no repeat
        now[0] += 5; tick(snap(12, 10, was=True)); now[0] += 31; tick(snap(12, 10, was=True))
        self.assertEqual(len(sent), 2); self.assertIn("back to normal", sent[1])
    def test_a_short_blip_is_never_announced(self):
        now, sent = [1000.0], []
        a = alerts.Alerts(send=sent.append, name="x", after=60, recover_after=30, grace=0, now=lambda: now[0])
        for s in (snap(60, 10), snap(10, 10)):
            a.update(*alerts.evaluate(s, {"spike"}, False, limits=LIM)); now[0] += 30
        self.assertEqual(sent, [])

class Config(unittest.TestCase):
    def setUp(self): self.log = mock.patch.object(app, "log").start()
    def tearDown(self): mock.patch.stopall()
    def env(self, value):
        with mock.patch.dict(os.environ, {"X_TEST": value}): return app._env_float("X_TEST", 3.0, 1.1)
    def test_blank_and_valid_values(self): self.assertEqual((self.env(""), self.env("2.5"), self.env(" 4 ")), (3.0, 2.5, 4.0)); self.log.assert_not_called()
    def test_bad_values_fall_back_to_the_default_and_say_so(self):
        for bad in ("abc", "nan", "inf", "-1", "1.0"): self.assertEqual(self.env(bad), 3.0, bad)
        self.assertEqual(self.log.call_count, 5)
    def test_the_factor_switches_the_rule_on_only_when_given(self):
        self.assertIn("spike", app.alerts.RULES); self.assertNotIn("spike", {"sync", "gps", "falseticker"})   # the default set: an upgrade sends no new messages by itself

class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]; threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        mock.patch.object(app, "SERVED", filled(60, drops=3, minutes=300, upto=M - 1)).start(); mock.patch.object(app, "ALERT_ON", {"sync"}).start()
        mock.patch.object(app, "ALERT_SPIKE_FACTOR", 3.0).start(); mock.patch.object(app, "ALERT_SPIKE_MIN_RPS", 5.0).start()
    def tearDown(self): mock.patch.stopall()
    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", path); r = c.getresponse(); body = json.loads(r.read()); c.close(); return r.status, body
    def test_every_range_works_and_the_default_is_24h(self):
        for name, span in app.RATE_RANGES.items():
            code, d = self.get(f"/api/request-rate?range={name}"); self.assertEqual((code, d["span"]), (200, span)); self.assertTrue(d["points"] and d["bucket"] >= 60)
        self.assertEqual(self.get("/api/request-rate")[1]["span"], 86400)
    def test_an_unknown_range_is_a_400(self):
        code, d = self.get("/api/request-rate?range=2h"); self.assertEqual(code, 400); self.assertIn("range must be one of", d["error"])
    def test_without_the_rule_there_is_no_alert_block(self): self.assertIsNone(self.get("/api/request-rate")[1]["alert"])
    def test_with_the_rule_the_threshold_is_the_larger_of_the_floor_and_factor_times_usual(self):
        with mock.patch.object(app, "ALERT_ON", {"sync", "spike"}):
            a = self.get("/api/request-rate")[1]["alert"]
            self.assertEqual((a["factor"], a["min_rps"], a["usual"], a["threshold"]), (3.0, 5.0, 1.0, 5.0))      # 3 x 1 = 3 < 5
            with mock.patch.object(app, "SERVED", filled(1200, minutes=300, upto=M - 1)):
                a = self.get("/api/request-rate")[1]["alert"]; self.assertEqual((a["usual"], a["threshold"]), (20.0, 60.0))   # 3 x 20 = 60 > 5
    def test_while_still_learning_there_is_no_threshold_to_draw(self):
        with mock.patch.object(app, "ALERT_ON", {"spike"}), mock.patch.object(app, "SERVED", filled(60, minutes=20, upto=M - 1)):
            a = self.get("/api/request-rate")[1]["alert"]; self.assertEqual((a["usual"], a["threshold"]), (None, None))
    def test_status_lists_the_rule_and_its_limits(self):
        with mock.patch.object(app, "ALERT_ON", {"sync", "spike"}):
            st = app.alert_status(); self.assertIn("spike", st["monitoring"]); self.assertEqual(st["limits"]["spike_factor"], 3.0); self.assertNotIn("spike_min_rps", st["limits"])       # (the floor is in /api/request-rate, which the page reads)
        self.assertNotIn("spike", app.alert_status()["monitoring"])

class Tick(unittest.TestCase):
    """The real alert loop, end to end: counter -> summary -> rule -> state machine -> message."""
    def setUp(self):
        self.sent, self.sv = [], filled(60, minutes=300, upto=M - 6)
        mock.patch.object(app, "SERVED", self.sv).start(); mock.patch.object(app, "DEMO", False).start(); mock.patch.object(app, "ALERT_ON", {"spike"}).start()
        mock.patch.object(app, "ALERT_SPIKE_FACTOR", 3.0).start(); mock.patch.object(app, "ALERT_SPIKE_MIN_RPS", 5.0).start(); mock.patch.object(app, "log").start()
        self.clock = [T]; mock.patch.object(app, "ALERTS", alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, now=lambda: self.clock[0])).start()
        mock.patch.dict(app.state, {"chrony": {"tracking": {"offset": 0.0}, "sources": []}, "error": None}).start()
    def tearDown(self): mock.patch.stopall()
    def test_a_surge_raises_the_alert_and_the_end_of_it_clears_it(self):
        for m in range(M - 5, M): self.sv.add(ntp=3000, drops=300, now=m * 60 + 5)               # 50 req/s for five minutes, against a usual 1
        app.alert_tick(); self.assertEqual(len(self.sent), 1); self.assertIn("NTP request spike", self.sent[0]); self.assertIn("50.0×", self.sent[0])
        self.assertEqual([a["key"] for a in app.ALERTS.active()], ["spike"])
        app.alert_tick(); self.assertEqual(len(self.sent), 1)                                      # next tick: same alert, nothing new
        self.clock[0] += 300; self.sv.now = lambda: self.clock[0]                                  # five quiet minutes later
        app.alert_tick(); self.assertEqual(len(self.sent), 2); self.assertIn("back to normal", self.sent[1]); self.assertEqual(app.ALERTS.active(), [])
    def test_normal_traffic_sends_nothing(self): app.alert_tick(); self.assertEqual(self.sent, [])
    def test_the_events_panel_records_it_and_the_clock_chart_does_not_mark_it(self):
        import events
        log = events.EventLog(None, now=lambda: self.clock[0])
        with mock.patch.object(app, "EVENTS", log), mock.patch.object(app, "ALERTS", alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, now=lambda: self.clock[0], report=app.record)):
            for m in range(M - 5, M): self.sv.add(ntp=3000, now=m * 60 + 5)
            app.alert_tick(); self.clock[0] += 300; self.sv.now = lambda: self.clock[0]; app.alert_tick()
            rows = [(e["kind"], e["level"], e["title"]) for e in log.query(10)]
        self.assertIn(("spike", "error", "NTP request spike"), rows); self.assertIn(("spike", "ok", "NTP request rate back to normal"), rows)
        chart_kinds = re.search(r"const CHART_KINDS=new Set\(\[(.*?)\]\)", HTML).group(1); self.assertNotIn("spike", chart_kinds)   # it is not a clock problem: no marker on the offset chart

class Demo(unittest.TestCase):
    def test_the_demo_has_a_visible_spike_and_a_smooth_week(self):
        sv = Served(None, now=lambda: T); demodata.seed_demo_served(sv, now=T)
        six = [p[1] for p in sv.rate_series(6 * 3600, now=T)["points"]]; self.assertGreater(max(six), 3 * sorted(six)[len(six) // 2])
        week = [p[1] for p in sv.rate_series(7 * 86400, now=T)["points"]]; self.assertTrue(all(p > 0 for p in week))

@unittest.skipUnless(shutil.which("node"), "node is not installed: the page's rate-chart helpers are not run")
class Page(unittest.TestCase):
    code = "\n".join(re.search(p, HTML, re.S).group(0) for p in (r"function niceTicks\(.*?\n  return\{step,ticks\}\}\n", r"function fmtRate\(v\)\{.*?\n", r"function rateTickLabel\(.*?\n  const dec=.*?\n"))
    def js(self, expr):
        out = subprocess.run(["node", "-e", self.code + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, timeout=30); self.assertEqual(out.returncode, 0, out.stderr); return json.loads(out.stdout)
    def test_rates_are_short_and_never_show_a_misleading_zero(self):
        got = self.js("[0,0.004,0.5,5,48.23].map(fmtRate)")
        self.assertEqual(got, ["0", "<0.01", "0.50", "5.00", "48.2"]); self.assertEqual(re.sub(r"\D", "", self.js("fmtRate(1234.6)")), "1235")
    def test_ticks_are_round_and_start_at_zero(self):
        self.assertEqual(self.js("(()=>{const t=niceTicks(0,6.7);return t.ticks.map(v=>rateTickLabel(v,t.step))})()"), ["0", "2", "4", "6"])
        self.assertEqual(self.js("(()=>{const t=niceTicks(0,0.9);return t.ticks.map(v=>rateTickLabel(v,t.step))})()"), ["0", "0.2", "0.4", "0.6", "0.8"])
        self.assertEqual(self.js("(()=>{const t=niceTicks(0,26000);return t.ticks.map(v=>rateTickLabel(v,t.step))})()"), ["0", "5k", "10k", "15k", "20k", "25k"])
    def test_markup_range_memory_and_timers(self):
        for needle in ('id="rchart"', 'id="rSel"', 'id="rtip"', 'id="rNote"', "/api/request-rate?range=", "localStorage.getItem('rateRange')", "localStorage.setItem('rateRange',rRange)", "rTimer=setInterval(loadRate,30000)", "clearInterval(rTimer)"): self.assertIn(needle, HTML)
        for r in ("1h", "6h", "24h", "7d", "30d"): self.assertIn(f'data-r="{r}">{r}</button>', HTML.split('id="rSel"')[1][:600])
    def test_spikes_are_marked_and_nothing_else(self):
        code = HTML[HTML.index("const CHART_KINDS"):HTML.index("\n", HTML.index("const CHART_KINDS"))] + "\n" + HTML[HTML.index("const MARK_LEVEL"):HTML.index("function drawMark")] + re.search(r"const RATE_KINDS=.*?\n", HTML).group(0)
        ev = [dict(t=20, level="error", kind="spike"), dict(t=30, level="error", kind="sync"), dict(t=40, level="ok", kind="spike"), dict(t=500, level="ok", kind="spike")]
        out = subprocess.run(["node", "-e", code + f"\nconsole.log(JSON.stringify(chartMarkEvents({json.dumps(ev)},0,100,RATE_KINDS).map(e=>e.t)))"], capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(json.loads(out.stdout), [20, 40])
    def test_the_card_redraws_with_the_others_on_theme_and_resize(self): self.assertIn("function draw(){drawOffset();drawSrc();drawRate()}", HTML)
    def test_the_limit_is_not_drawn_when_it_would_flatten_the_data(self): self.assertIn("al.threshold<=Math.max(hi,0.01)*4", HTML)

if __name__ == "__main__": unittest.main()
