"""Alert tests (stdlib only): python3 -m unittest discover -s tests -v"""
import io, json, os, sys, tempfile, unittest, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts
from alerts import Alerts, Telegram, evaluate

TOKEN, CHAT = "123456:SECRET-token", "42"
ALL = {"sync", "gps", "falseticker"}

def src(name, state="+", offset=0.0): return dict(name=name, state=state, offset=offset)
def snap(sources=None, leap="Normal", refid="GPS", gps="ok", error=None, tracking=True):
    g = dict(connected=True, mode=3, used=8, seen=12, age=1, error=None) if gps == "ok" else gps
    ch = {"tracking": dict(leap=leap, refid=refid, offset=1e-6), "sources": sources if sources is not None else [src("GPS", "*"), src("pool", "+")]} if tracking else {}
    return dict(chrony=ch, gps=g, error=error)


class Conditions(unittest.TestCase):
    def conds(self, **kw):
        gps_expected = kw.pop("gps_expected", True); monitored = kw.pop("monitored", ALL)
        return evaluate(snap(**kw), monitored, gps_expected)
    def test_healthy_has_no_problems(self):
        c, info, ev = self.conds()
        self.assertEqual({k: v for k, v in c.items() if v}, {}); self.assertEqual(ev, ALL)
        self.assertIn("Reference GPS", info["sync"]); self.assertIn("8 of 12", info["gps"])
    def test_sync_reasons(self):
        self.assertIn("Not synchronised", self.conds(leap="Not synchronised")[0]["sync"])
        self.assertIn("no time source is selected", self.conds(sources=[src("a", "+"), src("b", "-")])[0]["sync"])
        self.assertIn("local clock", self.conds(refid="7F7F0101")[0]["sync"])
        both = self.conds(leap="Not synchronised", sources=[])[0]["sync"]; self.assertIn("Not synchronised", both); self.assertIn("no time source", both)
    def test_chrony_unreadable_is_a_sync_problem_and_nothing_else_is_judged(self):
        c, _, ev = self.conds(error="chronyc tracking failed: 506 Cannot talk to daemon")
        self.assertIn("506", c["sync"]); self.assertEqual(ev, {"sync"}); self.assertNotIn("gps", c)
    def test_no_data_yet_means_nothing_to_judge(self): self.assertIsNone(self.conds(tracking=False))
    def test_gps_problems(self):
        for g, text in ((dict(connected=False, error="Connection refused"), "not responding (Connection refused)"),
                        (dict(connected=False), "not responding"), (dict(connected=True, mode=3, error="boom", age=1), "connection lost (boom)"),
                        (dict(connected=True, mode=3, age=40.2), "no GPS updates for 40s"),
                        (dict(connected=True, mode=1, age=1, used=0, seen=5), "no fix (0 of 5 satellites used)"), (None, "not responding")):
            self.assertIn(text, self.conds(gps=g)[0]["gps"], text)
    def test_2d_fix_is_not_lost(self): self.assertIsNone(self.conds(gps=dict(connected=True, mode=2, age=1))[0]["gps"])
    def test_gps_ignored_when_not_expected_or_not_monitored(self):
        for kw in (dict(gps_expected=False), dict(monitored={"sync", "falseticker"})):
            c, _, ev = self.conds(gps=dict(connected=False), **kw); self.assertNotIn("gps", c); self.assertNotIn("gps", ev)
    def test_falsetickers_reported_per_source(self):
        c, _, _ = self.conds(sources=[src("GPS", "*"), src("time.bad.example", "x", 2.3), src("other", "x", -0.0004), src("fine", "+")])
        self.assertEqual(sorted(k for k in c if k.startswith("falseticker")), ["falseticker:other", "falseticker:time.bad.example"])
        self.assertIn("+2.30 s", c["falseticker:time.bad.example"])
    def test_too_variable_sources_are_not_falsetickers(self):
        self.assertEqual([k for k in self.conds(sources=[src("GPS", "*"), src("noisy", "~")])[0] if k.startswith("falseticker")], [])
    def test_categories_can_be_turned_off(self):
        c, _, ev = self.conds(monitored={"sync"}, sources=[src("a", "x")]); self.assertEqual(ev, {"sync"}); self.assertNotIn("falseticker:a", c)


