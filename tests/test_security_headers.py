"""Security headers on every response, and the page's Content-Security-Policy."""
import base64, hashlib, http.client, os, random, re, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app, httpapi

def read(name):
    with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: return fh.read()
HTML, JS, CSS = read("index.html"), read("app.js"), read("style.css")
def sha(text): return "'sha256-%s'" % base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode()

class FramePolicy(unittest.TestCase):
    P = staticmethod(httpapi.frame_policy)
    def test_the_default_is_this_site_only(self):
        for empty in ("", "  ", None): self.assertEqual(self.P(empty), ("'self'", "SAMEORIGIN", []))
    def test_keywords_with_or_without_quotes(self):
        for v in ("self", "'self'", "SELF"): self.assertEqual(self.P(v)[:2], ("'self'", "SAMEORIGIN"))
        for v in ("none", "'none'", "None"): self.assertEqual(self.P(v)[:2], ("'none'", "DENY"))
    def test_origins_and_lists(self):
        self.assertEqual(self.P("https://ha.lan:8123")[:2], ("https://ha.lan:8123", None))
        self.assertEqual(self.P("https://ha.lan:8123, http://homepage.lan  https://*.example.com")[:2], ("https://ha.lan:8123 http://homepage.lan https://*.example.com", None))
        self.assertEqual(self.P("self https://a.example")[:2], ("'self' https://a.example", None))
        self.assertEqual(self.P("http://[::1]:8080")[:2], ("http://[::1]:8080", None)); self.assertEqual(self.P("https://a.lan https://a.lan")[0], "https://a.lan")
    def test_anyone_and_none_win_over_a_list(self):
        self.assertEqual(self.P("*")[:2], ("*", None)); self.assertEqual(self.P("none https://a.lan")[:2], ("'none'", "DENY")); self.assertEqual(self.P("* https://a.lan")[:2], ("*", None))
    def test_x_frame_options_only_where_it_can_say_the_same_thing(self):      # a list cannot be expressed; sending SAMEORIGIN next to it would contradict the CSP
        self.assertIsNone(self.P("self https://a.example")[1]); self.assertIsNone(self.P("*")[1]); self.assertEqual(self.P("self")[1], "SAMEORIGIN")
    def test_a_mistake_anywhere_ignores_the_whole_setting_not_half_of_it(self):
        for bad in ("evil; script-src *", "https://a.lan 'unsafe-inline'", "https://a.lan https://typo..lan:x", "javascript:alert(1)", "https://a.lan\r\nX-Evil: 1", "* ;", "https://a.lan:99999x", "data:text/html,x", "ftp//a.lan"):
            sources, xfo, rejected = self.P(bad); self.assertEqual((sources, xfo), ("'self'", "SAMEORIGIN"), bad); self.assertTrue(rejected, bad)
    def test_whatever_is_given_the_result_is_always_safe_to_put_in_a_header(self):
        rnd = random.Random(7); atoms = ["self", "none", "*", "'self'", "https://a.lan", "http://b.lan:81", "https://*.c.lan", ";", "\r\n", "'unsafe-inline'", "x", "*.a", ",", " ", "'", '"', "http://", "https://a.lan;", "%0d", "\\", "\x00"]
        ok = re.compile(r"^(\*|'none'|(?:'self'|" + httpapi._FRAME_ORIGIN.pattern.strip("^$") + r")(?: (?:'self'|" + httpapi._FRAME_ORIGIN.pattern.strip("^$") + r"))*)$")
        for _ in range(4000):
            v = "".join(rnd.choice(atoms) + rnd.choice(["", " ", ",", " , "]) for _ in range(rnd.randint(1, 5))); sources = self.P(v)[0]
            self.assertRegex(sources, ok, v); self.assertFalse(set(sources) & set(";\r\n,\"\x00\\"), v)

