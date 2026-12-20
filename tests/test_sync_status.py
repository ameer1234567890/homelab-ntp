"""Sync status label (green / amber / red) and its configurable limits SYNC_WARN_MS / SYNC_BAD_MS."""
import http.client, json, os, re, shutil, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app

def _page():
    """The dashboard as the browser receives it: the markup (index.html), its script (app.js) and its styles (style.css)."""
    out = []
    for name in ("index.html", "app.js", "style.css"):
        with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: out.append(fh.read())
    return "\n".join(out)
PAGE = _page()


def limits_with(**env):
    """(SYNC_WARN_MS, SYNC_BAD_MS) as computed in a fresh interpreter with these environment variables."""
    e = {k: v for k, v in os.environ.items() if k not in ("SYNC_WARN_MS", "SYNC_BAD_MS")}
    e.update(DATA_DIR=tempfile.mkdtemp(), **env)
    r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {ROOT!r}); import app; print(app.SYNC_WARN_MS, app.SYNC_BAD_MS)"],
                       capture_output=True, text=True, env=e, check=True)
    return tuple(float(x) for x in r.stdout.split()), r.stderr


class Limits(unittest.TestCase):
    def test_defaults_are_1_and_100_ms(self): self.assertEqual(limits_with()[0], (1.0, 100.0))
    def test_both_can_be_set_including_fractions(self):
        self.assertEqual(limits_with(SYNC_WARN_MS="0.25", SYNC_BAD_MS="20")[0], (0.25, 20.0))
        self.assertEqual(limits_with(SYNC_WARN_MS="5", SYNC_BAD_MS="1e3")[0], (5.0, 1000.0))
    def test_one_can_be_set_alone(self):
        self.assertEqual(limits_with(SYNC_WARN_MS="10")[0], (10.0, 100.0)); self.assertEqual(limits_with(SYNC_BAD_MS="500")[0], (1.0, 500.0))
    def test_blank_values_mean_default_without_noise(self):
        v, err = limits_with(SYNC_WARN_MS="  ", SYNC_BAD_MS=""); self.assertEqual(v, (1.0, 100.0)); self.assertNotIn("SYNC_", err)
    def test_junk_is_replaced_by_the_default_and_logged(self):
        for bad in ("abc", "-5", "0", "nan", "inf", "-inf", "1ms", "1,5"):
            with self.subTest(value=bad):
                v, err = limits_with(SYNC_WARN_MS=bad); self.assertEqual(v, (1.0, 100.0)); self.assertIn("SYNC_WARN_MS", err); self.assertIn("using 1", err)
                v, err = limits_with(SYNC_BAD_MS=bad); self.assertEqual(v, (1.0, 100.0)); self.assertIn("SYNC_BAD_MS", err)
    def test_warn_must_be_below_bad_otherwise_both_fall_back(self):
        for w, b in (("50", "50"), ("200", "100"), ("1", "0.5")):                 # (the last: only BAD set, below the default WARN)
            with self.subTest(warn=w, bad=b):
                v, err = limits_with(SYNC_WARN_MS=w, SYNC_BAD_MS=b); self.assertEqual(v, (1.0, 100.0)); self.assertIn("must be below", err)


