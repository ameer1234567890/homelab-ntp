"""Times: event text carries ISO UTC and the page shows it locally; Telegram uses the container's zone (TZ), with the zone's name."""
import json, os, re, shutil, subprocess, sys, tempfile, time, unittest
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alerts, app, events
import demodata


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f: return f.read()


class Zone:
    """Run a block with the process in a given time zone (POSIX names like 'ABC-2' need no tz database)."""
    def __init__(self, tz): self.tz = tz
    def __enter__(self): self.old = os.environ.get("TZ"); os.environ["TZ"] = self.tz; time.tzset()
    def __exit__(self, *a):
        if self.old is None: os.environ.pop("TZ", None)
        else: os.environ["TZ"] = self.old
        time.tzset()


T = 1_797_066_728          # 2026-12-12T09:12:08Z
HAVE_ZONEINFO = os.path.exists("/usr/share/zoneinfo/Europe/Berlin")


class Formats(unittest.TestCase):
    def test_iso_utc_in_both_modules(self):
        for f in (events.iso_utc, alerts.iso_utc):
            self.assertEqual(f(0), "1970-01-01T00:00:00Z"); self.assertEqual(f(T), "2026-12-12T09:12:08Z")
            self.assertRegex(f(time.time()), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    def test_iso_utc_ignores_the_process_zone(self):
        with Zone("ABC-9"): self.assertEqual(events.iso_utc(T), "2026-12-12T09:12:08Z"); self.assertEqual(alerts.iso_utc(T), "2026-12-12T09:12:08Z")
    def test_clock_uses_the_container_zone_and_names_it(self):
        with Zone("ABC-2"): self.assertEqual(alerts.fmt_clock(T), "11:12:08 ABC")                 # UTC+2
        with Zone("UTC0"): self.assertEqual(alerts.fmt_clock(T), "09:12:08 UTC")
        with Zone("WST5"): self.assertEqual(alerts.fmt_clock(T), "04:12:08 WST")                   # UTC-5
    def test_without_tz_it_is_utc_and_says_so(self):
        with Zone("UTC0"): self.assertTrue(alerts.fmt_clock(T).endswith(" UTC"))
    @unittest.skipUnless(HAVE_ZONEINFO, "no tz database here")
    def test_real_zone_names_and_daylight_saving(self):
        with Zone("Europe/Berlin"):
            self.assertEqual(alerts.fmt_clock(T), "10:12:08 CET"); self.assertEqual(alerts.fmt_clock(1_782_000_000), "02:00:00 CEST")   # winter / summer
        with Zone("Asia/Kolkata"): self.assertEqual(alerts.fmt_clock(T), "14:42:08 IST")


class InTheMessages(unittest.TestCase):
    def setUp(self):
        self.sent, self.ev = [], []
        self.a = alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, now=lambda: T, report=lambda *x: self.ev.append(x))
    def test_telegram_gets_local_clock_time_and_the_event_log_gets_iso_utc_for_the_same_moment(self):
        with Zone("ABC-2"): self.a.update({"sync": "no source"}, now=T)
        self.assertIn("Since 11:12:08 ABC.", self.sent[0]); self.assertNotIn("UTC", self.sent[0])
        self.assertIn("Since 2026-12-12T09:12:08Z.", self.ev[0][3]); self.assertNotIn("ABC", self.ev[0][3])
    def test_the_event_text_never_carries_a_zone_name_that_the_page_could_not_convert(self):
        with Zone("ABC-2"): self.a.update({"sync": "x", "gps": "y"}, now=T)
        for e in self.ev: self.assertNotRegex(e[3], r"\d\d:\d\d:\d\d [A-Z]{2,5}\b")                    # (no "09:12:08 CET" style text in the log)
    def test_the_delayed_note_uses_the_same_local_clock(self):
        tg = alerts.Telegram("TOK", "1", sleep=lambda s: None, log=lambda *a: None, now=lambda: T + 600); bodies = []
        tg.send_once = lambda body: (bodies.append(body), (True, None, False, None))[1]
        tg.q.put(("hello", T))                                                                          # created 10 minutes before it can be sent
        with Zone("ABC-2"): tg.deliver_next(block=False)
        self.assertIn("(delayed, happened at 11:12:08 ABC)", bodies[0])
    def test_folded_rows_write_iso_utc(self):
        ev = events.EventLog(None)
        for i in range(3): ev.add("error", "k", "P", "d", t=T + i * 600, key="s"); ev.add("ok", "k", "R", "", t=T + i * 600 + 120, key="s")
        d = ev.query()[0]["detail"]
        self.assertIn(f"between {events.iso_utc(T)} and {events.iso_utc(T + 1320)}", d); self.assertIn(f"Recovered at {events.iso_utc(T + 1320)}", d); self.assertNotIn("UTC", d)
    def test_demo_events_use_iso_times_too(self):
        ev = events.EventLog(None); demodata.seed_demo_events(ev, now=T)
        text = "\n".join(e["detail"] for e in ev.query()); self.assertRegex(text, r"Since \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\."); self.assertNotIn(" UTC", text)
        self.assertNotIn("{events", text)                                                                # (an f-string that forgot its f)


