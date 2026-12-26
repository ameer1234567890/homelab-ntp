"""The bundled config/chrony.conf: rate limiting is on, with values chrony accepts."""
import os, shutil, subprocess, unittest

CONF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "chrony.conf")

def directives(name):
    with open(CONF) as fh: lines = [l.split() for l in fh if l.strip() and not l.lstrip().startswith("#")]
    return [l[1:] for l in lines if l[0].lower() == name]

class Allow(unittest.TestCase):
    def test_serves_both_ipv4_and_ipv6(self):
        got = [w[0] for w in directives("allow")]; self.assertIn("0.0.0.0/0", got); self.assertIn("::/0", got)

class RateLimit(unittest.TestCase):
    def test_exactly_one_ratelimit_directive(self): self.assertEqual(len(directives("ratelimit")), 1)
    def test_its_options_are_in_chronys_documented_ranges(self):
        words = directives("ratelimit")[0]; opts = dict(zip(words[::2], words[1::2]))
        self.assertLessEqual(set(opts), {"interval", "burst", "leak"}); self.assertEqual(len(words) % 2, 0)
        if "interval" in opts: self.assertTrue(-19 <= int(opts["interval"]) <= 12)    # a power of 2, in seconds
        if "burst" in opts: self.assertTrue(1 <= int(opts["burst"]) <= 255)
        if "leak" in opts: self.assertTrue(1 <= int(opts["leak"]) <= 4)                # 4 would answer only 1 in 16 excess requests
    def test_it_is_not_so_strict_that_a_shared_address_is_cut_off(self):
        words = directives("ratelimit")[0]; opts = dict(zip(words[::2], words[1::2]))
        self.assertLessEqual(int(opts.get("interval", 3)), 3)       # chrony's default is 3 (one per 8 s); higher would be stricter than that
        self.assertGreaterEqual(int(opts.get("burst", 8)), 8)       # at least chrony's default, so iburst clients are not dropped
    @unittest.skipUnless(shutil.which("chronyd"), "chronyd is not installed: the config was only checked by the tests above")
    def test_chronyd_itself_accepts_the_whole_file(self):
        # fed on stdin: where AppArmor confines chronyd (GitHub's Ubuntu runners), it may not open a file in the checkout
        with open(CONF) as fh: r = subprocess.run(["chronyd", "-p", "-f", "/dev/stdin"], input=fh.read(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertIn("ratelimit", r.stdout)

if __name__ == "__main__": unittest.main()