class Status(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def test_status_carries_the_limits_for_the_page(self):
        with mock.patch.object(app, "SYNC_WARN_MS", 2.5), mock.patch.object(app, "SYNC_BAD_MS", 40.0):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", "/api/status"); d = json.loads(c.getresponse().read()); c.close()
        self.assertEqual(d["sync_thresholds"], {"warn_ms": 2.5, "bad_ms": 40.0})


@unittest.skipUnless(shutil.which("node"), "node is not installed: the label function is not run")
class Labels(unittest.TestCase):
    """syncState() is a pure function in the page; run the real code from index.html with Node."""
    @classmethod
    def setUpClass(cls):
        a, b = PAGE.index("// ---- sync status:"), PAGE.index("function dur(s){")
        cls.code = PAGE[a:b]
    def run_js(self, expr):
        out = subprocess.run(["node", "-e", self.code + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, check=True).stdout
        return json.loads(out)
    def st(self, leap, offset_s, th=None):
        t = json.dumps({"leap": leap, "offset": offset_s}); r = self.run_js(f"syncState({t}, {json.dumps(th)})"); return r["level"], r["label"], r["why"]

    def test_the_default_bands(self):
        for off, want in ((0, "Synchronised"), (0.0003, "Synchronised"), (-0.0009, "Synchronised"), (0.001, "Slightly off"), (-0.05, "Slightly off"),
                          (0.0999, "Slightly off"), (0.1, "Out of sync"), (-0.5, "Out of sync"), (12, "Out of sync")):
            with self.subTest(offset=off): self.assertEqual(self.st("Normal", off)[1], want)
    def test_levels_match_labels(self):
        self.assertEqual([self.st("Normal", o)[0] for o in (0, 0.01, 1)], ["ok", "warn", "bad"])
    def test_not_synchronised_is_red_even_with_a_tiny_offset(self):
        for off in (0, 0.0000001, 0.0005, 0.05, 3):
            with self.subTest(offset=off): self.assertEqual(self.st("Not synchronised", off)[:2], ("bad", "Not synchronised"))
        self.assertEqual(self.st("not synchronised", 0)[1], "Not synchronised")                  # chrony's wording, any case
        self.assertEqual(self.st("Not  Synchronized", 0)[1], "Not synchronised")                  # and spelling
    def test_a_pending_leap_second_is_still_synchronised(self):
        for leap in ("Insert second", "Delete second"): self.assertEqual(self.st(leap, 0.0001)[:2], ("ok", "Synchronised"))
    def test_missing_leap_status_goes_by_offset(self): self.assertEqual(self.st(None, 0.01)[1], "Slightly off")
    def test_configured_limits_move_the_bands(self):
        th = {"warn_ms": 0.5, "bad_ms": 20}
        self.assertEqual(self.st("Normal", 0.0004, th)[1], "Synchronised"); self.assertEqual(self.st("Normal", 0.0006, th)[1], "Slightly off")
        self.assertEqual(self.st("Normal", 0.0199, th)[1], "Slightly off"); self.assertEqual(self.st("Normal", 0.02, th)[1], "Out of sync")
        loose = {"warn_ms": 50, "bad_ms": 2000}; self.assertEqual(self.st("Normal", 0.03, loose)[1], "Synchronised"); self.assertEqual(self.st("Normal", 1.9, loose)[1], "Slightly off")
    def test_unusable_limits_fall_back_to_the_defaults(self):
        for th in (None, {}, {"warn_ms": 5, "bad_ms": 2}, {"warn_ms": 0, "bad_ms": 10}, {"warn_ms": -1, "bad_ms": 10}, {"warn_ms": 3}):
            with self.subTest(th=th): self.assertEqual((self.st("Normal", 0.0005, th)[1], self.st("Normal", 0.5, th)[1]), ("Synchronised", "Out of sync"))
    def test_the_reason_names_the_offset_and_the_limit_in_sensible_units(self):
        self.assertEqual(self.st("Normal", 0.0023)[2], "Offset 2.3 ms is over the 1 ms tolerance")
        self.assertEqual(self.st("Normal", 0.34)[2], "Offset 340 ms is over the 100 ms limit")
        self.assertEqual(self.st("Normal", 2.5)[2], "Offset 2.5 s is over the 100 ms limit")
        self.assertEqual(self.st("Normal", 0.0004, {"warn_ms": 0.25, "bad_ms": 5})[2], "Offset 400 µs is over the 250 µs tolerance")
        self.assertEqual(self.st("Normal", 0.0001)[2], "")                                          # nothing to explain when all is well
        self.assertIn("whatever the offset", self.st("Not synchronised", 0)[2])
    def test_help_text_states_the_active_limits(self):
        h = self.run_js('syncHelp({warn_ms: 0.5, bad_ms: 20})')
        for needle in ("under 500 µs", "500 µs or more", "20 ms or more", "Not synchronised", "SYNC_WARN_MS"): self.assertIn(needle, h)
        self.assertIn("1 ms", self.run_js("syncHelp(null)")); self.assertIn("100 ms", self.run_js("syncHelp(undefined)"))


class Wording(unittest.TestCase):
    def test_the_old_label_is_gone_everywhere(self):
        self.assertNotIn("Drifting", PAGE)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f: self.assertFalse("Drifting" in f.read(), "README.md still says Drifting")
    def test_the_page_uses_the_function_and_the_served_limits(self):
        for needle in ("syncState(t,d.sync_thresholds)", "syncHelp(d.sync_thresholds)", "'Slightly off'", "'Not synchronised'"): self.assertIn(needle, PAGE)
        self.assertNotRegex(PAGE, r"off<1e-3|warn=off<0\.1")                                         # the hard-coded limits are gone
