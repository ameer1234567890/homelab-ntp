"""Icon assets: every served file exists and really is the format its content type claims."""
import os, struct, sys, tempfile, unittest
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app
import httpapi

class Assets(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(httpapi.STATIC, name), "rb") as fh: return fh.read()
    def test_every_whitelisted_asset_exists_with_matching_format(self):
        for path, (name, ctype) in httpapi.ASSETS.items():
            data = self.read(name); self.assertTrue(data, path)
            if ctype == "image/png": self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", path)
            if ctype == "image/svg+xml": self.assertIn(b"<svg", data); self.assertIn(b"</svg>", data)
            if ctype == "image/x-icon": self.assertEqual(data[:4], b"\x00\x00\x01\x00", path)
    def test_png_sizes(self):
        for name, px in (("apple-touch-icon.png", 180), ("icon-512.png", 512)):
            self.assertEqual(struct.unpack(">II", self.read(name)[16:24]), (px, px), name)
    def test_ico_has_16_32_48_frames_inside_the_file(self):
        d = self.read("favicon.ico"); n = struct.unpack("<H", d[4:6])[0]; sizes = []
        for i in range(n):
            e = d[6 + 16 * i: 22 + 16 * i]; w, size, off = e[0], struct.unpack("<I", e[8:12])[0], struct.unpack("<I", e[12:16])[0]
            self.assertLessEqual(off + size, len(d)); self.assertEqual(d[off:off + 8], b"\x89PNG\r\n\x1a\n"); sizes.append(w)
        self.assertEqual(sizes, [16, 32, 48])
    def test_page_links_only_to_assets_that_are_served(self):
        html = self.read("index.html").decode()
        import re
        for href in re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]+)"', html) + re.findall(r'class="logo" src="([^"]+)"', html):
            self.assertIn(href, httpapi.ASSETS, href)
    def test_unknown_paths_are_not_in_whitelist(self):
        for p in ("/app.py", "/static/index.html", "/../app.py", "/Dockerfile"): self.assertNotIn(p, httpapi.ASSETS)

if __name__ == "__main__": unittest.main()