class Clock:
    def __init__(self, t=1000.0): self.t = t
    def __call__(self): return self.t


class StateMachine(unittest.TestCase):
    def make(self, **kw):
        self.clock, self.sent = Clock(), []
        args = dict(after=60, recover_after=30, grace=0); args.update(kw)
        self.a = Alerts(send=self.sent.append, name="ntp-1", now=self.clock, **args)
    def at(self, dt, conds, info=None, evaluated=None): self.a.update(conds, info, evaluated, now=1000.0 + dt)
    def setUp(self): self.make()

    def test_announced_only_after_it_has_lasted(self):
        for dt in (0, 30, 59): self.at(dt, {"sync": "bad"})
        self.assertEqual(self.sent, [])
        self.at(60, {"sync": "bad"}); self.assertEqual(len(self.sent), 1); self.assertIn("🔴", self.sent[0]); self.assertIn("Time sync lost", self.sent[0])
        self.at(120, {"sync": "bad"}); self.at(600, {"sync": "bad"}); self.assertEqual(len(self.sent), 1)      # no spam while it lasts
    def test_short_blip_is_never_announced(self):
        self.at(0, {"sync": "bad"}); self.at(30, {"sync": None}); self.at(100, {"sync": None})
        self.assertEqual(self.sent, []); self.assertEqual(self.a.active(), []); self.assertEqual(self.a.keys, {})
    def test_recovery_message_after_it_stays_gone(self):
        self.at(0, {"sync": "bad"}); self.at(60, {"sync": "bad"})
        self.at(100, {"sync": None}, {"sync": "Reference GPS, offset +1.2 µs."}); self.at(129, {"sync": None}, {"sync": "x"})
        self.assertEqual(len(self.sent), 1)
        self.at(130, {"sync": None}, {"sync": "Reference GPS, offset +1.2 µs."})
        self.assertEqual(len(self.sent), 2); self.assertIn("🟢", self.sent[1]); self.assertIn("Time sync restored", self.sent[1])
        self.assertIn("Reference GPS", self.sent[1]); self.assertIn("Resolved after 2m 10s", self.sent[1]); self.assertEqual(self.a.active(), [])
    def test_flapping_does_not_produce_recovery_or_duplicates(self):
        self.at(0, {"sync": "bad"}); self.at(60, {"sync": "bad"})
        self.at(100, {"sync": None}); self.at(110, {"sync": "bad"}); self.at(125, {"sync": None}); self.at(140, {"sync": "bad"})
        self.assertEqual(len(self.sent), 1); self.assertEqual(len(self.a.active()), 1)
    def test_reminders(self):
        self.make(repeat=300); self.at(0, {"gps": "no fix"}); self.at(60, {"gps": "no fix"}); self.at(359, {"gps": "no fix"})
        self.assertEqual(len(self.sent), 1); self.at(360, {"gps": "no fix"})
        self.assertEqual(len(self.sent), 2); self.assertIn("Still: GPS fix lost", self.sent[1]); self.assertIn("Ongoing for 6m 0s", self.sent[1])
    def test_no_reminders_by_default(self):
        self.at(0, {"gps": "x"}); self.at(60, {"gps": "x"}); self.at(100000, {"gps": "x"}); self.assertEqual(len(self.sent), 1)
    def test_startup_grace_ignores_everything_then_debounce_starts(self):
        self.make(grace=600)
        for dt in (0, 100, 599): self.at(dt, {"sync": "bad"})
        self.assertEqual((self.sent, self.a.keys), ([], {}))
        self.at(600, {"sync": "bad"}); self.at(659, {"sync": "bad"}); self.assertEqual(self.sent, [])
        self.at(660, {"sync": "bad"}); self.assertEqual(len(self.sent), 1)
    def test_each_falseticker_is_independent(self):
        c = {"falseticker:a": "x", "falseticker:b": "y"}
        self.at(0, c); self.at(60, c); self.assertEqual(len(self.sent), 2)
        self.at(70, {"falseticker:b": "y"}); self.at(100, {"falseticker:b": "y"})
        self.assertEqual(len(self.sent), 3); self.assertIn("Source agrees again: a", self.sent[2]); self.assertEqual([x["key"] for x in self.a.active()], ["falseticker:b"])
    def test_categories_not_judged_this_time_are_left_alone(self):
        self.at(0, {"gps": "no fix"}); self.at(60, {"gps": "no fix"}); self.assertEqual(len(self.sent), 1)
        for dt in (100, 200, 400): self.at(dt, {"sync": None}, evaluated={"sync"})                  # e.g. chrony unreadable: GPS not judged
        self.assertEqual(len(self.sent), 1); self.assertEqual(len(self.a.active()), 1)
    def test_messages_escape_html_and_can_link_the_dashboard(self):
        self.make(url='http://ntp.lan:5433/?a=1&b="2"'); self.a.name = "<nas> & co"
        c = {"falseticker:<evil>&": 'x <b>y</b>'}; self.at(0, c); self.at(60, c); m = self.sent[0]
        self.assertIn("&lt;nas&gt; &amp; co", m); self.assertIn("Falseticker: &lt;evil&gt;&amp;", m); self.assertIn("x &lt;b&gt;y&lt;/b&gt;", m)
        self.assertIn('href="http://ntp.lan:5433/?a=1&amp;b=&quot;2&quot;"', m); self.assertNotIn("<evil>", m)

    def test_active_alerts_survive_a_restart_without_repeating_and_still_recover(self):
        store = os.path.join(tempfile.mkdtemp(), "active.json")
        self.make(store=store); self.at(0, {"sync": "bad"}); self.at(60, {"sync": "bad"}); self.assertEqual(len(self.sent), 1)
        self.make(store=store)                                               # new process, same store
        self.assertEqual([x["key"] for x in self.a.active()], ["sync"])
        self.at(0, {"sync": "bad"}); self.at(500, {"sync": "bad"}); self.assertEqual(self.sent, [])   # no duplicate "lost" message
        self.at(600, {"sync": None}); self.at(631, {"sync": None})
        self.assertEqual(len(self.sent), 1); self.assertIn("🟢", self.sent[0])                      # but the recovery is not lost
        self.make(store=store); self.assertEqual(self.a.active(), [])        # and it is forgotten
    def test_corrupt_or_unwritable_store_is_harmless(self):
        d = tempfile.mkdtemp(); bad = os.path.join(d, "x.json")
        for text in ("not json", "[1]", '{"sync": 5}', '{"sync": {"began": "x"}}'):
            with open(bad, "w") as fh: fh.write(text)
            self.make(store=bad); self.assertEqual(self.a.active(), [], text)
        logs = []; self.make(store="/nonexistent-dir/x.json", log=logs.append); self.at(0, {"sync": "bad"}); self.at(60, {"sync": "bad"})
        self.assertEqual(len(self.sent), 1); self.assertTrue(any("cannot save" in l for l in logs))


