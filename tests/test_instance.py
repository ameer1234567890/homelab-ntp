"""INSTANCE_NAME: reaches the page through /api/status and names the installation in alerts."""
import os, subprocess, sys, tempfile, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

class InstanceName(unittest.TestCase):
    """The setting is read at import time, so each case uses a fresh interpreter."""
    def names(self, **env):
        base = {k: v for k, v in os.environ.items() if k not in ("INSTANCE_NAME", "ALERT_NAME")}
        code = "import app, socket; print(repr((app.state['instance'], app.ALERTS.name == socket.gethostname(), app.ALERTS.name)))"
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**base, "DATA_DIR": tempfile.mkdtemp(), **env}, capture_output=True, text=True, timeout=60, check=True).stdout
        return eval(out)
    def test_unset_keeps_the_hostname_in_alerts_and_nothing_on_the_page(self): self.assertEqual(self.names()[:2], ("", True))
    def test_it_names_the_page_and_the_alerts(self): self.assertEqual(self.names(INSTANCE_NAME="attic")[::2], ("attic", "attic"))
    def test_alert_name_still_wins_in_alerts(self): self.assertEqual(self.names(INSTANCE_NAME="attic", ALERT_NAME="ntp-1")[::2], ("attic", "ntp-1"))
    def test_whitespace_is_tidied_and_length_capped(self):
        self.assertEqual(self.names(INSTANCE_NAME="  the \n attic  ")[0], "the attic"); self.assertEqual(self.names(INSTANCE_NAME="x" * 99)[0], "x" * 40)

if __name__ == "__main__": unittest.main()
