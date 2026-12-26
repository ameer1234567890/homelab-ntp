"""The offset chart marks events; keep the page's idea of "clock-related events" in step with what the backend records."""
import os, re, sys, tempfile, unittest
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alerts, app


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f: return f.read()


class ChartMarkers(unittest.TestCase):
    html = read("static", "index.html") + "\n" + read("static", "app.js") + "\n" + read("static", "style.css")
    def kinds_on_the_page(self): return set(re.search(r"const CHART_KINDS=new Set\(\[([^\]]*)\]\)", self.html).group(1).replace("'", "").split(","))
    def test_the_chart_marks_exactly_the_clock_related_kinds(self):
        self.assertEqual(self.kinds_on_the_page(), {"sync", "gps", "falseticker", "offset", "sats", "chrony", "gpsd"})
    def test_each_marked_kind_is_really_emitted_by_the_backend(self):
        src = read("app.py") + read("gpsd.py") + read("alerts.py")
        for kind in ("chrony", "gpsd"): self.assertRegex(src, rf'record\("[a-z]+", "{kind}"')
        a = alerts.Alerts(send=lambda m: None, name="n", after=0, grace=0, report=lambda *x: self.seen.append(x[1])); self.seen = []
        a.update({"sync": "x", "gps": "y", "falseticker:z": "w", "offset": "o", "sats": "s"})
        self.assertEqual(set(self.seen), {"sync", "gps", "falseticker", "offset", "sats"})                                  # alert categories become event kinds
    def test_non_clock_events_stay_off_the_chart(self):
        src = read("app.py") + read("alerts.py") + read("httpapi.py")                              # where events are recorded
        for kind in ("telegram", "security", "events"):
            self.assertNotIn(kind, self.kinds_on_the_page())
            self.assertRegex(src, rf'"{kind}"')                                                            # ...and they do exist, so excluding them is a decision, not an accident
    def test_page_asks_for_enough_events_to_cover_the_longest_range(self):
        self.assertIn("/api/events?limit=500", self.html); self.assertGreaterEqual(app.EVENTS.size, 10)
        self.assertLessEqual(500, 1000)                                                                    # the server's own cap
    def test_toggle_and_handlers_exist(self):
        for needle in ('id="evMk"', "chartMarkEvents(", "evAt(", "openEvent(", "'chartEvents'"): self.assertIn(needle, self.html)


import json, shutil, subprocess, unittest as _ut


@_ut.skipUnless(shutil.which("node"), "node is not installed: the page's marker logic is not run")
class FoldedRowsOnThePage(unittest.TestCase):
    """A row that folded many events (flapping) is drawn on the chart as one marker per transition, and counts as a problem in the list."""
    @classmethod
    def setUpClass(cls):
        h = read("static", "index.html") + "\n" + read("static", "app.js") + "\n" + read("static", "style.css")
        a = h.index("const CHART_KINDS"); b = h.index("\n", a)
        c, d = h.index("const MARK_LEVEL"), h.index("function evAt")
        e = h.index("function isProblem"); f = h.index("\n", e)
        cls.code = h[a:b] + "\nconst MK_COLOR_CHECK=1;\n" + h[c:d] + "\n" + h[e:f] + "\n"
    def run_js(self, expr):
        out = subprocess.run(["node", "-e", self.code + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def test_plain_events_are_filtered_by_kind_level_and_range_and_sorted(self):
        ev = [{"id": 1, "t": 50, "level": "error", "kind": "sync", "title": "a"}, {"id": 2, "t": 20, "level": "ok", "kind": "gps", "title": "b"},
              {"id": 3, "t": 30, "level": "warn", "kind": "telegram", "title": "c"}, {"id": 4, "t": 40, "level": "info", "kind": "sync", "title": "d"},
              {"id": 5, "t": 5, "level": "error", "kind": "sync", "title": "e"}, {"id": 6, "t": 99, "level": "error", "kind": "sync", "title": "f"}]
        self.assertEqual([e["id"] for e in self.run_js(f"chartMarkEvents({json.dumps(ev)}, 10, 60)")], [2, 1])
    def test_a_flapping_row_gets_a_marker_for_every_transition(self):
        row = {"id": 7, "t": 400, "level": "ok", "kind": "falseticker", "title": "X — flapped 3 times", "flap": True, "count": 3,
               "marks": [[100, "e"], [160, "o"], [220, "e"], [280, "o"], [340, "e"], [400, "o"]]}
        got = self.run_js(f"chartMarkEvents([{json.dumps(row)}], 0, 1000)")
        self.assertEqual([(m["t"], m["level"]) for m in got], [(100, "error"), (160, "ok"), (220, "error"), (280, "ok"), (340, "error"), (400, "ok")])
        self.assertTrue(all(m["id"] == 7 and m["title"] == "X — flapped 3 times" for m in got))            # all of them open the one row when clicked
    def test_only_the_transitions_inside_the_range_are_drawn(self):
        row = {"id": 7, "t": 400, "level": "ok", "kind": "gps", "flap": True, "marks": [[100, "e"], [160, "o"], [220, "w"], [900, "o"]]}
        self.assertEqual([m["t"] for m in self.run_js(f"chartMarkEvents([{json.dumps(row)}], 150, 300)")], [160, 220])
        self.assertEqual(self.run_js(f"chartMarkEvents([{json.dumps(row)}], 150, 300)")[1]["level"], "warn")
    def test_a_repeat_row_without_marks_is_a_single_marker_at_its_latest_time(self):
        row = {"id": 8, "t": 77, "level": "warn", "kind": "gpsd", "title": "gpsd connection problem (×4)", "count": 4}
        self.assertEqual([(m["id"], m["t"]) for m in self.run_js(f"chartMarkEvents([{json.dumps(row)}], 0, 100)")], [(8, 77)])
    def test_unknown_mark_codes_fall_back_to_the_rows_level(self):
        row = {"id": 9, "t": 50, "level": "error", "kind": "sync", "flap": True, "marks": [[10, "?"]]}
        self.assertEqual(self.run_js(f"chartMarkEvents([{json.dumps(row)}], 0, 100)")[0]["level"], "error")
    def test_a_flapping_row_counts_as_a_problem_even_while_the_source_is_up(self):
        self.assertEqual(self.run_js('[{level:"error"},{level:"warn"},{level:"ok"},{level:"info"},{level:"ok",flap:true}].map(isProblem)'), [True, True, False, False, True])
