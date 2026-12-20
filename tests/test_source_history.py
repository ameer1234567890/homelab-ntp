"""Per-source offset history (stdlib only): python3 -m unittest discover -s tests -v"""
import json, os, re, shutil, subprocess, sys, tempfile, threading, unittest, urllib.error, urllib.request
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app
import demodata
from sourcehistory import SourceHistory

T0 = 1_800_000_000.0   # fixed "now" so tests are deterministic

def src(key, ago, off, **kw): return dict(key=key, lastrx=ago, offset=off, **kw)

class Recording(unittest.TestCase):
    def test_one_point_per_measurement_not_per_poll(self):
        h = SourceHistory(None)
        for i in range(30):                                         # polled every 2 s; the source is measured once, 5 s before the first poll
            h.observe(T0 + 2 * i, [src("a", 5 + 2 * i, 0.0004)])
        self.assertEqual(len(h.series["a"]), 1)
    def test_whole_second_rounding_of_last_rx_does_not_make_duplicates(self):
        h = SourceHistory(None)
        h.observe(T0, [src("a", 10, 0.001)]); h.observe(T0 + 2, [src("a", 11, 0.001)]); h.observe(T0 + 4, [src("a", 15, 0.001)])   # ago drifts by up to a second
        self.assertEqual(len(h.series["a"]), 1)
    def test_a_new_measurement_is_a_new_point_even_with_the_same_offset(self):
        h = SourceHistory(None)
        h.observe(T0, [src("a", 3, 0.001)])
        h.observe(T0 + 66, [src("a", 5, 0.001)])                     # measured again about 64 s later, same value
        self.assertEqual([round(t - T0) for t, _ in h.series["a"]], [-3, 61])
    def test_offsets_are_stored_in_microseconds_and_keep_their_sign(self):
        h = SourceHistory(None); h.observe(T0, [src("a", 0, -0.000123456), src("b", 0, 0.0021)])
        self.assertEqual(h.series["a"][0][1], -123.456); self.assertEqual(h.series["b"][0][1], 2100.0)
    def test_sources_are_kept_apart(self):
        h = SourceHistory(None); h.observe(T0, [src("a", 1, 0.001), src("b", 2, 0.002)]); self.assertEqual(sorted(h.series), ["a", "b"])
    def test_unusable_rows_are_skipped(self):
        h = SourceHistory(None)
        h.observe(T0, [src("a", None, 0.001), src("b", 1, float("nan")), src("c", 1, None), src("", 1, 0.1), dict(lastrx=1, offset=0.1),
                       src("d", -1, 0.1), src("e", True, 0.1), src("f", 1, True)])
        self.assertEqual(h.series, {})
    def test_a_measurement_older_than_the_retention_is_ignored(self):
        h = SourceHistory(None, retention=100); h.observe(T0, [src("a", 500, 0.001)]); self.assertEqual(h.series, {})
    def test_a_clock_step_back_never_breaks_time_order(self):
        h = SourceHistory(None); h.observe(T0, [src("a", 1, 0.001)]); h.observe(T0 - 500, [src("a", 1, 0.002)])
        ts = [t for t, _ in h.series["a"]]; self.assertEqual(ts, sorted(ts))
    def test_the_number_of_sources_is_capped_dropping_the_longest_silent(self):
        h = SourceHistory(None)
        for i in range(SourceHistory.MAX_SERIES + 5): h.observe(T0 + i * 100, [src(f"s{i}", 0, 0.001)])
        self.assertEqual(len(h.series), SourceHistory.MAX_SERIES); self.assertNotIn("s0", h.series); self.assertIn(f"s{SourceHistory.MAX_SERIES + 4}", h.series)

