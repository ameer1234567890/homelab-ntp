"""The page is three files: index.html (markup), style.css (styles) and app.js (code), each served fresh; only a tiny theme script stays inline."""
import http.client, os, re, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app
import httpapi

def read(name):
    with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: return fh.read()
HTML, CSS, JS = read("index.html"), read("style.css"), read("app.js")
TAG = '<script src="/app.js"></script>'
LINK = '<link rel="stylesheet" href="/style.css">'

class Markup(unittest.TestCase):
    def test_one_small_inline_script_for_the_theme_and_one_external_script(self):
        bodies = re.findall(r"<script(?: [^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertEqual(len(bodies), 2); self.assertEqual(sorted(len(b) > 0 for b in bodies), [False, True])
        inline = next(b for b in bodies if b); self.assertLess(len(inline), 400); self.assertIn("dataset.theme", inline)    # runs before first paint: no flash of the wrong theme
        self.assertEqual(HTML.count(TAG), 1)
    def test_one_stylesheet_link_and_no_style_element(self):
        self.assertNotIn("<style", HTML.lower()); self.assertEqual(HTML.count(LINK), 1)
    def test_the_theme_script_comes_before_the_stylesheet_which_is_in_the_head(self):
        # a script placed after a stylesheet waits for it to load, which would delay applying the theme
        self.assertLess(HTML.index("dataset.theme"), HTML.index(LINK)); self.assertLess(HTML.index(LINK), HTML.index("</head>"))
    def test_the_external_script_comes_last(self):
        self.assertLess(HTML.index("<footer"), HTML.index(TAG)); self.assertEqual(HTML[HTML.index(TAG) + len(TAG):].strip(), "</body>\n</html>")
    def test_the_markup_the_script_uses_exists_before_it_runs(self): self.assertLess(HTML.rindex(' id="'), HTML.index(TAG))
    def test_no_code_is_left_behind_in_the_html(self):
        for needle in ("function ", "=>", "addEventListener", "fetch(", "localStorage.setItem"): self.assertNotIn(needle, HTML.split(TAG)[0].split("</script>", 1)[1], needle)   # (everything after the head script)
    def test_no_style_rules_are_left_behind_in_the_html(self):
        for needle in ("{", "}", "@media", ":root"): self.assertNotIn(needle, re.sub(r"<script.*?</script>", "", HTML, flags=re.S), needle)     # (a few inline style="" attributes are fine)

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

def rules(css):
    """(selector text, declaration text) for every rule, including those inside @media; comments removed."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S); out, buf, stack = [], "", []
    for ch in css:
        if ch == "{": stack.append(buf.strip()); buf = ""
        elif ch == "}":
            sel = stack.pop()
            if sel and not sel.startswith("@"): out.append((sel, buf.strip()))
            buf = ""
        else: buf += ch
    return out

class Styles(unittest.TestCase):
    def test_it_is_plain_css_with_balanced_braces(self):
        body = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
        self.assertEqual(body.count("{"), body.count("}")); self.assertGreater(len(rules(CSS)), 100); self.assertGreaterEqual(CSS.count("@media"), 5)
        self.assertNotIn("<style", CSS.lower()); self.assertNotIn("</style", CSS.lower()); self.assertTrue(CSS.startswith("/* homelab-ntp dashboard styles"))
    def test_both_themes_define_the_colours(self):
        light = re.search(r":root\{([^}]*)\}", CSS).group(1); dark = re.search(r"\[data-theme=dark\]\{([^}]*)\}", CSS).group(1)
        for v in ("--bg", "--card", "--ink", "--mute", "--line", "--acc", "--chip"):
            self.assertRegex(light, rf"{v}:"); self.assertRegex(dark, rf"{v}:")           # the dark theme redefines every surface and text colour
    def test_every_variable_used_is_defined_somewhere(self):
        defined = set(re.findall(r"(--[\w-]+)\s*:", CSS + JS + HTML))                    # (the legend chips set --c inline from the script)
        used = set(re.findall(r"var\((--[\w-]+)", CSS + JS + HTML)); self.assertEqual(sorted(used - defined), [])
    def test_every_colour_the_script_reads_from_the_theme_exists(self):
        wanted = set(re.findall(r"css\('(--[\w-]+)'\)", JS)); root = set(re.findall(r"(--[\w-]+)\s*:", re.search(r":root\{([^}]*)\}", CSS).group(1)))
        self.assertTrue(wanted); self.assertEqual(sorted(wanted - root), [])
    def test_every_id_a_selector_names_exists_in_the_page(self):
        ids = set(re.findall(r'\bid="([^"$]+)"', HTML)) | set(re.findall(r"\bid=\\?[\"']([A-Za-z][\w-]*)\\?[\"']", JS)); named = set()
        for sel, _ in rules(CSS): named |= set(re.findall(r"#([A-Za-z_][\w-]*)", re.sub(r"\[[^\]]*\]|\([^)]*\)", "", sel)))
        self.assertTrue(named); self.assertEqual(sorted(named - ids), [])
    def test_the_responsive_rules_survived(self):
        for needle in ("@media(max-width:900px)", "@media(max-width:600px)", "@media(max-width:340px)"): self.assertIn(needle, CSS)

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
    def test_the_stylesheet_is_served_as_utf8_css(self):
        st, h, body = self.get("/style.css"); self.assertEqual(st, 200); self.assertEqual(h["Content-Type"], "text/css; charset=utf-8"); self.assertEqual(body.decode("utf-8"), CSS)
    def test_both_are_never_cached_but_the_icons_still_are(self):
        for p in ("/app.js", "/style.css"): self.assertEqual(self.get(p)[1]["Cache-Control"], "no-store", p)
        self.assertEqual(self.get("/favicon.svg")[1]["Cache-Control"], "public, max-age=86400")
    def test_the_page_is_never_cached_either(self): self.assertEqual(self.get("/")[1]["Cache-Control"], "no-store")
    def test_a_query_string_does_not_matter_and_no_other_path_reaches_the_files(self):
        for p in ("/app.js?v=1", "/style.css?v=1"): self.assertEqual(self.get(p)[0], 200, p)
        for p in ("/static/app.js", "/static/style.css", "/app.js/", "/style.css/", "/APP.JS", "/STYLE.CSS", "/../app.py", "/app.js%00.png", "/style.css%00.png"): self.assertEqual(self.get(p)[0], 404, p)
    def test_the_page_names_the_files_it_is_served_with(self):
        page = self.get("/")[2].decode("utf-8"); self.assertIn(TAG, page); self.assertIn(LINK, page)
    def test_they_are_in_the_whitelist_apart_from_the_cached_assets(self):
        self.assertEqual(httpapi.PAGE_FILES, {"/app.js": ("app.js", "text/javascript; charset=utf-8"), "/style.css": ("style.css", "text/css; charset=utf-8")})
        self.assertFalse(set(httpapi.PAGE_FILES) & set(httpapi.ASSETS))

class Packaging(unittest.TestCase):
    def test_the_image_copies_the_whole_static_folder_so_the_page_files_ship(self):
        with open(os.path.join(ROOT, "Dockerfile")) as fh: self.assertRegex(fh.read(), r"(?m)^COPY static \./static$")

if __name__ == "__main__": unittest.main()
