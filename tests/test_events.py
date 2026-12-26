"""Event log, diagnostic context in alerts, and the /api/events endpoint (stdlib only)."""
import http.client, json, os, sys, tempfile, threading, time, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts, app, events
import demodata


class Log(unittest.TestCase):
    def setUp(self): self.dir = tempfile.mkdtemp(); self.path = os.path.join(self.dir, "e.jsonl")
    def test_add_and_query_newest_first_with_increasing_ids(self):
        ev = events.EventLog(None, size=50)
        a = ev.add("error", "sync", "Lost", "why"); b = ev.add("ok", "sync", "Back")
        self.assertEqual((a["id"], b["id"], ev.rev), (1, 2, 2))
        self.assertEqual([e["title"] for e in ev.query()], ["Back", "Lost"])
        self.assertEqual([e["title"] for e in ev.query(levels={"error"})], ["Lost"]); self.assertEqual(len(ev.query(limit=1)), 1)
    def test_bounded(self):
        ev = events.EventLog(None, size=10)
        for i in range(25): ev.add("info", "x", f"e{i}")
        q = ev.query(); self.assertEqual(len(q), 10); self.assertEqual(q[0]["title"], "e24"); self.assertEqual(ev.rev, 25)
    def test_persists_and_ids_continue_after_restart(self):
        ev = events.EventLog(self.path, size=50); ev.add("error", "gpsd", "t", "d"); ev.add("ok", "gpsd", "u")
        ev2 = events.EventLog(self.path, size=50); self.assertEqual([e["title"] for e in ev2.query()], ["u", "t"])
        self.assertEqual(ev2.add("info", "x", "n")["id"], 3)
    def test_corrupt_lines_are_skipped_and_file_is_compacted(self):
        with open(self.path, "w") as f:
            f.write("garbage\n" + json.dumps({"id": 1, "t": 1.0, "level": "bogus", "title": "x"}) + "\n")
            for i in range(2, 40): f.write(json.dumps({"id": i, "t": float(i), "level": "info", "kind": "k", "title": f"e{i}", "detail": ""}) + "\n")
        ev = events.EventLog(self.path, size=10); self.assertEqual(len(ev.query()), 10); self.assertEqual(ev.rev, 39)
        with open(self.path) as f: self.assertEqual(len(f.readlines()), 10)
    def test_unwritable_path_never_raises(self):
        ev = events.EventLog("/nonexistent-dir/x/e.jsonl", size=10, log=lambda *a: None); self.assertEqual(ev.add("error", "x", "t")["title"], "t")
    def test_bad_level_and_long_text_are_normalised(self):
        e = events.EventLog(None).add("weird", "k" * 99, "t" * 999, "d" * 9999)
        self.assertEqual(e["level"], "info"); self.assertLessEqual(len(e["title"]), 160); self.assertLessEqual(len(e["detail"]), 3000)


SRC = lambda **k: {**dict(mode="^", state="+", name="1.2.3.4", display="time.example", ip="1.2.3.4", stratum=2, poll=6, reach="377", lastrx=12, offset=0.0012), **k}
TRK = dict(refid="GPS", ref_display="GPS", stratum=1, leap="Normal", last_offset=1e-6, rms=2e-6, root_delay=1e-3, root_disp=2e-3, offset=1e-6)


class Clear(unittest.TestCase):
    def test_clear_empties_memory_and_disk_and_keeps_counting_ids(self):
        path = os.path.join(tempfile.mkdtemp(), "e.jsonl"); ev = events.EventLog(path, size=50)
        for i in range(4): ev.add("error", "x", f"e{i}")
        rev = ev.rev; self.assertEqual(ev.clear(), 4)
        self.assertEqual(ev.query(), []); self.assertGreater(ev.rev, rev)                    # rev moves, so open dashboards reload
        with open(path) as f: self.assertEqual(f.read(), "")
        self.assertEqual(ev.add("info", "x", "after")["id"], ev.rev); self.assertEqual(events.EventLog(path, size=50).query()[0]["title"], "after")
        self.assertEqual(len(events.EventLog(path, size=50).query()), 1)                      # and nothing old comes back after a restart
    def test_clear_when_already_empty(self): self.assertEqual(events.EventLog(None).clear(), 0)
    def test_clear_that_cannot_reach_the_disk_fails_loudly_and_changes_nothing(self):
        path = os.path.join(tempfile.mkdtemp(), "e.jsonl"); ev = events.EventLog(path, size=50, log=lambda *a: None); ev.add("error", "x", "keep me"); rev = ev.rev
        with mock.patch("os.replace", side_effect=OSError("read-only file system")):
            with self.assertRaises(OSError): ev.clear()
        self.assertEqual([e["title"] for e in ev.query()], ["keep me"]); self.assertEqual(ev.rev, rev)


class ClearEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        mock.patch.object(app, "log").start(); self.ev = events.EventLog(None); mock.patch.object(app, "EVENTS", self.ev).start(); app._auth_reset()
        for t in ("a", "b", "c"): self.ev.add("error", "sync", t)
    def tearDown(self): mock.patch.stopall(); app._auth_reset()
    def post(self, pw=None):
        from urllib.parse import quote
        h = {"Content-Type": "application/json"}
        if pw is not None: h["X-Edit-Password"] = quote(pw)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("POST", "/api/events/clear", body="{}", headers=h)
        r = c.getresponse(); d = json.loads(r.read()); c.close(); return r.status, d
    def test_clears_and_leaves_a_trace(self):
        st, d = self.post(); self.assertEqual((st, d["cleared"]), (200, 3))
        left = self.ev.query(); self.assertEqual([(e["level"], e["title"]) for e in left], [("info", "Event log cleared")]); self.assertIn("3 events removed", left[0]["detail"])
    def test_needs_the_password_when_one_is_set_and_changes_nothing_without_it(self):
        with mock.patch.object(app, "EDIT_PASSWORD", "pw"):
            self.assertEqual(self.post()[0], 401); self.assertEqual(self.post("wrong")[0], 401); self.assertEqual(len(self.ev.query()), 3)
            st, d = self.post("pw"); self.assertEqual((st, d["cleared"]), (200, 3))
    def test_disk_failure_is_a_500_not_a_silent_success(self):
        with mock.patch.object(self.ev, "clear", side_effect=OSError("disk full")):
            st, d = self.post(); self.assertEqual(st, 500); self.assertIn("could not save", d["error"])
    def test_other_methods_and_csrf(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("POST", "/api/events/clear", body="{}", headers={"Content-Type": "text/plain"})
        self.assertEqual(c.getresponse().status, 415); self.assertEqual(len(self.ev.query()), 3)


class Describe(unittest.TestCase):
    def test_sync_lists_reference_and_every_source(self):
        snap = dict(chrony=dict(tracking={**TRK, "leap": "Not synchronised"}, sources=[SRC(), SRC(state="?", reach="0", lastrx=None, name="9.9.9.9", display="gone", ip="9.9.9.9")]))
        txt = "\n".join(alerts.describe(snap, "sync"))
        self.assertIn("Reference: GPS (stratum 1), leap status: Not synchronised", txt); self.assertIn("1 of 2 source(s) answering", txt)
        self.assertIn("gone (9.9.9.9): unreachable, stratum 2, reach 0, never replied", txt); self.assertIn("time.example (1.2.3.4): combined", txt)
    def test_sync_when_chrony_unreadable_says_for_how_long(self):
        txt = "\n".join(alerts.describe(dict(error="boom", updated=900.0, error_since=950.0), "sync", now=1000.0))
        self.assertIn("Last successful chrony read: 1m 40s ago", txt); self.assertIn("unreadable for 50s", txt)
    def test_gps_details(self):
        g = dict(connected=True, mode=1, used=0, seen=9, hdop=9.9, pdop=None, age=3, receiver=dict(driver="u-blox", path="/dev/ttyACM0", bps=9600))
        txt = "\n".join(alerts.describe(dict(gps=g, chrony=dict(tracking=TRK, sources=[SRC(name="GPS", display="GPS", ip=None, state="?", reach="0", lastrx=None)])), "gps"))
        self.assertIn("Fix: none, 0 of 9 satellites used", txt); self.assertIn("HDOP 9.9", txt); self.assertIn("u-blox /dev/ttyACM0 @9600 bps", txt)
        self.assertIn("chrony sees it as: GPS: unreachable", txt)
    def test_gps_disconnected(self):
        self.assertIn("gpsd has not delivered any data: refused", "\n".join(alerts.describe(dict(gps=dict(connected=False, error="refused")), "gps")))
    def test_falseticker_names_the_source_and_who_agrees(self):
        snap = dict(chrony=dict(tracking=TRK, sources=[SRC(), SRC(state="x", name="5.6.7.8", display="bad.example", ip="5.6.7.8", offset=0.2)]))
        txt = "\n".join(alerts.describe(snap, "falseticker:bad.example (5.6.7.8)"))
        self.assertIn("bad.example (5.6.7.8): falseticker", txt); self.assertIn("offset +200.00 ms", txt); self.assertIn("Agreeing sources: time.example (1.2.3.4) +1.20 ms", txt)
    def test_never_raises(self):
        self.assertEqual(alerts.describe(None, "sync"), []); self.assertEqual(alerts.describe(dict(chrony=dict(sources=[dict()])), "falseticker:x"), [])


class Notifications(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "UTC0"; time.tzset(); self.addCleanup(lambda: (os.environ.pop("TZ", None), time.tzset()))     # Telegram's clock times are in the container's zone
        self.sent, self.ev, self.t = [], [], [1000.0]
        self.a = alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, now=lambda: self.t[0], report=lambda *x: self.ev.append(x))
    def test_message_carries_since_time_and_diagnostics_and_the_event_gets_the_same(self):
        self.a.update({"sync": "no time source is selected"}, context={"sync": ["Reference: none", "• a: unreachable"]}, now=1000.0)
        msg = self.sent[0]; self.assertIn("Time sync lost", msg); self.assertIn("no time source is selected", msg)
        self.assertIn("Since 00:16:40 UTC.", msg); self.assertIn("· Reference: none", msg); self.assertIn("• a: unreachable", msg)
        lvl, kind, title, detail, key = self.ev[0]; self.assertEqual((lvl, kind, title, key), ("error", "sync", "Time sync lost", "sync"))
        self.assertIn("Reference: none", detail); self.assertIn("Since 1970-01-01T00:16:40Z.", detail)            # the event log keeps an unambiguous UTC time; the page shows it locally
    def test_recovery_is_reported_with_duration(self):
        self.a.update({"sync": "x"}, now=1000.0); self.a.update({"sync": None}, info={"sync": "Reference GPS."}, evaluated={"sync"}, now=1075.0)
        self.assertEqual([e[:3] for e in self.ev], [("error", "sync", "Time sync lost"), ("ok", "sync", "Time sync restored")]); self.assertIn("Resolved after 1m 15s", self.ev[1][3])
    def test_context_is_html_escaped(self):
        self.a.update({"sync": "x"}, context={"sync": ["<b>&"]}, now=1000.0); self.assertIn("&lt;b&gt;&amp;", self.sent[0])
    def test_update_still_works_without_context_or_report(self):
        a = alerts.Alerts(send=self.sent.append, name="n", after=0, grace=0); a.update({"sync": "x"}); self.assertEqual(len(self.sent), 1)


class TelegramReports(unittest.TestCase):
    def make(self, results):
        self.ev = []; it = iter(results)
        t = alerts.Telegram("TOK", "1", sleep=lambda s: None, log=lambda *a: None, report=lambda *x: self.ev.append(x))
        t.send_once = lambda text: next(it); return t
    def test_failure_then_recovery(self):
        t = self.make([(False, "cannot reach Telegram: down", False, None), (True, None, False, None)])
        t.q.put(("🔴 <b>ntp-1</b> · Time sync lost\nwhy", t.now())); t.deliver_next(block=False)
        self.assertEqual([(e[0], e[2]) for e in self.ev], [("warn", "Telegram delivery failing"), ("ok", "Telegram delivery recovered")])
        self.assertIn("Will keep retrying", self.ev[0][3]); self.assertIn("ntp-1 · Time sync lost", self.ev[0][3])
    def test_permanent_failure_drops_and_reports(self):
        t = self.make([(False, "Telegram HTTP 401: Unauthorized", True, None)])
        t.q.put(("hello", t.now())); self.assertFalse(t.deliver_next(block=False))
        self.assertEqual([e[2] for e in self.ev], ["Telegram delivery failing", "Notification dropped"]); self.assertIn("Not retrying", self.ev[0][3])
    def test_failed_test_message_is_reported(self):
        t = self.make([(False, "Telegram HTTP 400: chat not found", True, None)]); t.send_test("x")
        self.assertEqual(self.ev[0][:3], ("warn", "telegram", "Telegram test message failed"))


class Endpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        mock.patch.object(app, "log").start(); self.ev = events.EventLog(None); mock.patch.object(app, "EVENTS", self.ev).start()
        self.ev.add("error", "sync", "Lost", "d1"); self.ev.add("ok", "sync", "Back", "d2"); self.ev.add("warn", "gpsd", "Slow", "d3")
    def tearDown(self): mock.patch.stopall()
    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", path); r = c.getresponse(); d = r.read(); c.close(); return r.status, json.loads(d)
    def test_lists_newest_first_with_rev_and_active(self):
        st, d = self.get("/api/events"); self.assertEqual(st, 200); self.assertEqual(d["rev"], 3)
        self.assertEqual([e["title"] for e in d["events"]], ["Slow", "Back", "Lost"]); self.assertIsInstance(d["active"], list)
    def test_filters_and_limit_and_bad_input(self):
        self.assertEqual([e["title"] for e in self.get("/api/events?level=error,warn")[1]["events"]], ["Slow", "Lost"])
        self.assertEqual(len(self.get("/api/events?limit=1")[1]["events"]), 1); self.assertEqual(len(self.get("/api/events?limit=abc&level=nope")[1]["events"]), 3)
    def test_status_carries_the_counter_and_active_count(self):
        d = self.get("/api/status")[1]; self.assertEqual(d["events_rev"], 3); self.assertIn("problems", d)
    def test_reading_events_needs_no_password(self):
        with mock.patch.object(app, "EDIT_PASSWORD", "pw"): self.assertEqual(self.get("/api/events")[0], 200)


class Wiring(unittest.TestCase):
    def test_chrony_errors_and_recovery_are_recorded_once(self):
        ev = events.EventLog(None); old = dict(app.state)
        try:
            with mock.patch.object(app, "EVENTS", ev), mock.patch.object(app, "log"), mock.patch.object(app, "CHRONYC_MISSING", False):
                with mock.patch.object(app, "read_chrony", side_effect=RuntimeError("chronyc: socket gone")):
                    app.state.update(error=None, error_since=None); app.poll_once(); app.poll_once()
                self.assertEqual([(e["level"], e["title"]) for e in ev.query()], [("error", "Cannot read chrony status")]); self.assertIn("socket gone", ev.query()[0]["detail"])
                good = dict(tracking=dict(refid="GPS", offset=0.0, freq_ppm=0.0), sources=[], warnings=["chronyc sources: bad row"])
                with mock.patch.object(app, "read_chrony", return_value=good), mock.patch.object(app, "gps_snapshot", return_value={}), mock.patch.object(app.HISTORY, "add"):
                    app.poll_once(); app.poll_once()
                self.assertEqual([e["title"] for e in ev.query()], ["chrony output could not be fully read", "chrony status readable again", "Cannot read chrony status"])
        finally: app.state.clear(); app.state.update(old); app._seen_warns = set()
    def test_demo_events_seed(self):
        ev = events.EventLog(None); demodata.seed_demo_events(ev, now=100000.0); q = ev.query(); self.assertEqual(len(q), 8); self.assertTrue(all(e["t"] < 100000.0 for e in q))
        self.assertEqual({e["level"] for e in q}, {"error", "ok", "warn"})
        flap = [e for e in q if e.get("flap")]; self.assertEqual(len(flap), 1); self.assertEqual(flap[0]["count"], 7); self.assertIn("flapped 7 times", flap[0]["title"])   # the demo shows the folding
