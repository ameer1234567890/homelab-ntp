"""Fake data for demo mode (DEMO=1): a believable chrony, gpsd, history, request counts and events, with no hardware.

Nothing here reads settings or shared state. The stores to fill are passed in, and the seeders go back as far as each store keeps.
"""
import math, random, time
from collections import deque
import events

def demo_offset(t): return 2.2e-6 * math.sin(t / 40) + 1.5e-6 * math.sin(t / 7200) + random.gauss(0, 4e-7)

def demo_freq(t): return -4.213 + 0.01 * math.sin(t / 40) + 0.05 * math.sin(t / 9000)

def seed_demo_events(ev, now=None):
    """A few believable events so the Events panel is not empty in demo mode (oldest first, as real events arrive)."""
    now = now or time.time()
    entries = [
        (5 * 3600 + 40, "error", "sync", "Time sync lost", f"no time source is selected\nSince {events.iso_utc(now - 5 * 3600 - 100)}.\n\n· Reference: none (stratum 0), leap status: Not synchronised\n· 1 of 4 source(s) answering\n• GPS: unreachable, stratum 0, reach 0, never replied\n• time.cloudflare.com: combined, stratum 3, reach 377, last reply 12s ago, offset +1.20 ms"),
        (5 * 3600 - 20, "ok", "sync", "Time sync restored", "Reference GPS, offset +120 ns.\nResolved after 1m 0s."),
        (3 * 3600, "error", "falseticker", "Falseticker: time.google.com (216.239.35.0)", f"chrony excluded it from time selection: its offset (+212.40 ms) disagrees with the other sources.\nSince {events.iso_utc(now - 3 * 3600 - 70)}.\n\n· time.google.com (216.239.35.0): falseticker, stratum 1, reach 377, last reply 9s ago, offset +212.40 ms\n· Agreeing sources: GPS +80 ns"),
        (3 * 3600 - 600, "ok", "falseticker", "Source agrees again: time.google.com (216.239.35.0)", "Resolved after 10m 0s."),
        (153 * 60, "error", "spike", "NTP request spike", "Request rate over the last 5m well above the usual level."),     # the burst in seed_demo_served
        (145 * 60, "ok", "spike", "NTP request rate back to normal", "Resolved after 8m 0s."),
        (3600, "warn", "telegram", "Telegram delivery failing", "cannot reach Telegram: [Errno -3] Temporary failure in name resolution\nWill keep retrying.\nMessage: 🔴 ntp-1 · Time sync lost")]
    flaky, key = "ntp.flaky.example (203.0.113.7)", "falseticker:ntp.flaky.example (203.0.113.7)"
    def flapping():                                                         # a source that keeps dropping out: 7 outages, folded into one row
        for cycle in range(7):
            down = now - 2 * 3600 + cycle * 540
            ev.add("error", "falseticker", f"Falseticker: {flaky}", f"chrony excluded it from time selection: its offset (+{180 + cycle * 7}.00 ms) disagrees with the other sources.", t=down, key=key)
            ev.add("ok", "falseticker", f"Source agrees again: {flaky}", "Resolved after 4m 0s.", t=down + 240, key=key)
    for ago_s, level, kind, title, detail in [e for e in entries if e[0] > 2 * 3600]: ev.add(level, kind, title, detail, t=now - ago_s)
    flapping()
    for ago_s, level, kind, title, detail in [e for e in entries if e[0] <= 2 * 3600]: ev.add(level, kind, title, detail, t=now - ago_s)

def seed_demo_served(sv, now=None):
    """Believable request counts: minute by minute for the last 8 days (so the rate chart is smooth up to 7 d), then one entry per hour back 40 days (some of it beyond the retained 30)."""
    now = now or time.time()
    def rate(t): return 40 + 25 * math.sin(t / 86400 * 2 * math.pi)       # requests per minute, busier at some hours
    def burst(k): return 480 if 150 <= k < 158 else 0                        # a short spike, about two and a half hours ago: 8 req/s more, enough to be marked at any hour
    for k in range(8 * 24 * 60): sv.add(ntp=int(rate(now - k * 60) + random.randint(-5, 5)) + burst(k), drops=1 if k % 97 == 0 else 0, nke=1 if k % 211 == 0 else 0, now=now - k * 60)
    for h in range(8 * 24, 40 * 24): sv.add(ntp=int(rate(now - h * 3600) * 60), drops=h % 5, nke=h % 3, now=now - h * 3600)
    sv._fold(now)

def seed_demo_history(h, now=None):
    now = now or time.time()
    for i in range(int(h.retention / h.interval), 0, -1):                       # as far back as the history keeps
        t = now - i * h.interval; off = demo_offset(t) * 1e6
        h.samples.append((round(t, 1), round(off, 3), round(off - 0.35, 3), round(off + 0.35, 3), round(demo_freq(t), 4)))

# Demo sources: name -> (typical offset s, scatter s, seconds between measurements). The pool server is the odd one out.
DEMO_SOURCES = {"GPS": (0.0, 6e-5, 16), "162.159.200.1": (2.1e-4, 1.1e-4, 64), "216.239.35.0": (-1.4e-4, 1.3e-4, 64),
                "185.125.190.57": (9.0e-4, 2.4e-4, 128), "192.168.1.1": (3.0e-4, 8e-5, 64)}

