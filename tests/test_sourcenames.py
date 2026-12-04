"""Source naming tests (stdlib only): python3 -m unittest discover -s tests -v"""
import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alerts, app, sourcenames
from sourcenames import decorate, is_ip, join_names, provider_name


class Providers(unittest.TestCase):
    def test_known_providers(self):
        for host, want in (("time.cloudflare.com", "Cloudflare"), ("time.google.com", "Google"), ("time1.google.com", "Google"),
                           ("time.windows.com", "Microsoft"), ("time.apple.com", "Apple"), ("time-a-g.nist.gov", "NIST"), ("time.aws.com", "Amazon"),
                           ("ntp.ubuntu.com", "Ubuntu"), ("time.facebook.com", "Meta"), ("ntp.se", "Netnod"), ("ntp.aliyun.com", "Alibaba Cloud"),
                           ("ptbtime1.ptb.de", "PTB"), ("ntp.nict.go.jp", "NICT")):
            self.assertEqual(provider_name(host), want, host)
    def test_pool_and_vendor_pools(self):
        for host, want in (("pool.ntp.org", "NTP Pool"), ("us.pool.ntp.org", "NTP Pool"), ("0.us.pool.ntp.org", "NTP Pool"),
                           ("europe.pool.ntp.org", "NTP Pool"), ("2.debian.pool.ntp.org", "NTP Pool (Debian)"),
                           ("0.openwrt.pool.ntp.org", "NTP Pool (OpenWrt)"), ("fedora.pool.ntp.org", "NTP Pool (Fedora)")):
            self.assertEqual(provider_name(host), want, host)
    def test_case_and_trailing_dot(self): self.assertEqual(provider_name("Time.Cloudflare.COM."), "Cloudflare")
    def test_lookalike_domains_do_not_match(self):
        for host in ("notcloudflare.com", "cloudflare.com.evil.org", "mygoogle.com", "google.com.example", "evilpool.ntp.org.example", "xpool.ntp.org"):
            self.assertIsNone(provider_name(host), host)
    def test_unknown_ips_and_empty_are_none(self):
        for host in ("ntp.example.net", "192.168.1.1", "2606:4700::1", "GPS", "", None): self.assertIsNone(provider_name(host), host)
    def test_is_ip(self):
        for v, want in (("1.2.3.4", True), ("2606:4700:f1::1", True), ("::1", True), ("time.google.com", False), ("GPS", False), ("1.2.3", False), ("", False)):
            self.assertEqual(is_ip(v), want, v)


def row(mode, name, *rest): return [mode, "+", name, "2", "6", "377", "5"] + list(rest or ["0", "0", "0"])

class Join(unittest.TestCase):
    def test_pairs_ip_with_configured_name(self):
        ips = [row("#", "GPS"), row("^", "162.159.200.1"), row("^", "185.125.190.57"), row("^", "185.125.190.58")]
        names = [row("#", "GPS"), row("^", "time.cloudflare.com"), row("^", "us.pool.ntp.org"), row("^", "us.pool.ntp.org")]
        self.assertEqual(join_names(ips, names), {"GPS": "GPS", "162.159.200.1": "time.cloudflare.com",
                                                  "185.125.190.57": "us.pool.ntp.org", "185.125.190.58": "us.pool.ntp.org"})
    def test_source_configured_by_ip_maps_to_itself(self): self.assertEqual(join_names([row("^", "192.168.1.1")], [row("^", "192.168.1.1")]), {"192.168.1.1": "192.168.1.1"})
    def test_lists_that_do_not_line_up_are_rejected(self):
        a, b = [row("^", "1.1.1.1"), row("^", "2.2.2.2")], [row("^", "h1"), row("^", "h2")]
        self.assertIsNone(join_names(a, b[:1]))                                      # a source appeared or vanished in between
        self.assertIsNone(join_names(a, [row("^", "h1"), row("#", "h2")]))           # same count, different kind of source
        self.assertIsNone(join_names([row("#", "GPS")], [row("#", "PPS")]))          # a reference clock must keep its name
        self.assertIsNone(join_names([["^"]], [["^"]])); self.assertIsNone(join_names([["^", "x"]], [["^", "x", "y"]]))
    def test_empty(self): self.assertEqual(join_names([], []), {})


def src(name, host=None, mode="^", **kw): return {"name": name, "mode": mode, "state": "+", **({"host": host} if host else {}), **kw}