class Resp:
    def __init__(self, body): self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
    def read(self): return self.body
    def __enter__(self): return self
    def __exit__(self, *a): return False

def http_error(code, body):
    return urllib.error.HTTPError("https://api.telegram.org/x", code, "msg", {}, io.BytesIO(json.dumps(body).encode()))

class FakeNet:
    """Scripted urlopen: each call consumes the next item (a response body, or an exception to raise)."""
    def __init__(self, *script): self.script, self.requests = list(script), []
    def __call__(self, req, timeout=None):
        self.requests.append((req, timeout)); item = self.script.pop(0) if self.script else {"ok": True}
        if isinstance(item, Exception): raise item
        return Resp(item)

class TelegramTests(unittest.TestCase):
    def tg(self, *script, **kw):
        self.net, self.sleeps, self.logs, self.clock = FakeNet(*script), [], [], Clock(1000.0)
        def sleep(s): self.sleeps.append(s); self.clock.t += s
        return Telegram(TOKEN, CHAT, urlopen=self.net, sleep=sleep, log=self.logs.append, now=self.clock, **kw)

    def test_request_format(self):
        t = self.tg({"ok": True}); self.assertEqual(t.send_once("hello <b>x</b>"), (True, None, False, None))
        req, timeout = self.net.requests[0]; body = json.loads(req.data)
        self.assertEqual(req.full_url, f"https://api.telegram.org/bot{TOKEN}/sendMessage"); self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Content-type"), "application/json"); self.assertEqual(timeout, 10)
        self.assertEqual(body, {"chat_id": CHAT, "text": "hello <b>x</b>", "parse_mode": "HTML", "disable_web_page_preview": True})
    def test_custom_api_url(self):
        t = Telegram(TOKEN, CHAT, api="http://botapi.lan:8081/", urlopen=(n := FakeNet()), log=print); t.send_once("x")
        self.assertEqual(n.requests[0][0].full_url, f"http://botapi.lan:8081/bot{TOKEN}/sendMessage")
    def test_configured(self):
        self.assertTrue(Telegram("a", "b").configured)
        for tok, chat in (("", "1"), ("a", ""), (None, None)): self.assertFalse(Telegram(tok, chat).configured)
    def test_http_errors_classified_and_token_redacted(self):
        t = self.tg(http_error(401, {"ok": False, "description": f"Unauthorized {TOKEN}"}))
        ok, err, perm, _ = t.send_once("x"); self.assertEqual((ok, perm), (False, True)); self.assertNotIn(TOKEN, err); self.assertIn("401", err)
        for code in (400, 403, 404): self.assertTrue(self.tg(http_error(code, {})).send_once("x")[2], code)
        for code in (500, 502): self.assertFalse(self.tg(http_error(code, {})).send_once("x")[2], code)
        ok, err, perm, retry = self.tg(http_error(429, {"description": "Too Many Requests", "parameters": {"retry_after": 7}})).send_once("x")
        self.assertEqual((perm, retry), (False, 7))
    def test_network_errors_are_retryable_and_redacted(self):
        for exc in (urllib.error.URLError(f"failed for {TOKEN}"), OSError("boom"), TimeoutError("slow")):
            ok, err, perm, _ = self.tg(exc).send_once("x"); self.assertEqual((ok, perm), (False, False)); self.assertNotIn(TOKEN, err); self.assertIn("cannot reach Telegram", err)
    def test_ok_false_body(self):
        ok, err, perm, _ = self.tg({"ok": False, "error_code": 400, "description": "chat not found"}).send_once("x")
        self.assertEqual((ok, perm), (False, True)); self.assertIn("chat not found", err)
        self.assertFalse(self.tg(b"<html>not json</html>").send_once("x")[0])

    def test_retries_with_backoff_until_delivered(self):
        t = self.tg(http_error(500, {}), urllib.error.URLError("down"), {"ok": True})
        t.q.put(("msg", t.now())); self.assertTrue(t.deliver_next())
        self.assertEqual(self.sleeps, [5, 15]); self.assertEqual(len(self.net.requests), 3); self.assertIsNone(t.last_error); self.assertEqual(t.last_sent, self.clock.t)
    def test_permanent_failure_is_not_retried_but_is_recorded(self):
        t = self.tg(http_error(403, {"description": "bot was blocked by the user"}))
        t.q.put(("msg", t.now())); self.assertFalse(t.deliver_next())
        self.assertEqual((self.sleeps, len(self.net.requests)), ([], 1)); self.assertIn("blocked", t.last_error); self.assertTrue(any("dropping" in l for l in self.logs))
    def test_rate_limit_retry_after_is_honoured(self):
        t = self.tg(http_error(429, {"parameters": {"retry_after": 11}}), {"ok": True}); t.q.put(("m", t.now())); t.deliver_next(); self.assertEqual(self.sleeps, [11])
    def test_backoff_caps_and_gives_up_when_too_old(self):
        t = self.tg(*[urllib.error.URLError("down")] * 500); t.q.put(("m", t.now())); self.assertFalse(t.deliver_next())
        self.assertEqual(max(self.sleeps), 600); self.assertGreater(self.clock.t - 1000.0, Telegram.MAX_AGE)
    def test_same_error_is_logged_once(self):
        t = self.tg(*[urllib.error.URLError("down")] * 4, {"ok": True}); t.q.put(("m", t.now())); t.deliver_next()
        self.assertEqual(len([l for l in self.logs if "cannot reach" in l]), 1)
    def test_late_messages_say_when_they_really_happened(self):
        t = self.tg(urllib.error.URLError("down"), {"ok": True}); t.q.put(("🔴 sync lost", 1000.0 - 3600)); t.deliver_next()
        first, second = (json.loads(r.data)["text"] for r, _ in self.net.requests); self.assertIn("delayed", first); self.assertIn("happened at", second)
        t = self.tg({"ok": True}); t.q.put(("fresh", t.now())); t.deliver_next(); self.assertNotIn("delayed", json.loads(self.net.requests[0][0].data)["text"])
    def test_messages_are_delivered_in_order(self):
        t = self.tg(urllib.error.URLError("down"), {"ok": True}, {"ok": True})
        t.q.put(("first", t.now())); t.q.put(("second", t.now())); t.deliver_next(); t.deliver_next()
        self.assertEqual([json.loads(r.data)["text"][:6] for r, _ in self.net.requests][1:], ["first", "second"])
    def test_queue_overflow_drops_the_oldest(self):
        t = self.tg(queue_size=2); t.start = lambda: None
        for m in ("a", "b", "c"): t.enqueue(m)
        self.assertEqual([t.q.get_nowait()[0], t.q.get_nowait()[0]], ["b", "c"])
    def test_send_test_reports_and_records(self):
        t = self.tg({"ok": True}); self.assertEqual(t.send_test("x"), {"ok": True, "error": None}); self.assertEqual(t.last_sent, self.clock.t)
        t = self.tg(http_error(401, {"description": "Unauthorized"})); r = t.send_test("x"); self.assertFalse(r["ok"]); self.assertIn("401", r["error"]); self.assertEqual(t.last_error, r["error"])
    def test_worker_thread_delivers(self):
        t = self.tg({"ok": True}); t.enqueue("hi")
        for _ in range(100):
            if self.net.requests: break
            __import__("time").sleep(0.02)
        self.assertEqual(len(self.net.requests), 1)