class Persistence(unittest.TestCase):
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "source-history.jsonl")
    def fill(self, h, n=10, start=T0):
        for i in range(n): h.observe(start + i * 64 + 2, [src("a", 2, 0.0001 * i), src("b", 2, -0.0002)])
    def test_nothing_is_written_until_flush(self):
        h = SourceHistory(self.path); self.fill(h); self.assertFalse(os.path.exists(self.path)); h.flush(); self.assertTrue(os.path.exists(self.path))
    def test_roundtrip_across_a_restart(self):
        h = SourceHistory(self.path); self.fill(h); h.close()
        h2 = SourceHistory(self.path); n = h2.load(now=T0 + 700)
        self.assertEqual(n, 20); self.assertEqual({k: list(v) for k, v in h2.series.items()}, {k: list(v) for k, v in h.series.items()})
    def test_a_restart_does_not_record_the_last_measurement_twice(self):
        h = SourceHistory(self.path); h.observe(T0, [src("a", 30, 0.0005)]); h.close()
        h2 = SourceHistory(self.path); h2.load(now=T0 + 5)
        h2.observe(T0 + 6, [src("a", 36, 0.0005)])                   # same measurement, seen by the new process
        self.assertEqual(len(h2.series["a"]), 1)
        h2.observe(T0 + 80, [src("a", 4, 0.0007)]); self.assertEqual(len(h2.series["a"]), 2)   # a genuinely new one is recorded
    def test_old_points_are_dropped_on_load_and_the_file_is_cleaned(self):
        h = SourceHistory(self.path, retention=100); self.fill(h, 10); h.close()
        h2 = SourceHistory(self.path, retention=100); self.assertEqual(h2.load(now=T0 + 10 * 86400), 0)
        with open(self.path) as fh: self.assertEqual(fh.read(), "")
    def test_corrupt_lines_are_skipped_not_fatal(self):
        good = json.dumps([T0, "a", 1.5])
        with open(self.path, "w") as fh:
            fh.write("\n".join([good, "not json", "[1,2]", '[1,"a","x"]', '[NaN,"a",1]', '[true,"a",1]', '[1,"",1]', '[1,5,1]', "", good.replace(str(T0), str(T0 + 10))]) + "\n")
        self.assertEqual(SourceHistory(self.path).load(now=T0 + 20), 2)
    def test_missing_file_is_fine(self): self.assertEqual(SourceHistory(self.path).load(), 0)
    def test_expired_points_leave_the_file_at_the_next_compaction(self):
        h = SourceHistory(self.path, retention=300); self.fill(h, 4); h.flush(now=T0 + 300)
        self.fill(h, 4, start=T0 + 2000); h.flush(now=T0 + 2300)       # long after the first batch expired, and past COMPACT_EVERY
        with open(self.path) as fh: rows = [json.loads(l) for l in fh]
        self.assertEqual(len(rows), h.count()); self.assertTrue(all(r[0] >= T0 + 2000 for r in rows)); self.assertEqual(h.file_lines, len(rows))
    def test_an_unwritable_path_does_not_raise_or_grow_forever(self):
        h = SourceHistory("/nonexistent-dir/x/source-history.jsonl")
        for i in range(6000): h.observe(T0 + i * 64, [src("a", 0, 0.001 * (i % 7))])
        h.flush(); self.assertLessEqual(len(h.pending), 5000)

class Query(unittest.TestCase):
    def test_only_the_requested_span_is_returned(self):
        h = SourceHistory(None)
        for i in range(100): h.observe(T0 + i * 100, [src("a", 0, 0.001)])
        q = h.query(1000, now=T0 + 9900); self.assertEqual(len(q["series"][0]["points"]), 11); self.assertEqual(q["span"], 1000)
    def test_a_source_with_no_points_in_range_is_left_out(self):
        h = SourceHistory(None); h.observe(T0, [src("old", 0, 0.001)]); h.observe(T0 + 5000, [src("new", 0, 0.001)])
        self.assertEqual([s["key"] for s in h.query(1000, now=T0 + 5100)["series"]], ["new"])
    def test_long_series_are_averaged_into_a_bounded_number_of_points(self):
        h = SourceHistory(None)
        for i in range(5000): h.observe(T0 + i * 16, [src("a", 0, 0.001 if i % 2 else 0.003)])
        q = h.query(86400, max_points=600, now=T0 + 5000 * 16); pts = q["series"][0]["points"]
        self.assertLessEqual(len(pts), 650); self.assertTrue(all(1800 < v < 2200 for _, v in pts[1:-1]))     # alternating 1000/3000 µs: a 9-sample bucket averages to between 1889 and 2111
    def test_short_series_are_not_touched(self):
        h = SourceHistory(None)
        for i in range(10): h.observe(T0 + i * 64, [src("a", 0, 0.001 * i)])
        pts = h.query(3600, now=T0 + 700)["series"][0]["points"]; self.assertEqual(len(pts), 10); self.assertEqual(pts[3][1], 3000.0)
    def test_at_most_limit_sources_the_most_recently_heard_first(self):
        h = SourceHistory(None)
        for i in range(8): h.observe(T0 + i * 10, [src(f"s{i}", 0, 0.001)])
        self.assertEqual([s["key"] for s in h.query(3600, now=T0 + 100, limit=3)["series"]], ["s5", "s6", "s7"])
    def test_empty(self): self.assertEqual(SourceHistory(None).query(3600, now=T0)["series"], [])

