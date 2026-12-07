"""App-side alert wiring: status field, evaluation hook, test endpoint (stdlib only)."""
import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts, app

TOKEN = "987654:VERY-SECRET"

class Base(unittest.TestCase):
    def setUp(self):
        mock.patch.object(app, "DEMO", False).start(); mock.patch.object(app, "log").start()
        mock.patch.object(app.TELEGRAM, "token", TOKEN).start(); mock.patch.object(app.TELEGRAM, "chat_id", "42").start()
        mock.patch.object(app, "ALERT_NAME", "ntp-1").start(); mock.patch.object(app, "GPS_EXPECTED", True).start(); mock.patch.object(app, "ALERT_ON", {"sync", "gps", "falseticker"}).start()
        self.sent = []
        a = alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, store=None)
        mock.patch.object(app, "ALERTS", a).start(); app._last_test[0] = 0.0
        self.set_state()
    def tearDown(self): mock.patch.stopall()
    def set_state(self, leap="Normal", sources=None, gps=None, error=None):
        app.state.update(chrony=dict(tracking=dict(leap=leap, refid="GPS", offset=1e-6),
                                     sources=sources if sources is not None else [dict(name="GPS", state="*", offset=0.0)]),
                         gps=gps if gps is not None else dict(connected=True, mode=3, used=8, seen=12, age=1, error=None), error=error)

class Tick(Base):
    def test_lost_sync_then_recovery_flow_through_the_hook(self):
        app.alert_tick(); self.assertEqual(self.sent, [])
        self.set_state(leap="Not synchronised"); app.alert_tick()
        self.assertEqual(len(self.sent), 1); self.assertIn("Time sync lost", self.sent[0])
        app.alert_tick(); self.assertEqual(len(self.sent), 1)
        self.set_state(); app.alert_tick(); self.assertEqual(len(self.sent), 2); self.assertIn("Time sync restored", self.sent[1])
    def test_all_three_kinds(self):
        self.set_state(sources=[dict(name="GPS", state="*", offset=0), dict(name="bad.example", state="x", offset=3.0)],
                       gps=dict(connected=True, mode=1, used=0, seen=3, age=1, error=None)); app.alert_tick()
        text = "\n".join(self.sent); self.assertIn("GPS fix lost", text); self.assertIn("Falseticker: bad.example", text); self.assertEqual(len(self.sent), 2)
    def test_chrony_error_alerts_once_and_does_not_fake_recoveries(self):
        self.set_state(gps=dict(connected=True, mode=1, used=0, seen=3, age=1, error=None)); app.alert_tick()
        self.assertEqual(len(self.sent), 1)                                          # GPS fix lost
        self.set_state(error="chronyc tracking failed: 506 Cannot talk to daemon", gps=dict(connected=True, mode=1, used=0, seen=3, age=1, error=None))
        app.alert_tick(); app.alert_tick()
        self.assertEqual(len(self.sent), 2); self.assertIn("Time sync lost", self.sent[1]); self.assertIn("506", self.sent[1])
    def test_nothing_happens_in_demo(self):
        self.set_state(leap="Not synchronised")
        with mock.patch.object(app, "DEMO", True): app.alert_tick()
        self.assertEqual(self.sent, [])
    def test_without_telegram_nothing_is_queued_but_problems_still_reach_the_event_log(self):
        a = alerts.Alerts(send=app._alert_send, name="ntp-1", after=0, recover_after=0, grace=0, store=None, report=app.record)
        mock.patch.object(app, "ALERTS", a).start(); ev = app.events.EventLog(None); mock.patch.object(app, "EVENTS", ev).start()
        self.set_state(leap="Not synchronised")
        with mock.patch.object(app.TELEGRAM, "token", ""), mock.patch.object(app.TELEGRAM, "enqueue") as enq: app.alert_tick()
        enq.assert_not_called()
        got = ev.query(); self.assertEqual([(e["level"], e["kind"], e["title"]) for e in got], [("error", "sync", "Time sync lost")])
        self.assertIn("Not synchronised", got[0]["detail"])
    def test_evaluation_errors_never_escape(self):
        with mock.patch.object(alerts, "evaluate", side_effect=RuntimeError("bug")): app.alert_tick()
        app.log.assert_called()
    def test_gps_alerts_off_when_no_gps_expected(self):
        with mock.patch.object(app, "GPS_EXPECTED", False): self.set_state(gps=dict(connected=False, error="x")); app.alert_tick()
        self.assertEqual(self.sent, [])