class PageCSP(unittest.TestCase):
    def test_the_real_pages_inline_script_is_allowed_by_its_hash_and_nothing_else_inline(self):
        bodies = [b for b in re.findall(r"<script>(.*?)</script>", HTML, re.S) if b.strip()]
        self.assertEqual(len(bodies), 1); self.assertEqual(httpapi.inline_script_hashes(HTML.encode("utf-8")), [sha(bodies[0])])
    def test_the_hash_covers_the_exact_text_so_any_edit_changes_it(self):
        a = httpapi.inline_script_hashes(b"<script>var a=1</script>"); b = httpapi.inline_script_hashes(b"<script>var a=2</script>"); c = httpapi.inline_script_hashes(b"<script>var a=1 </script>")
        self.assertEqual(len({a[0], b[0], c[0]}), 3); self.assertEqual(a, [sha("var a=1")])
    def test_what_is_and_is_not_hashed(self):
        page = b'<script src="/app.js"></script><SCRIPT>x()</SCRIPT><script type="module">y()</script><script defer src="/z.js"></script><script>  </script><script src = "/q.js">w()</script>'
        self.assertEqual(httpapi.inline_script_hashes(page), [sha("x()"), sha("y()")])
    def test_the_policy_never_allows_inline_script_or_eval_or_other_hosts(self):
        csp = httpapi.page_csp(HTML.encode("utf-8")); script = re.search(r"script-src ([^;]*)", csp).group(1)
        for bad in ("'unsafe-inline'", "'unsafe-eval'", "*", "data:", "http:", "https:", "blob:"): self.assertNotIn(bad, script.split())
        self.assertTrue(script.startswith("'self' 'sha256-")); self.assertEqual(len(script.split()), 2)
    def test_styles_may_be_inline_only_as_attributes(self):
        csp = httpapi.page_csp(HTML.encode("utf-8")); self.assertRegex(csp, r"(?:^|; )style-src 'self'(?:;|$)"); self.assertIn("style-src-attr 'unsafe-inline'", csp)
        self.assertNotRegex(csp, r"style-src[^;-]*unsafe-inline")                            # not on style-src itself: no <style> elements
    def test_the_other_directives(self):
        csp = httpapi.page_csp(b"<p>"); parts = dict(p.split(" ", 1) for p in csp.split("; "))
        self.assertEqual({k: parts[k] for k in ("default-src", "img-src", "connect-src", "object-src", "base-uri", "form-action", "frame-ancestors")},
                         {"default-src": "'self'", "img-src": "'self'", "connect-src": "'self'", "object-src": "'none'", "base-uri": "'none'", "form-action": "'none'", "frame-ancestors": "'self'"})
        self.assertEqual(httpapi.page_csp(b"<p>", "https://ha.lan").split("; ")[-1], "frame-ancestors https://ha.lan")
    def test_header_values_cannot_be_split(self): self.assertNotRegex(httpapi.page_csp(HTML.encode("utf-8"), "'self'"), r"[\r\n]")

class PageStaysCompatible(unittest.TestCase):
    """A policy violation only shows up in a browser, so guard here against the constructs it would block."""
    def test_no_inline_event_handlers(self):
        self.assertNotRegex(HTML, r"(?i)\son[a-z]+\s*=\s*[\"']"); self.assertNotRegex(JS, r"(?i)<[a-z][^>]*\son(?:click|change|input|submit|load|error|keydown|keyup|mouse\w*|pointer\w*|focus|blur)\s*=")
    def test_no_javascript_urls_eval_or_string_timers(self):
        self.assertNotRegex(HTML + JS, r"javascript:"); self.assertNotRegex(JS, r"\beval\s*\(|\bnew\s+Function\s*\(|set(?:Timeout|Interval)\(\s*[\"'`]|document\.write")
    def test_no_style_elements_and_no_style_set_through_the_attribute_api(self):
        self.assertNotIn("<style", HTML.lower()); self.assertNotRegex(JS, r"(?i)createElement\(\s*['\"]style|<style|setAttribute\(\s*['\"]style|insertAdjacentHTML\([^)]*<style")
    def test_nothing_is_loaded_from_another_origin(self):
        self.assertNotRegex(HTML, r"(?:src|href|action)=\"(?:https?:)?//"); self.assertNotRegex(CSS, r"url\(\s*[\"']?(?:https?:)?//|@import")
        self.assertNotRegex(JS, r"fetch\(\s*['\"`](?:https?:)?//|new (?:WebSocket|EventSource)\(|importScripts|\.src\s*=\s*['\"`]https?:")
    def test_the_only_form_is_the_password_dialog_and_the_script_cancels_its_submission(self):
        # the policy says form-action 'none': a real submission would be blocked (and would reload the page anyway)
        self.assertEqual(re.findall(r"<form\b[^>]*>", HTML), ['<form id="pwForm">']); self.assertIn("$('pwForm').onsubmit=e=>{e.preventDefault();", JS)
    def test_no_base_plugins_or_frames(self): self.assertNotRegex(HTML, r"(?i)<(?:base|object|embed|applet|iframe)\b")
    def test_inline_style_attributes_are_the_reason_for_style_src_attr(self):     # if they are ever all removed, style-src-attr can go too
        self.assertTrue(re.search(r'\sstyle="', HTML) or re.search(r"style=\\?[\"']", JS))
    def test_scripts_are_the_one_external_file_plus_the_theme_script(self): self.assertEqual(len(re.findall(r"<script\b", HTML)), 2)