class Payload(unittest.TestCase):
    """What /api/source-history adds: how each line is named, and whether the source is still in use."""
    def setUp(self):
        app.SRCHIST.series.clear(); app.SRCHIST.last.clear(); app.SRCHIST.pending.clear()
        self.saved = (dict(app.state.get("chrony") or {}), dict(app.source_names))
    def tearDown(self):
        app.state["chrony"] = self.saved[0]; app.source_names.clear(); app.source_names.update(self.saved[1])
    def seed(self, *keys):
        for k in keys: app.SRCHIST.observe(T0, [src(k, 0, 0.001)])
    def test_labels_come_from_the_same_naming_as_the_sources_table(self):
        app.state["chrony"] = dict(sources=[dict(mode="^", state="+", name="162.159.200.1", host="time.cloudflare.com", stratum=3, poll=6, reach="377", lastrx=3, offset=0.0, error=0.0),
                                            dict(mode="#", state="*", name="GPS", stratum=0, poll=4, reach="377", lastrx=3, offset=0.0, error=0.0)])
        self.seed("time.cloudflare.com", "GPS")
        by = {s["key"]: s for s in app.source_history_payload(3600, now=T0 + 10)["series"]}
        self.assertEqual((by["time.cloudflare.com"]["label"], by["time.cloudflare.com"]["ip"], by["time.cloudflare.com"]["state"], by["time.cloudflare.com"]["current"]), ("Cloudflare", "162.159.200.1", "+", True))
        self.assertEqual((by["GPS"]["label"], by["GPS"]["ip"], by["GPS"]["state"]), ("GPS", None, "*"))
    def test_your_own_source_name_wins(self):
        app.state["chrony"] = dict(sources=[dict(mode="^", state="+", name="192.168.1.1", host="192.168.1.1", stratum=2, poll=6, reach="377", lastrx=3, offset=0.0, error=0.0)])
        app.source_names["192.168.1.1"] = "Router"; self.seed("192.168.1.1")
        self.assertEqual(app.source_history_payload(3600, now=T0 + 10)["series"][0]["label"], "Router")
    def test_a_source_that_is_gone_is_still_drawn_and_marked_not_current(self):
        app.state["chrony"] = dict(sources=[]); self.seed("time.google.com", "203.0.113.9")
        by = {s["key"]: s for s in app.source_history_payload(3600, now=T0 + 10)["series"]}
        self.assertEqual((by["time.google.com"]["label"], by["time.google.com"]["current"], by["time.google.com"]["state"]), ("Google", False, None))
        self.assertEqual((by["203.0.113.9"]["label"], by["203.0.113.9"]["ip"]), ("203.0.113.9", "203.0.113.9"))
    def test_pool_members_share_a_label_but_each_has_its_own_ip(self):
        app.state["chrony"] = dict(sources=[dict(mode="^", state="+", name=ip, host="us.pool.ntp.org", stratum=2, poll=6, reach="377", lastrx=3, offset=0.0, error=0.0) for ip in ("192.0.2.1", "192.0.2.2")])
        self.seed("192.0.2.1", "192.0.2.2")
        got = app.source_history_payload(3600, now=T0 + 10)["series"]; self.assertEqual({s["label"] for s in got}, {"NTP Pool"}); self.assertEqual({s["ip"] for s in got}, {"192.0.2.1", "192.0.2.2"})

class Endpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as r: return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
    def test_returns_series_for_each_range(self):
        app.SRCHIST.observe(__import__("time").time(), [src("GPS", 1, 0.0001)])
        for r in app.HIST_RANGES:
            code, d = self.get(f"/api/source-history?range={r}"); self.assertEqual(code, 200); self.assertEqual(d["span"], app.HIST_RANGES[r])
            self.assertTrue(all({"key", "label", "points", "current"} <= set(s) for s in d["series"]))
    def test_default_range_is_one_hour(self): self.assertEqual(self.get("/api/source-history")[1]["span"], 3600)
    def test_an_unknown_range_is_a_400(self):
        code, d = self.get("/api/source-history?range=9h"); self.assertEqual(code, 400); self.assertIn("range must be one of", d["error"])