def demo_measured(name, t): return math.floor(t / DEMO_SOURCES[name][2]) * DEMO_SOURCES[name][2]   # when `name` last took a measurement

def demo_src_offset(name, t_rx):
    """The same answer for the same measurement, so the history and the live table agree (and a repeat poll is not a new sample)."""
    base, scatter, _ = DEMO_SOURCES[name]
    return base + 0.25 * scatter * math.sin(t_rx / 2400 + len(name)) + random.Random(f"{name}:{int(t_rx)}").gauss(0, scatter)

def seed_demo_source_history(sh, now=None):
    now = now or time.time()
    for name, (_, _, every) in DEMO_SOURCES.items():
        key = "us.pool.ntp.org" if name == "185.125.190.57" else {"162.159.200.1": "time.cloudflare.com", "216.239.35.0": "time.google.com"}.get(name, name)
        t = demo_measured(name, now - sh.retention) + every
        while t <= now: sh.series.setdefault(key, deque()).append((float(t), round(demo_src_offset(name, t) * 1e6, 3))); t += every

_DEMO_T0 = time.time()

def demo(gps_enabled, gnss):
    """One poll's worth of fake chrony and gpsd data. `gps_enabled`: whether the GPS source exists; `gnss`: constellation id -> name."""
    t = time.time(); ph = t / 40
    off = demo_offset(t)
    def so(n): return demo_src_offset(n, demo_measured(n, t))      # each source: the offset of its latest measurement, and how long ago that was
    def ago(n): return int(t - demo_measured(n, t))
    mix = [0] * 6 + [2] * 4 + [6] * 3 + [3] * 3 + [1]
    sats = [dict(prn=i + 1, el=round(max(5, min(88, random.Random(i).randint(10, 80) + 6 * math.sin(ph / 6 + i))), 1),
                 az=round((random.Random(i + 40).randint(0, 359) + t * 0.02 * (1 + i % 3)) % 360, 1),
                 snr=max(0, int(32 + 10 * math.sin(i + ph / 3))), used=i % 4 != 3, gnss=g, gnss_name=gnss[g]) for i, g in enumerate(mix)]
    ch = dict(tracking=dict(refid="GPS", stratum=1, offset=off, last_offset=off, rms=9e-7, freq_ppm=demo_freq(t),
              skew=0.012, root_delay=1.2e-4, root_disp=2.1e-4, interval=16, leap="Normal"),
        sources=[dict(mode="#", state="*", name="GPS", stratum=0, poll=4, reach="377", lastrx=ago("GPS"), offset=so("GPS"), error=1e-4,
                      stats=dict(np=30, span=480, freq_ppm=0.004, skew_ppm=0.021, std_dev=9.5e-5)),
                 dict(mode="^", state="+", name="162.159.200.1", host="time.cloudflare.com", stratum=3, poll=6, reach="377", lastrx=ago("162.159.200.1"), offset=so("162.159.200.1"), error=2e-3,
                      stats=dict(np=24, span=1536, freq_ppm=-0.113, skew_ppm=0.092, std_dev=3.1e-4)),
                 dict(mode="^", state="+", name="216.239.35.0", host="time.google.com", stratum=1, poll=6, reach="377", lastrx=ago("216.239.35.0"), offset=so("216.239.35.0"), error=1.8e-3,
                      stats=dict(np=18, span=1210, freq_ppm=0.207, skew_ppm=0.145, std_dev=4.8e-4)),
                 dict(mode="^", state="-", name="185.125.190.57", host="us.pool.ntp.org", stratum=2, poll=7, reach="376", lastrx=ago("185.125.190.57"), offset=so("185.125.190.57"), error=5e-3,
                      stats=dict(np=2, span=130, freq_ppm=0.0, skew_ppm=2000000.0, std_dev=1.2e-3)),
                 dict(mode="^", state="+", name="192.168.1.1", host="192.168.1.1", stratum=2, poll=6, reach="377", lastrx=ago("192.168.1.1"), offset=so("192.168.1.1"), error=1.5e-3,
                      stats=dict(np=20, span=1300, freq_ppm=0.031, skew_ppm=0.07, std_dev=2.2e-4))],
        activity=dict(online=5, offline=0, burst_online=0, burst_offline=0, unresolved=1),
        server=dict(ntp_hits=int(t % 100000), nke_hits=12, ntp_drops=0))
    g = dict(connected=True, mode=3, lat=4.6919, lon=73.0, alt=2.1, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             ept=0.005, hdop=0.9, pdop=1.6, used=sum(s["used"] for s in sats), seen=len(sats), sats=sats, age=0.4,
             receiver=dict(driver="u-blox", subtype="SW 3.01 (107888),HW 00080000", subtype1=None, path="/dev/ttyACM0", bps=9600, gpsd="3.25"))
    if not gps_enabled:   # same fake data minus the GPS source: the network source takes over as reference
        ch["sources"] = [s for s in ch["sources"] if s["name"] != "GPS"]
        ch["sources"][0].update(state="*")
        ch["tracking"].update(refid="162.159.200.1", stratum=4)
        g = {"disabled": True}
    return ch, g
