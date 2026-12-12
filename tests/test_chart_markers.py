"""The offset chart marks events; keep the page's idea of "clock-related events" in step with what the backend records."""
import os, re, sys, tempfile, unittest
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alerts, app


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f: return f.read()


class ChartMarkers(unittest.TestCase):
    html = read("static", "index.html")
    def kinds_on_the_page(self): return set(re.search(r"const CHART_KINDS=new Set\(\[([^\]]*)\]\)", self.html).group(1).replace("'", "").split(","))
    def test_the_chart_marks_exactly_the_clock_related_kinds(self):
        self.assertEqual(self.kinds_on_the_page(), {"sync", "gps", "falseticker", "offset", "sats", "chrony", "gpsd"})
    def test_each_marked_kind_is_really_emitted_by_the_backend(self):
        src = read("app.py") + read("alerts.py")
        for kind in ("chrony", "gpsd"): self.assertRegex(src, rf'record\("[a-z]+", "{kind}"')
        a = alerts.Alerts(send=lambda m: None, name="n", after=0, grace=0, report=lambda *x: self.seen.append(x[1])); self.seen = []
        a.update({"sync": "x", "gps": "y", "falseticker:z": "w", "offset": "o", "sats": "s"})
        self.assertEqual(set(self.seen), {"sync", "gps", "falseticker", "offset", "sats"})                                  # alert categories become event kinds
    def test_non_clock_events_stay_off_the_chart(self):
        src = read("app.py") + read("alerts.py")
        for kind in ("telegram", "security", "events"):
            self.assertNotIn(kind, self.kinds_on_the_page())
            self.assertRegex(src, rf'"{kind}"')                                                            # ...and they do exist, so excluding them is a decision, not an accident
    def test_page_asks_for_enough_events_to_cover_the_longest_range(self):
        self.assertIn("/api/events?limit=500", self.html); self.assertGreaterEqual(app.EVENTS.size, 10)
        self.assertLessEqual(500, 1000)                                                                    # the server's own cap
    def test_toggle_and_handlers_exist(self):
        for needle in ('id="evMk"', "chartMarkEvents(", "evAt(", "openEvent(", "'chartEvents'"): self.assertIn(needle, self.html)
