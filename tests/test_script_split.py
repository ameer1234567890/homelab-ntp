"""The dashboard's script lives in static/app.js, not inline in index.html."""
import http.client, os, re, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app
import httpapi

def read(name):
    with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: return fh.read()
HTML, JS = read("index.html"), read("app.js")
TAG = '<script src="/app.js"></script>'

class Markup(unittest.TestCase):
    def test_one_small_inline_script_for_the_theme_and_one_external_script(self):
        bodies = re.findall(r"<script(?: [^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertEqual(len(bodies), 2); self.assertEqual(sorted(len(b) > 0 for b in bodies), [False, True])
        inline = next(b for b in bodies if b); self.assertLess(len(inline), 400); self.assertIn("dataset.theme", inline)    # runs before first paint: no flash of the wrong theme
        self.assertEqual(HTML.count(TAG), 1)
    def test_the_theme_script_stays_in_the_head_and_the_external_one_comes_last(self):
        self.assertLess(HTML.index("dataset.theme"), HTML.index("<style>"))
        self.assertLess(HTML.index("<footer"), HTML.index(TAG)); self.assertEqual(HTML[HTML.index(TAG) + len(TAG):].strip(), "</body>\n</html>")
    def test_the_markup_the_script_uses_exists_before_it_runs(self): self.assertLess(HTML.rindex(' id="'), HTML.index(TAG))
    def test_no_code_is_left_behind_in_the_html(self):
        for needle in ("function ", "=>", "addEventListener", "fetch(", "localStorage.setItem"): self.assertNotIn(needle, HTML.split(TAG)[0].split("</script>", 1)[1], needle)   # (everything after the head script)

class Script(unittest.TestCase):
    def test_it_is_plain_script_text(self):
        self.assertNotIn("</script", JS.lower()); self.assertNotIn("<script", JS.lower()); self.assertTrue(JS.startswith("// homelab-ntp dashboard script"))
        self.assertIn("function setTheme(", JS); self.assertIn("startPolling()", JS)
    def test_every_element_it_looks_up_exists_in_the_page(self):
        ids = set(re.findall(r'\bid="([^"$]+)"', HTML)) | set(re.findall(r"\bid=\\?[\"']([A-Za-z][\w-]*)\\?[\"']", JS))      # in the markup, or created by the script itself
        used = set(re.findall(r"\$\(\s*'([A-Za-z][\w-]*)'\s*\)", JS)) | set(re.findall(r"getElementById\(\s*'([A-Za-z][\w-]*)'\s*\)", JS))
        for sel in re.findall(r"querySelector(?:All)?\(\s*'([^']+)'", JS): used |= set(re.findall(r"#([A-Za-z][\w-]*)", sel))
        self.assertTrue(len(used) > 40, len(used))                                                                              # the check is looking at something
        self.assertEqual(sorted(used - ids), [])

class Serving(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]; threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", path); r = c.getresponse(); body = r.read(); h = dict(r.getheaders()); c.close(); return r.status, h, body
    def test_the_script_is_served_as_utf8_javascript(self):
        st, h, body = self.get("/app.js")
        self.assertEqual(st, 200); self.assertEqual(h["Content-Type"], "text/javascript; charset=utf-8"); self.assertEqual(body.decode("utf-8"), JS)
        self.assertIn("µ", body.decode("utf-8"))                              # non-ASCII survives, so the charset matters
    def test_it_is_never_cached_but_the_icons_still_are(self):
        self.assertEqual(self.get("/app.js")[1]["Cache-Control"], "no-store"); self.assertEqual(self.get("/favicon.svg")[1]["Cache-Control"], "public, max-age=86400")
    def test_the_page_is_never_cached_either(self): self.assertEqual(self.get("/")[1]["Cache-Control"], "no-store")
    def test_a_query_string_does_not_matter_and_no_other_path_reaches_the_file(self):
        self.assertEqual(self.get("/app.js?v=1")[0], 200)
        for p in ("/static/app.js", "/app.js/", "/APP.JS", "/../app.py", "/app.js%00.png"): self.assertEqual(self.get(p)[0], 404, p)
    def test_the_page_names_the_script_it_is_served(self): self.assertIn(TAG, self.get("/")[2].decode("utf-8"))
    def test_it_is_in_the_whitelist_apart_from_the_cached_assets(self):
        self.assertEqual(httpapi.SCRIPTS, {"/app.js": ("app.js", "text/javascript; charset=utf-8")}); self.assertNotIn("/app.js", httpapi.ASSETS)

class Packaging(unittest.TestCase):
    def test_the_image_copies_the_whole_static_folder_so_the_script_ships(self):
        with open(os.path.join(ROOT, "Dockerfile")) as fh: self.assertRegex(fh.read(), r"(?m)^COPY static \./static$")

if __name__ == "__main__": unittest.main()