class Decorate(unittest.TestCase):
    def test_precedence_custom_provider_host_raw(self):
        out = decorate([src("162.159.200.1", "time.cloudflare.com"), src("10.0.0.5", "ntp.example.net"), src("192.168.1.1", "192.168.1.1"),
                        src("216.239.35.0", "time.google.com")], {"time.google.com": "My Google"})
        self.assertEqual([(s["display"], s["kind"]) for s in out], [("Cloudflare", "provider"), ("ntp.example.net", "host"), ("192.168.1.1", "raw"), ("My Google", "custom")])
    def test_custom_name_beats_provider(self):
        self.assertEqual(decorate([src("1.1.1.1", "time.cloudflare.com")], {"time.cloudflare.com": "Edge"})[0]["display"], "Edge")
    def test_tooltip_data_ip_and_host_are_kept(self):
        s = decorate([src("162.159.200.1", "time.cloudflare.com")], {})[0]
        self.assertEqual((s["ip"], s["host"], s["name"], s["key"]), ("162.159.200.1", "time.cloudflare.com", "162.159.200.1", "time.cloudflare.com"))
    def test_key_is_hostname_when_unique_but_ip_for_shared_pool_members(self):
        out = decorate([src("1.1.1.1", "time.cloudflare.com"), src("2.2.2.2", "us.pool.ntp.org"), src("3.3.3.3", "us.pool.ntp.org")], {})
        self.assertEqual([s["key"] for s in out], ["time.cloudflare.com", "2.2.2.2", "3.3.3.3"])
        self.assertEqual([s["display"] for s in out][1:], ["NTP Pool", "NTP Pool"])
    def test_pool_members_can_be_named_individually(self):
        out = decorate([src("2.2.2.2", "us.pool.ntp.org"), src("3.3.3.3", "us.pool.ntp.org")], {"3.3.3.3": "Backup"})
        self.assertEqual([s["display"] for s in out], ["NTP Pool", "Backup"])
    def test_ip_keyed_override_still_applies_if_the_host_becomes_unique(self):
        self.assertEqual(decorate([src("2.2.2.2", "us.pool.ntp.org")], {"2.2.2.2": "Old name"})[0]["display"], "Old name")
    def test_reference_clock_has_no_ip_and_keeps_its_name(self):
        s = decorate([src("GPS", "GPS", mode="#")], {})[0]; self.assertEqual((s["display"], s["ip"], s["key"], s["kind"]), ("GPS", None, "GPS", "raw"))
    def test_missing_host_falls_back_to_the_name(self):
        s = decorate([src("10.0.0.9")], {})[0]; self.assertEqual((s["display"], s["host"], s["kind"]), ("10.0.0.9", "10.0.0.9", "raw"))
    def test_ipv6(self):
        s = decorate([src("2606:4700:f1::1", "time.cloudflare.com")], {})[0]; self.assertEqual((s["ip"], s["display"]), ("2606:4700:f1::1", "Cloudflare"))
    def test_inputs_are_not_mutated_and_other_fields_survive(self):
        original = [src("1.1.1.1", "time.google.com", stats={"np": 5}, offset=0.1)]; before = json.dumps(original)
        out = decorate(original, {}); self.assertEqual(json.dumps(original), before); self.assertEqual((out[0]["stats"], out[0]["offset"]), ({"np": 5}, 0.1))
    def test_empty(self): self.assertEqual(decorate([], {}), [])


TRACK = "A9FEA001,GPS,1,1700000000.0,-0.000002,-0.000001,0.000003,-4.2,0.001,0.01,0.0001,0.0002,16.0,Normal"
def csv(*lines): return list(lines)