class Status(Base):
    def test_status_shape_and_no_secrets(self):
        s = app.alert_status(); self.assertTrue(s["configured"]); self.assertEqual(s["monitoring"], ["sync", "gps", "falseticker"])
        self.set_state(leap="Not synchronised"); app.alert_tick(); s = app.alert_status()
        self.assertEqual([a["key"] for a in s["active"]], ["sync"]); self.assertIn("Not synchronised", s["active"][0]["detail"])
        blob = json.dumps(s); self.assertNotIn(TOKEN, blob); self.assertNotIn("42", s)   # neither token nor chat id is exposed
    def test_unconfigured_status(self):
        with mock.patch.object(app.TELEGRAM, "token", ""):
            s = app.alert_status(); self.assertEqual((s["configured"], s["active"], s["grace_left"]), (False, [], 0))
    def test_gps_not_listed_when_not_expected(self):
        with mock.patch.object(app, "GPS_EXPECTED", False): self.assertEqual(app.alert_status()["monitoring"], ["sync", "falseticker"])
    def test_env_helpers(self):
        with mock.patch.dict(os.environ, {"X_NUM": "0", "X_BAD": "abc"}):
            self.assertEqual(app._env_num("X_NUM", 5, 0), 0); self.assertEqual(app._env_num("X_NUM", 5), 1); self.assertEqual(app._env_num("X_BAD", 7, 0), 7)

class Http(Base):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=None if body is None else (body if isinstance(body, str) else json.dumps(body)), headers={"Content-Type": "application/json", **(headers or {})})
        r = c.getresponse(); data = r.read(); c.close()
        try: return r.status, json.loads(data)
        except ValueError: return r.status, data
    def test_status_endpoint_carries_alerts_without_secrets(self):
        st, d = self.call("GET", "/api/status"); self.assertEqual(st, 200); self.assertTrue(d["alerts"]["configured"])
        self.assertNotIn(TOKEN, json.dumps(d))
    def test_test_endpoint_sends_a_message(self):
        with mock.patch.object(app.TELEGRAM, "send_once", return_value=(True, None, False, None)) as so:
            st, out = self.call("POST", "/api/alerts/test", {})
        self.assertEqual((st, out), (200, {"ok": True, "error": None})); text = so.call_args[0][0]
        self.assertIn("test alert", text); self.assertIn("ntp-1", text)
    def test_test_endpoint_reports_telegram_failure_without_leaking_the_token(self):
        with mock.patch.object(app.TELEGRAM, "send_once", return_value=(False, app.TELEGRAM.redact(f"Telegram HTTP 401: Unauthorized {TOKEN}"), True, None)):
            st, out = self.call("POST", "/api/alerts/test", {})
        self.assertEqual(st, 200); self.assertFalse(out["ok"]); self.assertIn("401", out["error"]); self.assertNotIn(TOKEN, json.dumps(out))
    def test_test_endpoint_unconfigured(self):
        with mock.patch.object(app.TELEGRAM, "token", ""): st, out = self.call("POST", "/api/alerts/test", {})
        self.assertEqual(st, 400); self.assertIn("TELEGRAM_BOT_TOKEN", out["error"])
    def test_test_endpoint_is_rate_limited(self):
        with mock.patch.object(app.TELEGRAM, "send_once", return_value=(True, None, False, None)) as so:
            self.assertEqual(self.call("POST", "/api/alerts/test", {})[0], 200); self.assertEqual(self.call("POST", "/api/alerts/test", {})[0], 429)
        self.assertEqual(so.call_count, 1)
    def test_csrf_protection(self):
        with mock.patch.object(app.TELEGRAM, "send_once", return_value=(True, None, False, None)) as so:
            self.assertEqual(self.call("POST", "/api/alerts/test", {}, {"Origin": "http://evil.example"})[0], 403)
            self.assertEqual(self.call("POST", "/api/alerts/test", {}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
            self.assertEqual(self.call("POST", "/api/alerts/test", "{}", {"Content-Type": "text/plain"})[0], 415)
        so.assert_not_called()

if __name__ == "__main__": unittest.main()