class OnEveryResponse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]; threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self): mock.patch.object(app, "poll_age", return_value=0.0).start(); self.addCleanup(mock.patch.stopall)   # no poller runs here, so /healthz would go stale
    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request(method, path, body=body, headers=headers or {}); r = c.getresponse(); data = r.read(); h = dict(r.getheaders()); c.close(); return r.status, h, data
    J = {"Content-Type": "application/json"}
    CASES = [("GET", "/", None, None, 200), ("GET", "/index.html", None, None, 200), ("GET", "/app.js", None, None, 200), ("GET", "/style.css", None, None, 200), ("GET", "/favicon.svg", None, None, 200),
             ("GET", "/icon.svg", None, None, 200), ("GET", "/api/status", None, None, 200), ("GET", "/api/history?range=1h", None, None, 200), ("GET", "/api/history?range=9h", None, None, 400),
             ("GET", "/api/events", None, None, 200), ("GET", "/healthz", None, None, 200), ("GET", "/nope", None, None, 404), ("GET", "/static/app.js", None, None, 404),
             ("POST", "/api/events/clear", "{}", {}, 415), ("POST", "/api/events/clear", "{}", {**J, "Sec-Fetch-Site": "cross-site"}, 403), ("POST", "/api/clients/clear", "{}", J, 404),
             ("POST", "/api/sources/name", "not json", J, 400)]
    def test_every_kind_of_response_carries_the_two_headers(self):
        for method, path, body, hdrs, expect in self.CASES:
            st, h, _ = self.call(method, path, body, hdrs); self.assertEqual(st, expect, (method, path))
            self.assertEqual(h.get("X-Content-Type-Options"), "nosniff", (method, path)); self.assertEqual(h.get("Referrer-Policy"), "no-referrer", (method, path))
    def test_only_the_page_gets_a_content_security_policy(self):
        for method, path, body, hdrs, expect in self.CASES:
            has = "Content-Security-Policy" in self.call(method, path, body, hdrs)[1]; self.assertEqual(has, path in ("/", "/index.html"), (method, path))
    def test_the_policy_on_the_wire_matches_the_page_that_is_served(self):
        st, h, page = self.call("GET", "/"); self.assertEqual(h["Content-Security-Policy"], httpapi.page_csp(page, app.FRAME_SOURCES))
        self.assertEqual(re.search(r"'sha256-[^']+'", h["Content-Security-Policy"]).group(0), sha(re.search(r"<script>(.*?)</script>", page.decode("utf-8"), re.S).group(1)))
    def test_framing_follows_the_setting(self):
        for sources, xfo, expect_xfo in (("'self'", "SAMEORIGIN", "SAMEORIGIN"), ("'none'", "DENY", "DENY"), ("https://ha.lan:8123", None, None)):
            with mock.patch.object(app, "FRAME_SOURCES", sources), mock.patch.object(app, "FRAME_XFO", xfo):
                h = self.call("GET", "/")[1]; self.assertIn("frame-ancestors " + sources, h["Content-Security-Policy"]); self.assertEqual(h.get("X-Frame-Options"), expect_xfo)
    def test_nothing_else_about_the_responses_changed(self):
        st, h, body = self.call("GET", "/app.js"); self.assertEqual((h["Content-Type"], h["Cache-Control"], int(h["Content-Length"])), ("text/javascript; charset=utf-8", "no-store", len(body)))
        self.assertEqual(self.call("GET", "/favicon.svg")[1]["Cache-Control"], "public, max-age=86400"); self.assertEqual(self.call("GET", "/healthz")[2], b"ok")

class Setting(unittest.TestCase):
    def run_app(self, value):
        env = {**os.environ, "DATA_DIR": tempfile.mkdtemp(), "PYTHONDONTWRITEBYTECODE": "1"}; env.pop("ALLOWED_FRAME_ANCESTORS", None)
        if value is not None: env["ALLOWED_FRAME_ANCESTORS"] = value
        return subprocess.run([sys.executable, "-c", "import app; print(app.FRAME_SOURCES, '|', app.FRAME_XFO)"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    def test_unset_means_this_site_only(self): r = self.run_app(None); self.assertEqual(r.stdout.strip(), "'self' | SAMEORIGIN"); self.assertNotIn("ALLOWED_FRAME_ANCESTORS", r.stderr)
    def test_a_good_value_is_used(self): self.assertEqual(self.run_app("https://ha.lan:8123 http://homepage.lan").stdout.strip(), "https://ha.lan:8123 http://homepage.lan | None")
    def test_a_bad_value_is_ignored_and_the_log_says_so(self):
        r = self.run_app("evil; script-src *"); self.assertEqual(r.stdout.strip(), "'self' | SAMEORIGIN"); self.assertIn("ALLOWED_FRAME_ANCESTORS ignored, using 'self'", r.stderr); self.assertIn("'evil;'", r.stderr)

if __name__ == "__main__": unittest.main()
