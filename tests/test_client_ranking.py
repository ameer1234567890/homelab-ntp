"""The clients table shows the busiest clients, not the first rows chrony happens to list."""
import http.client, json, os, re, shutil, subprocess, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import app

def client(host, ntp, drops=0, last=5): return dict(host=host, ntp=ntp, drops=drops, last=last)

class Busiest(unittest.TestCase):
    def hosts(self, cl, **kw): return [c["host"] for c in app.busiest(cl, **kw)]
    def test_most_requests_first(self): self.assertEqual(self.hosts([client("a", 5), client("b", 500), client("c", 50)]), ["b", "c", "a"])
    def test_ties_go_to_more_drops_then_more_recent_then_address(self):
        cl = [client("d", 10, 0, 9), client("c", 10, 0, 2), client("b", 10, 3, 99), client("a", 10, 0, 2)]
        self.assertEqual(self.hosts(cl), ["b", "a", "c", "d"])
    def test_a_client_never_heard_from_sorts_after_one_that_was(self): self.assertEqual(self.hosts([client("a", 1, 0, None), client("b", 1, 0, 400)]), ["b", "a"])
    def test_only_the_limit_is_returned(self): self.assertEqual(self.hosts([client(f"h{i}", i) for i in range(10)], limit=3), ["h9", "h8", "h7"])
    def test_the_default_limit_is_50(self): self.assertEqual(len(app.busiest([client(f"h{i}", i) for i in range(120)])), 50)
    def test_the_input_is_not_modified_and_empty_is_fine(self):
        cl = [client("a", 1), client("b", 2)]; app.busiest(cl); self.assertEqual([c["host"] for c in cl], ["a", "b"]); self.assertEqual(app.busiest([]), [])
    def test_the_same_input_always_gives_the_same_order(self):
        cl = [client(f"10.0.0.{i}", 7, 0, 3) for i in range(30)]; self.assertEqual(self.hosts(cl), self.hosts(list(reversed(cl))))

class Status(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self):
        d = tempfile.mkdtemp()
        mock.patch.object(app, "NAMES_FILE", os.path.join(d, "n.json")).start(); mock.patch.object(app, "BASELINES_FILE", os.path.join(d, "b.json")).start()
        mock.patch.object(app, "DEMO", False).start(); mock.patch.object(app, "log").start()
        app.names.clear(); app.baselines.clear()
        # 120 clients, listed by chrony in an order unrelated to traffic: the busiest ones come last
        self.all = [client(f"10.1.{i // 250}.{i % 250}", 1000 - i * 5 if i % 2 else 10 + i) for i in range(120)]
        self.all.sort(key=lambda c: c["ntp"]); app.state["chrony"] = {"clients": list(self.all), "server": {"ntp_hits": 10**6}}
    def tearDown(self): mock.patch.stopall()
    def call(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
        r = c.getresponse(); data = json.loads(r.read()); c.close(); return r.status, data
    def status(self): return self.call("GET", "/api/status")[1]["chrony"]
    def expected(self, exclude=()): return [c["host"] for c in sorted((c for c in self.all if c["host"] not in exclude), key=lambda c: -c["ntp"])][:50]

    def test_the_50_busiest_are_sent_busiest_first_and_the_total_is_reported(self):
        ch = self.status(); self.assertEqual([c["host"] for c in ch["clients"]], self.expected()); self.assertEqual(ch["clients_total"], 120)
        counts = [c["ntp"] for c in ch["clients"]]; self.assertEqual(counts, sorted(counts, reverse=True))
    def test_the_old_behaviour_would_have_failed_this(self):           # the first 50 rows of chrony's list are the quietest ones here
        first50 = {c["host"] for c in self.all[:50]}; self.assertFalse(first50 & set(self.expected()[:10]))
    def test_a_deleted_client_does_not_take_one_of_the_50_places(self):
        busiest = self.expected()[0]; self.assertEqual(self.call("POST", "/api/clients/delete", {"host": busiest})[0], 200)
        ch = self.status(); hosts = [c["host"] for c in ch["clients"]]
        self.assertNotIn(busiest, hosts); self.assertEqual(hosts, self.expected(exclude=(busiest,))); self.assertEqual((len(hosts), ch["clients_total"]), (50, 119))
    def test_fewer_than_the_limit_is_all_of_them(self):
        app.state["chrony"]["clients"] = [client("a", 3), client("b", 9)]; ch = self.status()
        self.assertEqual(([c["host"] for c in ch["clients"]], ch["clients_total"]), (["b", "a"], 2))
    def test_clients_with_nothing_to_show_are_not_counted(self):
        app.state["chrony"]["clients"] = [client("a", 3), client("quiet", 0, 0)]; self.assertEqual(self.status()["clients_total"], 1)
    def test_delete_all_covers_every_client_not_just_the_first_50(self):
        with mock.patch.object(app, "chronyc", side_effect=RuntimeError("519 Client logging is not active in the daemon")): r = app.forget_all()
        self.assertEqual(r["cleared"], 120); self.assertEqual(len(app.baselines), 120)
        self.assertEqual(self.status()["clients"], []); self.assertEqual(self.status()["clients_total"], 0)

@unittest.skipUnless(shutil.which("node"), "node is not installed: the page's counter text is not run")
class Page(unittest.TestCase):
    with open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8") as _fh: html = _fh.read()
    def text(self, shown, total):
        fn = re.search(r"function clientCountText\(shown,total\)\{.*?\n.*?\}\n", self.html).group(0)
        out = subprocess.run(["node", "-e", fn + f"console.log(JSON.stringify(clientCountText({shown},{total})))"], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr); return json.loads(out.stdout)
    def test_says_how_many_there_are_when_not_all_are_shown(self): self.assertEqual(self.text(50, 4213), "50 busiest of 4213")
    def test_plain_count_when_all_are_shown(self):
        self.assertEqual(self.text(7, 7), "7 shown"); self.assertEqual(self.text(7, "undefined"), "7 shown")   # an older backend sends no total
    def test_nothing_to_say_for_an_empty_list(self): self.assertEqual(self.text(0, 0), "")
    def test_delete_all_counts_the_total_not_just_the_visible_rows(self):
        self.assertIn("Math.max((ch.clients||[]).length,ch.clients_total||0)", self.html)

if __name__ == "__main__": unittest.main()
