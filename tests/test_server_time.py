"""The server's current time is shown on the page whether or not GPS is enabled (the GPS card, which has its own "GPS time", is hidden without GPS)."""
import json, os, re, shutil, subprocess, sys, tempfile, threading, time, unittest, urllib.request
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app

with open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8") as _fh: HTML = _fh.read()

class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def test_status_carries_the_servers_own_time_even_without_gps(self):
        saved = app.state.get("gps"), app.state.get("gps_enabled")
        app.state["gps"], app.state["gps_enabled"] = {"disabled": True}, False
        try:
            before = time.time()
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/status", timeout=5) as r: d = json.loads(r.read())
            self.assertIsInstance(d["now"], float); self.assertTrue(before - 0.01 <= d["now"] <= time.time() + 0.01)
            self.assertFalse(d["gps_enabled"])
        finally: app.state["gps"], app.state["gps_enabled"] = saved

class Page(unittest.TestCase):
    def test_the_clock_is_not_inside_the_gps_or_sky_cards(self):
        gps = HTML[HTML.index('id="gpsCard"'):HTML.index('id="skyCard"')]; sky = HTML[HTML.index('id="skyCard"'):HTML.index("Time sources <span")]
        self.assertNotIn('id="srvTime"', gps); self.assertNotIn('id="srvTime"', sky)
    def test_the_clock_sits_in_the_sync_status_card(self):
        card = HTML[HTML.index("Sync status"):HTML.index("System clock offset")]; self.assertIn('id="srvTime"', card)
    def test_it_is_not_in_the_part_of_render_that_only_runs_with_gps(self):
        body = HTML[HTML.index("if(!gpsOff){"):HTML.index("function when(")]; self.assertNotIn("srvTime", body); self.assertNotIn("renderClock", body)
    def test_it_ticks_every_second_and_stops_while_the_tab_is_hidden(self):
        self.assertIn("cTimer=setInterval(renderClock,1000)", HTML); self.assertIn("clearInterval(cTimer)", HTML)

@unittest.skipUnless(shutil.which("node"), "node is not installed: the page's clock logic is not run")
class ClockLogic(unittest.TestCase):
    def run_clock(self, skew, stale, now_ms=1_797_066_728_000):
        fn = re.search(r"function renderClock\(\)\{.*?\n(?=function stopPolling)", HTML, re.S).group(0)
        probe = f"""
const el={{textContent:'',title:''}},$=()=>el,tfmt=(t,o)=>'T='+Math.floor(t);
let srvSkew={skew},stale={stale};Date.now=()=>{now_ms};
{fn}
renderClock();console.log(JSON.stringify([el.textContent,el.title]));"""
        out = subprocess.run(["node", "-e", probe], capture_output=True, text=True, timeout=20); self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)
    def test_shows_the_browser_time_corrected_by_the_measured_skew(self):
        text, title = self.run_clock(skew=-7200, stale="false")        # the browser is two hours ahead of the server
        self.assertEqual(text, "T=" + str(1_797_066_728 - 7200)); self.assertIn("UTC 2026-12-12T07:12:08Z", title)
    def test_shows_a_dash_before_the_first_response_and_when_data_is_stale(self):
        self.assertEqual(self.run_clock("null", "false")[0], "–"); self.assertEqual(self.run_clock(0, "true")[0], "–")

if __name__ == "__main__": unittest.main()