class Helpers(unittest.TestCase):
    def test_secret_from_env_or_file(self):
        d = tempfile.mkdtemp(); f = os.path.join(d, "tok")
        with open(f, "w") as fh: fh.write("  from-file\n")
        old = {k: os.environ.pop(k, None) for k in ("X_TEST", "X_TEST_FILE")}
        try:
            self.assertEqual(alerts.secret("X_TEST", "dflt"), "dflt")
            os.environ["X_TEST_FILE"] = f; self.assertEqual(alerts.secret("X_TEST"), "from-file")
            os.environ["X_TEST"] = " from-env "; self.assertEqual(alerts.secret("X_TEST"), "from-env")        # env wins
            del os.environ["X_TEST"]; os.environ["X_TEST_FILE"] = "/nonexistent"; self.assertEqual(alerts.secret("X_TEST", "d"), "d")
        finally:
            for k, v in old.items():
                os.environ.pop(k, None)
                if v is not None: os.environ[k] = v
    def test_formatting(self):
        self.assertEqual([alerts.fmt_offset(x) for x in (2e-7, -3.2e-5, 0.0123, 2.5)], ["+200 ns", "-32.0 µs", "+12.30 ms", "+2.50 s"])
        self.assertEqual([alerts.fmt_dur(x) for x in (5, 130, 3725)], ["5s", "2m 10s", "1h 2m"])


if __name__ == "__main__": unittest.main()
