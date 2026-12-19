"""Version in the footer: set by the release workflow from the git tag, passed through the Dockerfile, served in /api/status."""
import http.client, json, os, re, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app


def version_with(**env):
    """app.VERSION as computed in a fresh interpreter with these environment variables."""
    e = {k: v for k, v in os.environ.items() if k not in ("APP_VERSION", "GIT_SHA", "GIT_REPO")}
    e.update(DATA_DIR=tempfile.mkdtemp(), **env)
    out = subprocess.run([sys.executable, "-c", f"import sys, json; sys.path.insert(0, {ROOT!r}); import app; print(json.dumps(app.VERSION))"],
                         capture_output=True, text=True, env=e, check=True).stdout
    return json.loads(out)


class FromEnvironment(unittest.TestCase):
    def test_a_plain_build_is_dev(self): self.assertEqual(version_with(), {"version": "dev", "commit": "", "repo": ""})
    def test_tag_build(self):
        self.assertEqual(version_with(APP_VERSION="v1.4.0", GIT_SHA="A1B2C3D4E5F60718293A4B5C6D7E8F9012345678", GIT_REPO="ameer1234567890/homelab-ntp"),
                         {"version": "v1.4.0", "commit": "a1b2c3d", "repo": "ameer1234567890/homelab-ntp"})
    def test_manual_build_shows_dev_and_commit(self): self.assertEqual(version_with(APP_VERSION="dev-a1b2c3d")["version"], "dev-a1b2c3d")
    def test_prerelease_and_build_metadata_tags_are_accepted(self):
        for t in ("1.4.0-rc.1", "v2.0.0+build.5", "2026.12"): self.assertEqual(version_with(APP_VERSION=t)["version"], t)
    def test_hostile_or_malformed_values_are_dropped_not_shown(self):
        v = version_with(APP_VERSION='<script>alert(1)</script>', GIT_SHA="not-hex!", GIT_REPO="a b/../../c")
        self.assertEqual(v, {"version": "dev", "commit": "", "repo": ""})
        self.assertEqual(version_with(APP_VERSION="v1 .0")["version"], "dev"); self.assertEqual(version_with(APP_VERSION="x" * 200)["version"], "dev")
        self.assertEqual(version_with(GIT_SHA="abc")["commit"], "")                      # too short to be a commit id
    def test_blank_values(self): self.assertEqual(version_with(APP_VERSION="  ", GIT_SHA="", GIT_REPO=" ")["version"], "dev")


class Served(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def test_status_includes_the_version(self):
        v = {"version": "v9.9.9", "commit": "abc1234", "repo": "o/r"}
        with mock.patch.object(app, "VERSION", v):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); c.request("GET", "/api/status"); d = json.loads(c.getresponse().read()); c.close()
        self.assertEqual(d["version"], v)
    def test_the_page_has_a_footer_that_the_script_fills_in(self):
        with open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8") as fh: html = fh.read()
        with open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8") as fh: js = fh.read()
        self.assertIn('<footer id="foot" hidden>', html); self.assertIn("renderVersion(d.version)", js)


class BuildWiring(unittest.TestCase):
    """The version only reaches the footer if the workflow, the Dockerfile and the app agree on the names."""
    def read(self, *p):
        with open(os.path.join(ROOT, *p), encoding="utf-8") as fh: return fh.read()
    def test_dockerfile_takes_build_args_after_the_copy_layers_so_the_cache_survives_a_new_tag(self):
        d = self.read("Dockerfile")
        for a in ("APP_VERSION", "GIT_SHA", "GIT_REPO"):
            self.assertRegex(d, rf"(?m)^ARG {a}=")
            self.assertIn(f"{a}=${a}", d)
        self.assertGreater(d.index("ARG APP_VERSION"), d.rindex("COPY "))
        self.assertRegex(d, r"(?m)^ARG APP_VERSION=dev$")
    def test_base_image_is_a_specific_alpine_release_and_every_installed_package_is_still_used(self):
        d = self.read("Dockerfile")
        self.assertRegex(d, r"(?m)^FROM alpine:3\.\d+$")                                  # a release, never latest/edge, so builds are repeatable
        for pkg in ("python3", "chrony", "gpsd"): self.assertRegex(d, rf"apk add --no-cache[^\n]*\b{pkg}\b")
    def test_workflow_passes_the_tag_and_commit(self):
        w = self.read(".github", "workflows", "build.yml")
        for a in ("APP_VERSION=${{ steps.ver.outputs.version }}", "GIT_SHA=${{ github.sha }}", "GIT_REPO=${{ github.repository }}", "labels: ${{ steps.meta.outputs.labels }}"):
            self.assertIn(a, w)
        self.assertIn('GITHUB_REF_TYPE', w); self.assertIn("dev-${GITHUB_SHA::7}", w)
        self.assertLess(w.index("id: ver"), w.index("build-push-action"))
    def test_every_build_arg_the_workflow_sends_is_read_by_the_app(self):
        a = self.read("app.py")
        for name in ("APP_VERSION", "GIT_SHA", "GIT_REPO"): self.assertIn(f'"{name}"', a)
