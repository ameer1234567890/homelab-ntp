"""Reads GPS data from gpsd (raw JSON over TCP, no gpsd-clients needed). Knows nothing about the application: what it needs
(where gpsd is, which device is configured, where to log and record events) is handed to Gpsd()."""
import json, math, socket, time

GNSS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 4: "IMES", 5: "QZSS", 6: "GLONASS", 7: "NavIC"}
def gnss_id(sat):
    g = sat.get("gnssid")
    if g in GNSS: return g
    n = sat.get("PRN") or 0   # fallback: gpsd PRN ranges (older gpsd / non-u-blox receivers)
    for lo, hi, gid in ((1, 32, 0), (33, 63, 1), (64, 96, 6), (120, 158, 1), (173, 182, 4), (193, 202, 5),
                        (201, 237, 3), (301, 336, 2), (401, 437, 3), (501, 518, 7)):
        if lo <= n <= hi: return gid
    return None

def _angle(v, lo, hi):
    """Valid finite angle within [lo, hi], else None (receivers occasionally report junk or omit it)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi else None


class Gpsd:
    def __init__(self, address, device, log=print, record=lambda *a: None):
        self.address, self.device, self.log, self.record = address, device, log, record
        self.data = {}    # the latest of each kind of message; filled by the reader thread (run), read by snapshot

    def handle(self, m):
        """Fold one gpsd JSON message into the GPS state. gpsd merges every constellation into one SKY satellite list."""
        if not isinstance(m, dict): return
        c = m.get("class")
        if c == "TPV": self.data["tpv"] = m; self.data["seen"] = time.time()
        elif c == "SKY" and isinstance(m.get("satellites"), list): self.data["sky"] = m
        elif c == "DEVICES" and isinstance(m.get("devices"), list):
            self.data["devices"] = {d["path"]: d for d in m["devices"] if isinstance(d, dict) and isinstance(d.get("path"), str)}
        elif c == "DEVICE" and isinstance(m.get("path"), str):        # sent when a device is identified or goes away
            devs = self.data.setdefault("devices", {})
            if m.get("activated") == 0: devs.pop(m["path"], None)
            else: devs[m["path"]] = {**devs.get(m["path"], {}), **m}
        elif c == "VERSION": self.data["version"] = m.get("release")

    def receiver(self):
        """What gpsd says it is talking to (driver and chip/firmware strings), or None. Tells you which constellations are even possible."""
        devs, clip = self.data.get("devices") or {}, lambda v: str(v)[:120] if v not in (None, "") else None
        d = devs.get(self.device) or next(iter(devs.values()), None) or {}
        if not d and not self.data.get("version"): return None
        return dict(driver=clip(d.get("driver")), subtype=clip(d.get("subtype")), subtype1=clip(d.get("subtype1")), path=clip(d.get("path")),
                    bps=d["bps"] if isinstance(d.get("bps"), int) and not isinstance(d.get("bps"), bool) else None, gpsd=clip(self.data.get("version")))

    def run(self):
        while True:
            try:
                with socket.create_connection(self.address, timeout=5) as s:
                    s.sendall(b'?WATCH={"enable":true,"json":true};\n')
                    s.settimeout(30)
                    buf = b""
                    while True:
                        d = s.recv(4096)
                        if not d: break
                        buf += d
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            try: m = json.loads(line); self.handle(m)
                            except ValueError: continue
                            # Recovered only once the receiver's data flows: a frozen gpsd still accepts connections, and
                            # one with a silent receiver still greets us, so neither of those proves anything.
                            if m.get("class") in ("TPV", "SKY") and self.data.pop("error", None):
                                self.log("gpsd: reconnected"); self.record("ok", "gpsd", "gpsd connection restored", f"Reading from {self.address[0]}:{self.address[1]} again.")
                msg = "gpsd closed the connection"   # reached only when recv() returned b""
                if self.data.get("error") != msg: self.log("gpsd: " + msg); self.record("warn", "gpsd", "gpsd connection problem", msg)
                self.data["error"] = msg
            except Exception as e:
                msg = f"cannot read from gpsd at {self.address[0]}:{self.address[1]}: {e}"
                if self.data.get("error") != msg: self.log("gpsd: " + msg); self.record("warn", "gpsd", "gpsd connection problem", msg)
                self.data["error"] = msg
            time.sleep(3)

    def snapshot(self):
        if "tpv" not in self.data: return {"connected": False, "error": self.data.get("error", "waiting for data from gpsd"), "receiver": self.receiver()}
        t, sky = self.data["tpv"], self.data.get("sky", {})
        sats = [dict(prn=s.get("PRN"), el=_angle(s.get("el"), -90, 90), az=_angle(s.get("az"), 0, 360), snr=s.get("ss", 0), used=bool(s.get("used")),
                     gnss=gnss_id(s), gnss_name=GNSS.get(gnss_id(s), "Unknown")) for s in sky.get("satellites", [])]
        return dict(connected=True, mode=t.get("mode", 0), lat=t.get("lat"), lon=t.get("lon"), alt=t.get("altMSL", t.get("alt")),
                    time=t.get("time"), ept=t.get("ept"),
                    hdop=sky.get("hdop"), pdop=sky.get("pdop"), used=sum(s["used"] for s in sats), seen=len(sats),
                    sats=sats, age=time.time() - self.data.get("seen", 0), error=self.data.get("error"), receiver=self.receiver())