class AppBase(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        for name, fname in (("NAMES_FILE", "n.json"), ("BASELINES_FILE", "b.json"), ("SOURCE_NAMES_FILE", "s.json")):
            mock.patch.object(app, name, os.path.join(d, fname)).start()
        mock.patch.object(app, "DEMO", False).start(); mock.patch.object(app, "log").start()
        for dct in (app.names, app.baselines, app.source_names, app.HOST_CACHE): dct.clear()
        app.HOSTS_AT[0] = app.HOSTS_BACKOFF[0] = 0.0
    def tearDown(self): mock.patch.stopall()
    def saved(self, f):
        with open(f) as fh: return json.load(fh)

class HostLookup(AppBase):
    def rows(self, *names): return [["^", "+", n, "2", "6", "377", "5", "0", "0", "0"] for n in names]
    def run_with(self, ip_names, host_names=None, fail=None):
        calls = []
        def fake(*a, numeric=False, original=False):
            calls.append(original)
            if original:
                if fail: raise fail
                return self.rows(*(host_names or ip_names))
            return self.rows(*ip_names)
        return calls, mock.patch.object(app, "chronyc", side_effect=fake)
    def test_names_asked_once_then_served_from_cache(self):
        rows = self.rows("1.1.1.1", "2.2.2.2"); calls, p = self.run_with(["1.1.1.1", "2.2.2.2"], ["time.cloudflare.com", "time.google.com"])
        with p:
            for _ in range(5): hosts = app.source_hosts(rows)
        self.assertEqual(calls.count(True), 1); self.assertEqual(hosts, {"1.1.1.1": "time.cloudflare.com", "2.2.2.2": "time.google.com"})
    def test_a_new_source_triggers_an_immediate_lookup(self):
        calls, p = self.run_with(["1.1.1.1", "9.9.9.9"], ["time.cloudflare.com", "quad9.example"])
        with p:
            app.HOST_CACHE["1.1.1.1"] = "time.cloudflare.com"; app.HOSTS_AT[0] = app.time.time()
            hosts = app.source_hosts(self.rows("1.1.1.1", "9.9.9.9"))
        self.assertEqual(calls.count(True), 1); self.assertEqual(hosts["9.9.9.9"], "quad9.example")
    def test_refreshed_every_minute(self):
        rows = self.rows("1.1.1.1"); calls, p = self.run_with(["1.1.1.1"], ["a.example"])
        with p:
            app.source_hosts(rows); app.source_hosts(rows)
            app.HOSTS_AT[0] -= 61; app.source_hosts(rows)
        self.assertEqual(calls.count(True), 2)
    def test_unsupported_chrony_is_not_asked_again_for_a_minute_and_does_not_break(self):
        rows = self.rows("1.1.1.1"); calls, p = self.run_with(["1.1.1.1"], fail=RuntimeError("chronyc sources failed: invalid option -- 'N'"))
        with p:
            for _ in range(4): hosts = app.source_hosts(rows)
        self.assertEqual((calls.count(True), hosts), (1, {}))
    def test_unsupported_chrony_is_asked_again_after_the_backoff_ends(self):
        rows = self.rows("1.1.1.1"); calls, p = self.run_with(["1.1.1.1"], fail=RuntimeError("invalid option"))
        with p:
            app.source_hosts(rows); app.source_hosts(rows); app.HOSTS_BACKOFF[0] -= 61; app.source_hosts(rows)
        self.assertEqual(calls.count(True), 2)
    def test_racy_lookup_keeps_old_names_and_retries_next_poll(self):
        app.HOST_CACHE["1.1.1.1"] = "time.cloudflare.com"; app.HOSTS_AT[0] = 0.0
        calls, p = self.run_with(["1.1.1.1"], ["time.cloudflare.com", "x.example"])   # answer has one source too many
        with p: hosts = app.source_hosts(self.rows("1.1.1.1")); app.source_hosts(self.rows("1.1.1.1"))
        self.assertEqual(hosts["1.1.1.1"], "time.cloudflare.com"); self.assertEqual(calls.count(True), 2)    # not marked as done, so it asks again
    def test_cache_is_pruned_of_vanished_sources(self):
        for i in range(250): app.HOST_CACHE[f"10.0.{i // 250}.{i}"] = "old"
        app.HOSTS_AT[0] = 0.0; calls, p = self.run_with(["1.1.1.1"], ["new.example"])
        with p: app.source_hosts(self.rows("1.1.1.1"))
        self.assertLess(len(app.HOST_CACHE), 10); self.assertEqual(app.HOST_CACHE["1.1.1.1"], "new.example")

class ReadChrony(AppBase):
    def test_sources_get_host_and_stats_are_joined_by_ip_with_numeric_flags(self):
        calls = []
        outputs = {"tracking": [TRACK], "sources": ["#,*,GPS,0,4,377,3,0,0,0", "^,+,162.159.200.1,3,6,377,21,0.0002,0.0002,0.002"],
                   "sources_names": ["#,*,GPS,0,4,377,3,0,0,0", "^,+,time.cloudflare.com,3,6,377,21,0.0002,0.0002,0.002"],
                   "sourcestats": ["GPS,30,12,480,0.004,0.021,0,0.000095", "162.159.200.1,24,11,1536,-0.113,0.092,0.0002,0.00031"],
                   "activity": ["2,0,0,0,0"], "serverstats": ["1,0,0,0"], "clients": []}
        def fake(*a, numeric=False, original=False):
            calls.append((a[0], numeric, original))
            return [l.split(",") for l in outputs[a[0] + "_names" if original else a[0]]]
        with mock.patch.object(app, "chronyc", side_effect=fake): out = app.read_chrony()
        by = {s["name"]: s for s in out["sources"]}
        self.assertEqual((by["162.159.200.1"]["host"], by["GPS"]["host"]), ("time.cloudflare.com", "GPS")); self.assertEqual(by["162.159.200.1"]["stats"]["np"], 24)
        self.assertEqual(out["tracking"]["refid"], "GPS"); self.assertEqual(out["warnings"], [])
        flags = {(c, n, o) for c, n, o in calls}
        for c in ("tracking", "sources", "sourcestats"): self.assertIn((c, True, False), flags, c)          # IP addresses, no reverse DNS
        self.assertIn(("sources", False, True), flags)                                                     # configured names

class Store(AppBase):
    def test_set_clear_and_persist(self):
        self.assertEqual(app.set_source_name("time.google.com", "  Big   G "), {"time.google.com": "Big G"})
        self.assertEqual(self.saved(app.SOURCE_NAMES_FILE), {"time.google.com": "Big G"})
        self.assertEqual(app.set_source_name("time.google.com", ""), {}); self.assertEqual(self.saved(app.SOURCE_NAMES_FILE), {})
    def test_limits_and_validation(self):
        with self.assertRaises(ValueError): app.set_source_name("  ", "x")
        self.assertEqual(len(app.set_source_name("k" * 300, "n" * 300)), 1)
        (key, val), = app.source_names.items(); self.assertEqual((len(key), len(val)), (128, 40))
    def test_survives_restart_via_loader(self):
        app.set_source_name("192.168.1.1", "Router"); self.assertEqual(app._load_dict(app.SOURCE_NAMES_FILE, app._valid_name), {"192.168.1.1": "Router"})
    def test_rolls_back_when_saving_fails(self):
        app.set_source_name("a", "A"); app.set_name("10.0.0.1", "TV")
        with mock.patch.object(app, "SOURCE_NAMES_FILE", "/nonexistent-dir/s.json"):
            with self.assertRaises(OSError): app.set_source_name("b", "B")
            with self.assertRaises(OSError): app.set_source_name("a", "")
        self.assertEqual(app.source_names, {"a": "A"}); self.assertEqual(app.names, {"10.0.0.1": "TV"})
    def test_failed_client_change_does_not_touch_source_names(self):
        app.set_source_name("a", "A")
        with mock.patch.object(app, "NAMES_FILE", "/nonexistent-dir/n.json"), self.assertRaises(OSError): app.set_name("10.0.0.2", "x")
        self.assertEqual(app.source_names, {"a": "A"})
    def test_decorate_chrony_applies_names_and_reference_and_leaves_state_alone(self):
        ch = {"tracking": {"refid": "162.159.200.1", "leap": "Normal"}, "sources": [src("162.159.200.1", "time.cloudflare.com"), src("GPS", "GPS", mode="#")]}
        before = json.dumps(ch); out = app.decorate_chrony(ch)
        self.assertEqual(json.dumps(ch), before); self.assertEqual(out["tracking"]["ref_display"], "Cloudflare"); self.assertEqual(out["sources"][0]["display"], "Cloudflare")
        app.set_source_name("time.cloudflare.com", "Edge"); out = app.decorate_chrony(ch)
        self.assertEqual((out["tracking"]["ref_display"], out["sources"][0]["display"]), ("Edge", "Edge"))
        self.assertIsNone(app.decorate_chrony({"tracking": {"refid": "7F7F0101"}, "sources": []})["tracking"]["ref_display"])
    def test_decorate_chrony_handles_no_data(self): self.assertEqual(app.decorate_chrony({}), {})

class AlertsUseFriendlyNames(unittest.TestCase):
    def test_falseticker_alert_names_the_source_and_its_ip(self):
        srcs = decorate([src("162.159.200.1", "time.cloudflare.com", state="x", offset=2.3), src("GPS", "GPS", mode="#", offset=0)], {}); srcs[1]["state"] = "*"
        snap = {"chrony": {"tracking": {"leap": "Normal", "refid": "GPS", "ref_display": "GPS", "offset": 0.0}, "sources": srcs}, "gps": None, "error": None}
        c, info, _ = alerts.evaluate(snap, {"falseticker"}, False)
        self.assertEqual(list(c), ["falseticker:Cloudflare (162.159.200.1)"])
    def test_reference_in_recovery_info_uses_the_friendly_name(self):
        snap = {"chrony": {"tracking": {"leap": "Normal", "refid": "1.1.1.1", "ref_display": "Cloudflare", "offset": 1e-6}, "sources": [dict(name="1.1.1.1", state="*")]}, "error": None}
        self.assertIn("Reference Cloudflare", alerts.evaluate(snap, {"sync"}, False)[1]["sync"])
    def test_raw_ip_source_is_not_repeated_in_brackets(self):
        srcs = decorate([src("192.168.1.1", None, state="x", offset=1.0)], {})
        snap = {"chrony": {"tracking": {"leap": "Normal", "refid": "x", "offset": 0.0}, "sources": srcs}, "error": None}
        self.assertEqual(list(alerts.evaluate(snap, {"falseticker"}, False)[0]), ["falseticker:192.168.1.1"])

class Http(AppBase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H); cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=None if body is None else (body if isinstance(body, str) else json.dumps(body)), headers={"Content-Type": "application/json", **(headers or {})})
        r = c.getresponse(); data = r.read(); c.close()
        try: return r.status, json.loads(data)
        except ValueError: return r.status, data
    def setUp(self):
        super().setUp()
        app.state["chrony"] = {"tracking": {"refid": "162.159.200.1", "leap": "Normal"}, "sources": [src("162.159.200.1", "time.cloudflare.com"), src("GPS", "GPS", mode="#")], "clients": [], "server": {}}
    def test_status_shows_friendly_names_and_ips(self):
        st, d = self.call("GET", "/api/status"); s = {x["name"]: x for x in d["chrony"]["sources"]}
        self.assertEqual((st, s["162.159.200.1"]["display"], s["162.159.200.1"]["ip"], s["162.159.200.1"]["host"]), (200, "Cloudflare", "162.159.200.1", "time.cloudflare.com"))
        self.assertEqual(d["chrony"]["tracking"]["ref_display"], "Cloudflare")
    def test_rename_through_the_api_and_back(self):
        st, out = self.call("POST", "/api/sources/name", {"key": "time.cloudflare.com", "name": "Edge"}); self.assertEqual((st, out), (200, {"source_names": {"time.cloudflare.com": "Edge"}}))
        self.assertEqual({x["name"]: x["display"] for x in self.call("GET", "/api/status")[1]["chrony"]["sources"]}["162.159.200.1"], "Edge")
        self.call("POST", "/api/sources/name", {"key": "time.cloudflare.com", "name": ""})
        self.assertEqual({x["name"]: x["display"] for x in self.call("GET", "/api/status")[1]["chrony"]["sources"]}["162.159.200.1"], "Cloudflare")
    def test_bad_requests(self):
        self.assertEqual(self.call("POST", "/api/sources/name", {"name": "x"})[0], 400); self.assertEqual(self.call("POST", "/api/sources/name", {"key": " ", "name": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/sources/name", "[1]")[0], 400)
    def test_csrf_protection(self):
        body = {"key": "time.cloudflare.com", "name": "Hacked"}
        self.assertEqual(self.call("POST", "/api/sources/name", body, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/sources/name", body, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.call("POST", "/api/sources/name", json.dumps(body), {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(app.source_names, {})
    def test_unwritable_storage_gives_a_json_error_and_changes_nothing(self):
        with mock.patch.object(app, "SOURCE_NAMES_FILE", "/nonexistent-dir/s.json"): st, out = self.call("POST", "/api/sources/name", {"key": "k", "name": "n"})
        self.assertEqual(st, 500); self.assertIn("could not save", out["error"]); self.assertEqual(app.source_names, {})

if __name__ == "__main__": unittest.main()
