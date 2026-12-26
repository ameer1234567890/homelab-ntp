"""gzip for text responses: negotiation, what is and is not compressed, and that nothing else about the responses changes."""
import base64, gzip, hashlib, http.client, json, os, re, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app, demodata, events, httpapi, served
from sourcehistory import SourceHistory

class AcceptEncoding(unittest.TestCase):
    CASES = [(None, False), ("", False), ("gzip", True), ("GZIP", True), ("x-gzip", True), ("gzip, deflate, br", True), ("br", False), ("identity", False), ("deflate", False),
             ("gzip;q=0", False), ("gzip;q=0.0", False), ("gzip;Q=0", False), ("gzip;level=1;q=0", False), ("gzip;q=0.5", True), ("deflate, gzip;q=0.5", True), ("gzip ; q = 1", True),
             ("identity;q=1, gzip;q=0.001", True), ("*", True), ("*;q=0", False), ("gzip;q=0, *;q=1", False), ("gzip, *;q=0", True), ("br, *", True),
             ("gzip;q=abc", False), ("gzip;q=1.2.3", False), ("gzip;q=", False), ("*;q=abc", False), (",,,", False), ("gzip,", True)]
    def test_the_table(self):
        for header, expected in self.CASES: self.assertEqual(httpapi.accepts_gzip(header), expected, header)

class WhatGetsCompressed(unittest.TestCase):
    TEXT = (b"The quick brown fox jumps over the lazy dog. " * 40)
    def test_text_types_are_compressed_and_round_trip(self):
        for ctype in ("text/html; charset=utf-8", "text/css; charset=utf-8", "text/javascript; charset=utf-8", "application/json", "image/svg+xml", "TEXT/PLAIN", "Application/JSON"):
            out, packed = httpapi.gzip_if_useful(self.TEXT, ctype, "gzip"); self.assertTrue(packed, ctype); self.assertLess(len(out), len(self.TEXT)); self.assertEqual(gzip.decompress(out), self.TEXT)
    def test_images_and_binary_are_left_alone(self):
        for ctype in ("image/png", "image/x-icon", "image/vnd.microsoft.icon", "application/octet-stream", "font/woff2"):
            self.assertEqual(httpapi.gzip_if_useful(self.TEXT, ctype, "gzip"), (self.TEXT, False), ctype)
    def test_small_bodies_are_left_alone_and_the_threshold_is_exact(self):
        self.assertEqual(httpapi.gzip_if_useful(b"ok", "text/plain", "gzip"), (b"ok", False))
        below, at = b"a" * (httpapi.MIN_COMPRESS - 1), b"a" * httpapi.MIN_COMPRESS
        self.assertFalse(httpapi.gzip_if_useful(below, "text/plain", "gzip")[1]); self.assertTrue(httpapi.gzip_if_useful(at, "text/plain", "gzip")[1])
    def test_only_for_a_client_that_accepts_it(self):
        for header in (None, "", "identity", "br", "gzip;q=0"): self.assertEqual(httpapi.gzip_if_useful(self.TEXT, "text/plain", header), (self.TEXT, False), header)
    def test_a_result_that_would_be_larger_is_never_sent(self):
        noise = os.urandom(3000); out, packed = httpapi.gzip_if_useful(noise, "text/plain", "gzip"); self.assertEqual((out, packed), (noise, False))
    def test_the_same_input_always_gives_the_same_bytes_and_no_timestamp(self):
        a = httpapi.gzip_if_useful(self.TEXT, "text/plain", "gzip")[0]; b = httpapi.gzip_if_useful(self.TEXT, "text/plain", "gzip")[0]
        self.assertEqual(a, b); self.assertEqual(a[4:8], b"\0\0\0\0")                      # the gzip header's modification time is 0
    def test_what_is_compressible(self):
        self.assertTrue(all(httpapi.compressible(t) for t in ("text/html", "application/json", "image/svg+xml", "text/javascript; charset=utf-8")))
        self.assertFalse(any(httpapi.compressible(t) for t in ("image/png", "image/x-icon", "application/octet-stream")))

class OverHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]; threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        hist = app.History(None, 10); demodata.seed_demo_history(hist); srcs = SourceHistory(None); demodata.seed_demo_source_history(srcs); sv = served.Served(None); demodata.seed_demo_served(sv)
        log = events.EventLog(None); demodata.seed_demo_events(log); ch, g = demodata.demo(True, app.GNSS)
        for p in (mock.patch.object(app, "EVENTS", log), mock.patch.object(app, "HISTORY", hist), mock.patch.object(app, "SRCHIST", srcs), mock.patch.object(app, "SERVED", sv), mock.patch.dict(app.state, {"chrony": ch, "gps": g, "error": None})): p.start()
        mock.patch.object(app, "poll_age", return_value=0.0).start()   # no poller runs here, so /healthz would go stale
    def tearDown(self): mock.patch.stopall()
    def get(self, path, accept=None, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request(method, path, headers={"Accept-Encoding": accept} if accept is not None else {})
        r = c.getresponse(); body = r.read(); h = dict(r.getheaders()); c.close(); return r.status, h, body
    TEXT = ["/", "/app.js", "/style.css", "/icon.svg", "/favicon.svg", "/api/status", "/api/history?range=24h", "/api/source-history?range=24h", "/api/request-rate?range=30d", "/api/events?limit=500"]
    def test_every_large_text_response_is_gzipped_and_round_trips(self):
        for path in self.TEXT:
            plain = self.get(path); st, h, body = self.get(path, "gzip, deflate, br")
            self.assertEqual(st, 200, path); self.assertGreaterEqual(len(plain[2]), httpapi.MIN_COMPRESS, f"{path} is too small for this test to mean anything")
            self.assertEqual(h.get("Content-Encoding"), "gzip", path); self.assertEqual(int(h["Content-Length"]), len(body), path); self.assertLess(len(body), len(plain[2]) * 0.6, path)
            self.assertEqual(h["Content-Type"], plain[1]["Content-Type"], path); self.assertIn("Accept-Encoding", h["Vary"], path)
            unpacked = gzip.decompress(body)
            if path.startswith("/api/"): self.assertEqual(set(json.loads(unpacked)), set(json.loads(plain[2])), path)         # (live data: compare the shape)
            else: self.assertEqual(unpacked, plain[2], path)                                                                  # static: byte for byte
    def test_without_the_header_nothing_changes_except_vary(self):
        for path in self.TEXT:
            st, h, body = self.get(path); self.assertNotIn("Content-Encoding", h, path); self.assertEqual(int(h["Content-Length"]), len(body), path); self.assertIn("Accept-Encoding", h["Vary"], path)
    def test_a_refusal_is_respected(self):
        for accept in ("identity", "gzip;q=0", "br", "deflate"): self.assertNotIn("Content-Encoding", self.get("/app.js", accept)[1], accept)
    def test_images_and_tiny_responses_are_never_gzipped_and_have_no_vary_when_not_text(self):
        for path in ("/favicon.ico", "/apple-touch-icon.png"):
            h = self.get(path, "gzip")[1]; self.assertNotIn("Content-Encoding", h, path); self.assertNotIn("Vary", h, path)
        st, h, body = self.get("/healthz", "gzip"); self.assertEqual((body, h.get("Content-Encoding")), (b"ok", None))
        st, h, body = self.get("/api/history?range=9h", "gzip"); self.assertEqual(st, 400); self.assertNotIn("Content-Encoding", h); self.assertIn("Accept-Encoding", h["Vary"])    # a small error body
    def test_the_other_headers_are_untouched_on_compressed_responses(self):
        for path in ("/", "/app.js", "/style.css", "/api/status"):
            h = self.get(path, "gzip")[1]; self.assertEqual(h["X-Content-Type-Options"], "nosniff"); self.assertEqual(h["Referrer-Policy"], "no-referrer"); self.assertEqual(h["Cache-Control"], "no-store")
        self.assertEqual(self.get("/icon.svg", "gzip")[1]["Cache-Control"], "public, max-age=86400")                              # still cacheable, and now correctly varied
    def test_the_pages_policy_hash_is_of_the_uncompressed_page(self):
        st, h, body = self.get("/", "gzip"); page = gzip.decompress(body)
        inline = re.search(rb"<script>(.*?)</script>", page, re.S).group(1)
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(inline).digest()).decode(), h["Content-Security-Policy"])
        self.assertEqual(h["Content-Security-Policy"], httpapi.page_csp(page, app.FRAME_SOURCES))
    def test_the_savings_are_what_the_readme_says(self):
        wire = sum(len(self.get(p, "gzip")[2]) for p in ("/", "/style.css", "/app.js")); plain = sum(len(self.get(p)[2]) for p in ("/", "/style.css", "/app.js"))
        self.assertGreater(plain, 70_000); self.assertLess(wire, plain * 0.4)
    def test_post_responses_work_too(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("POST", "/api/events/clear", body="{}", headers={"Content-Type": "application/json", "Accept-Encoding": "gzip"})
        r = c.getresponse(); body = r.read(); c.close(); self.assertEqual(r.status, 200); self.assertEqual(r.getheader("Content-Encoding"), None); self.assertIn("cleared", json.loads(body))      # small: sent as is

class Docs(unittest.TestCase):
    def test_the_readme_states_the_threshold_the_code_uses(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh: readme = fh.read()
        self.assertIn(f"responses under {httpapi.MIN_COMPRESS} bytes", readme); self.assertIn("**Compression.**", readme)

if __name__ == "__main__": unittest.main()