@unittest.skipUnless(shutil.which("node"), "node is not installed: the page's conversion is not run")
class OnThePage(unittest.TestCase):
    """localTimes() is real page code; run it with Node in a known zone."""
    @classmethod
    def setUpClass(cls):
        h = read("static", "index.html") + "\n" + read("static", "app.js") + "\n" + read("static", "style.css")
        a, b = h.index("function when(t)"), h.index("function dur(s){") if "function dur(s){" in h else None
        cls.code = h[h.index("function when(t)"):h.index("\n", h.index("function when(t)"))] + "\n" + h[h.index("// Times written inside event text"):h.index("function localTimes") ] \
            + h[h.index("function localTimes"):h.index("\n", h.index(".replace(OLD_T"))]
    def js(self, expr, tz="Asia/Kolkata"):
        out = subprocess.run(["node", "-e", self.code + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True, env={**os.environ, "TZ": tz}).stdout
        return json.loads(out)
    def test_iso_times_become_local(self):
        out = self.js('localTimes("Since 2026-12-12T09:12:08Z.")')                                      # Kolkata is UTC+5:30
        self.assertRegex(out, r"^Since Dec 12, 0?2:42:08 PM\.$|^Since Dec 12, 14:42:08\.$"); self.assertNotIn("Z", out)
    def test_the_zone_follows_the_viewer(self):
        a = self.js('localTimes("2026-12-12T09:12:08Z")', "America/New_York"); b = self.js('localTimes("2026-12-12T09:12:08Z")', "Asia/Tokyo")
        self.assertRegex(a, r"Dec 12, 0?4:12:08 AM|Dec 12, 04:12:08"); self.assertRegex(b, r"Dec 12, 0?6:12:08 PM|Dec 12, 18:12:08"); self.assertNotEqual(a, b)
    def test_several_times_and_other_text_are_left_alone(self):
        out = self.js('localTimes("Flapped 14 times between 2026-12-12T09:00:00Z and 2026-12-12T09:30:00Z. Offset +1.20 ms, reach 377, 3 of 4 sources")')
        self.assertTrue(out.startswith("Flapped 14 times between Dec 12, ")); self.assertEqual(out.count("Dec 12"), 2); self.assertTrue(out.endswith("Offset +1.20 ms, reach 377, 3 of 4 sources"))
    def test_not_quite_a_timestamp_is_left_alone(self):
        for s in ("2026-12-12 09:12:08", "2026-12-12T09:12:08", "v2026-12-12T09:12:08Zx", "09:12 UTC"): self.assertEqual(self.js(f"localTimes({json.dumps(s)})"), s)
    def test_empty_and_missing_text(self): self.assertEqual(self.js("[localTimes(null), localTimes(undefined), localTimes('')]"), ["", "", ""])
    def test_events_saved_by_older_versions_are_placed_on_their_own_date(self):
        ref = 1_797_066_728 + 60                                                                       # fired a minute after "Since 09:12:08 UTC" on 2026-12-12
        out = self.js(f'localTimes("no source\\nSince 09:12:08 UTC.", {ref})')
        self.assertRegex(out, r"Since Dec 12, (0?2:42:08 PM|14:42:08)\.")
    def test_a_since_time_just_before_midnight_belongs_to_the_previous_day(self):
        ref = 1_797_120_000 + 30                                                                       # 2026-12-13T00:00:30Z; "Since 23:59:30" is the evening before
        out = self.js(f'localTimes("Since 23:59:30 UTC.", {ref})', "UTC")
        self.assertIn("Dec 12", out); self.assertNotIn("Dec 13", out)
    def test_old_style_time_without_a_reference_is_left_as_written(self): self.assertEqual(self.js('localTimes("Since 09:12:08 UTC.")'), "Since 09:12:08 UTC.")
    def test_the_page_shows_event_text_through_it_everywhere(self):
        h = read("static", "index.html") + "\n" + read("static", "app.js") + "\n" + read("static", "style.css")
        for needle in ("localTimes(e.detail,e.t)", "localTimes(a.detail,a.since)"): self.assertIn(needle, h)
        self.assertNotRegex(h, r"esc\(a\.detail\|\|''\)"); self.assertNotIn("+e.detail)}</pre>", h)     # nothing shows the raw detail any more


class Packaging(unittest.TestCase):
    def test_the_image_has_a_time_zone_database_so_TZ_works(self): self.assertRegex(read("Dockerfile"), r"apk add --no-cache[^\n]*\btzdata\b")
    def test_compose_and_readme_explain_TZ(self):
        self.assertIn("TZ=Europe/Berlin", read("docker-compose.yml")); self.assertIn("| `TZ` |", read("README.md"))