class DemoData(unittest.TestCase):
    def test_the_pool_server_is_the_odd_one_out_in_the_demo(self):
        h = SourceHistory(None); demodata.seed_demo_source_history(h, now=T0)
        med = {k: sorted(v for _, v in d)[len(d) // 2] for k, d in h.series.items()}
        self.assertEqual(max(med, key=lambda k: abs(med[k])), "us.pool.ntp.org"); self.assertEqual(len(h.series), 5)
    def test_demo_polls_between_measurements_do_not_add_points(self):
        h = SourceHistory(None); demodata.seed_demo_source_history(h, now=T0 + 1000); n = h.count()
        for dt in (1000, 1002, 1004, 1006):                            # t just after the last seeded measurement, polled every 2 s
            for s in demodata.DEMO_SOURCES:
                t = T0 + dt; t_rx = demodata.demo_measured(s, t)
                key = {"162.159.200.1": "time.cloudflare.com", "216.239.35.0": "time.google.com", "185.125.190.57": "us.pool.ntp.org"}.get(s, s)
                h.observe(t, [src(key, int(t - t_rx), demodata.demo_src_offset(s, t_rx))])
        self.assertEqual(h.count(), n)

def _page():
    """The dashboard as the browser receives it: the markup (index.html), its script (app.js) and its styles (style.css)."""
    out = []
    for name in ("index.html", "app.js", "style.css"):
        with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: out.append(fh.read())
    return "\n".join(out)


class Page(unittest.TestCase):
    html = _page()
    def test_markup_and_handlers_exist(self):
        for needle in ('id="schart"', 'id="stip"', 'id="slegend"', "/api/source-history?range=", "function drawSrc(", "function oddOneOut("): self.assertIn(needle, self.html)
    def test_the_offset_chart_still_redraws_itself_on_hover(self): self.assertIn("function drawOffset(", self.html); self.assertRegex(self.html, r"function draw\(\)\{drawOffset\(\);drawSrc\(\);drawRate\(\)\}")
    @unittest.skipUnless(shutil.which("node"), "node is not installed: the page's odd-one-out logic is not run")
    def test_odd_one_out_logic(self):
        med = re.search(r"const median=.*", self.html).group(0)
        fn = re.search(r"function oddOneOut\(list\)\{.*?\n  return d\[0\].*?\}\n", self.html, re.S).group(0)
        probe = med + "\n" + fn + """
const S=(key,m,current=true)=>({key,med:m,current}),k=l=>{const o=oddOneOut(l);return o&&o.key};
console.log(JSON.stringify([
  k([S('gps',-10),S('cf',230),S('g',-90),S('pool',925),S('lan',300)]),          // one clearly apart -> pool
  k([S('a',0),S('b',900)]),                                                      // two sources: nothing to differ from
  k([S('a',0),S('b',100),S('c',200),S('d',300)]),                                // evenly spread: nobody stands out
  k([S('a',0),S('b',10),S('c',20),S('d',30),S('x',45)]),                         // furthest, but under 50 µs
  k([S('a',0),S('b',10),S('c',20),S('far',-5000,false)]),                        // a source no longer in use is not judged
  k([S('a',0),S('b',10),S('c',-10),S('ft',212000)]),                             // a falseticker at 212 ms
  k([])]));"""
        out = subprocess.run(["node", "-e", probe], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr); self.assertEqual(json.loads(out.stdout), ["pool", None, None, None, None, "ft", None])

class Packaging(unittest.TestCase):
    def test_every_module_the_app_imports_is_copied_into_the_image(self):
        with open(os.path.join(ROOT, "Dockerfile")) as fh: docker = fh.read()
        copied = set(re.search(r"^COPY ((?:[\w.]+\.py )+)\./", docker, re.M).group(1).split())
        mine = {f for f in os.listdir(ROOT) if f.endswith(".py")}
        self.assertEqual(mine - copied, set(), "missing from the Dockerfile COPY line")

if __name__ == "__main__": unittest.main()
