"""The dashboard's port is stated in several places; they must agree (the image's default everywhere, compose's explicit override everywhere)."""
import os, re, subprocess, sys, tempfile, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh: return fh.read()
DOCKERFILE, COMPOSE, README, APP = read("Dockerfile"), read("docker-compose.yml"), read("README.md"), read("app.py")
CONFIG_DOC = read("docs/configuration.md")

def one(pattern, text, what):
    found = re.findall(pattern, text)
    assert len(found) == 1, f"{what}: expected one match of {pattern!r}, found {found}"
    return int(found[0])

class Image(unittest.TestCase):
    env = one(r"(?m)^ENV\b[^\n]*\bPORT=(\d+)", DOCKERFILE, "ENV PORT in the Dockerfile")
    def test_the_port_the_image_advertises_is_the_port_it_listens_on(self):
        exposed = [int(p) for p in re.findall(r"(\d+)/tcp", " ".join(re.findall(r"(?m)^EXPOSE\b([^\n]*)", DOCKERFILE)))]
        self.assertEqual(exposed, [self.env], "EXPOSE lists the dashboard's TCP port, which must be the default PORT")
    def test_the_health_check_falls_back_to_the_same_port(self):
        self.assertEqual(one(r"environ\.get\('PORT','(\d+)'\)", DOCKERFILE, "health check fallback"), self.env)
    def test_the_application_default_is_the_same_port(self):
        self.assertEqual(one(r'os\.environ\.get\("PORT", (\d+)\)', APP, "PORT default in app.py"), self.env)
        env = {k: v for k, v in os.environ.items() if k != "PORT"}; env.update(DATA_DIR=tempfile.mkdtemp(), PYTHONDONTWRITEBYTECODE="1")
        out = subprocess.run([sys.executable, "-c", "import app; print(app.PORT)"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), str(self.env), out.stderr)                    # what it really uses, not only what the source says

class Compose(unittest.TestCase):
    port = one(r"(?m)^\s*-\s*PORT=(\d+)\s*$", COMPOSE, "PORT in docker-compose.yml")
    def test_the_published_port_is_the_port_the_dashboard_is_told_to_use(self):
        mappings = re.findall(r"(?m)^\s*-\s*(\d+):(\d+)\s*$", COMPOSE)                    # the TCP mapping (the NTP one ends in /udp and does not match)
        self.assertEqual(mappings, [(str(self.port), str(self.port))], "host and container port must both be PORT")

class Docs(unittest.TestCase):
    def test_the_docs_state_both_defaults_correctly(self):
        image, compose = Image.env, Compose.port
        self.assertIn(f"| `PORT` | `{image}` (image) / `{compose}` (compose) |", CONFIG_DOC)
        self.assertIn(f"`http://<host>:{compose}`", README)                                  # the quick start is the compose one

if __name__ == "__main__": unittest.main()
