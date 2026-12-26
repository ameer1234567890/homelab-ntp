"""gpsd handling tests (stdlib only): python3 -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
from collections import Counter
from unittest import mock
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app, gpsd


def sat(prn, gnssid=None, el=30, az=100, ss=35, used=True, **kw):
    d = {"PRN": prn, "el": el, "az": az, "ss": ss, "used": used}
    if gnssid is not None: d["gnssid"] = gnssid
    return {**d, **kw}

TPV = {"class": "TPV", "mode": 3, "lat": 4.69, "lon": 73.0, "altMSL": 2.0, "time": "2026-12-01T10:00:00.000Z"}


class Base(unittest.TestCase):
    def setUp(self): app.GPS.data.clear(); mock.patch.object(app.GPS, "device", "/dev/ttyACM0").start()
    def tearDown(self): mock.patch.stopall(); app.GPS.data.clear()
    def feed(self, *msgs):
        for m in msgs: app.GPS.handle(m)
    def counts(self): return Counter(s["gnss_name"] for s in app.gps_snapshot()["sats"])


class Constellations(Base):
    def test_gpsd_native_ids(self):
        for gid, name in ((0, "GPS"), (1, "SBAS"), (2, "Galileo"), (3, "BeiDou"), (5, "QZSS"), (6, "GLONASS"), (7, "NavIC")):
            self.assertEqual(gpsd.GNSS[gpsd.gnss_id(sat(7, gid))], name)
    def test_prn_fallback_when_gnssid_is_missing(self):       # older gpsd / plain NMEA: PRN ranges as used by gpsd's NMEA driver
        for prn, name in ((5, "GPS"), (32, "GPS"), (70, "GLONASS"), (96, "GLONASS"), (130, "SBAS"), (195, "QZSS"), (310, "Galileo"), (410, "BeiDou"), (505, "NavIC")):
            self.assertEqual(gpsd.GNSS[gpsd.gnss_id(sat(prn))], name, prn)
    def test_unknown_numbers_are_unknown_not_misfiled(self):
        for prn in (None, 0, 250, 600): self.assertIsNone(gpsd.gnss_id(sat(prn)), prn)
        self.assertEqual(gpsd.gnss_id({"PRN": 7, "gnssid": 99}), 0)    # an impossible id falls back to the PRN range (GPS 7)
    def test_four_constellations_reach_the_dashboard(self):
        sky = {"class": "SKY", "hdop": 0.8, "pdop": 1.4, "satellites": [
            sat(5, 0), sat(12, 0), sat(24, 0), sat(31, 0, used=False),                       # GPS
            sat(70, 6, svid=6), sat(71, 6, svid=7), sat(80, 6, svid=16, used=False),         # GLONASS
            sat(402, 3, svid=2), sat(405, 3, svid=5), sat(411, 3, svid=11),                  # BeiDou
            sat(303, 2, svid=3), sat(311, 2, svid=11), sat(130, 1)]}                         # Galileo, SBAS
        self.feed(TPV, sky); g = app.gps_snapshot()
        self.assertEqual(self.counts(), Counter({"GPS": 4, "GLONASS": 3, "BeiDou": 3, "Galileo": 2, "SBAS": 1}))
        self.assertEqual((g["seen"], g["used"]), (13, 11))
    def test_satellites_with_odd_data_are_shown_not_dropped(self):
        self.feed(TPV, {"class": "SKY", "satellites": [sat(70, 6, el=None, az=None), {"PRN": 777, "ss": 20}, sat(5, 0, el=540, az=3250)]})
        g = app.gps_snapshot(); self.assertEqual(g["seen"], 3)
        self.assertEqual(self.counts(), Counter({"GLONASS": 1, "Unknown": 1, "GPS": 1}))
        self.assertEqual([(s["el"], s["az"]) for s in g["sats"]], [(None, None), (None, None), (None, None)])
    def test_dop_only_sky_messages_do_not_erase_the_satellites(self):
        self.feed(TPV, {"class": "SKY", "hdop": 0.9, "satellites": [sat(70, 6), sat(5, 0)]}, {"class": "SKY", "hdop": 1.0}, {"class": "SKY", "satellites": "oops"})
        self.assertEqual(app.gps_snapshot()["seen"], 2)
    def test_latest_complete_skyview_wins(self):
        self.feed(TPV, {"class": "SKY", "satellites": [sat(70, 6), sat(5, 0)]}, {"class": "SKY", "satellites": [sat(5, 0)]})
        self.assertEqual(self.counts(), Counter({"GPS": 1}))

class Receiver(Base):
    DEVICES = {"class": "DEVICES", "devices": [{"class": "DEVICE", "path": "/dev/ttyACM0", "driver": "u-blox", "subtype": "SW 1.00 (59842),HW 00070000",
                                                "subtype1": "PROTVER 14.00", "bps": 9600, "activated": "2026-12-01T10:00:00.000Z"}]}
    def test_none_until_something_is_known(self): self.assertIsNone(app.GPS.receiver())
    def test_devices_message(self):
        self.feed(self.DEVICES, {"class": "VERSION", "release": "3.25"}); r = app.GPS.receiver()
        self.assertEqual((r["driver"], r["subtype"], r["subtype1"], r["path"], r["bps"], r["gpsd"]), ("u-blox", "SW 1.00 (59842),HW 00070000", "PROTVER 14.00", "/dev/ttyACM0", 9600, "3.25"))
    def test_device_message_updates_when_the_driver_is_identified(self):
        self.feed({"class": "DEVICES", "devices": [{"path": "/dev/ttyACM0", "driver": "NMEA0183", "bps": 9600}]})
        self.assertEqual(app.GPS.receiver()["driver"], "NMEA0183")
        self.feed({"class": "DEVICE", "path": "/dev/ttyACM0", "driver": "u-blox", "subtype": "SW 3.01,HW 00080000"})
        r = app.GPS.receiver(); self.assertEqual((r["driver"], r["subtype"], r["bps"]), ("u-blox", "SW 3.01,HW 00080000", 9600))   # merged, bps kept
    def test_device_that_goes_away_is_forgotten(self):
        self.feed(self.DEVICES, {"class": "DEVICE", "path": "/dev/ttyACM0", "activated": 0}); self.assertIsNone(app.GPS.receiver())
    def test_configured_device_is_preferred(self):
        self.feed({"class": "DEVICES", "devices": [{"path": "/dev/ttyUSB1", "driver": "SiRF"}, {"path": "/dev/ttyACM0", "driver": "u-blox"}]})
        self.assertEqual(app.GPS.receiver()["driver"], "u-blox")
    def test_strings_are_clipped_and_junk_is_ignored(self):
        self.feed({"class": "DEVICES", "devices": [{"path": "/dev/ttyACM0", "driver": "x" * 500, "bps": "fast", "subtype": 5}, "junk", {"no": "path"}, 7]})
        r = app.GPS.receiver(); self.assertEqual((len(r["driver"]), r["bps"], r["subtype"]), (120, None, "5"))
        for junk in (None, [], "SKY", 5, {"class": None}, {"class": "DEVICES", "devices": "x"}, {"class": "DEVICE", "path": 5}): self.feed(junk)
    def test_receiver_is_in_the_snapshot_before_and_after_a_fix(self):
        self.feed(self.DEVICES)
        self.assertEqual(app.gps_snapshot()["receiver"]["driver"], "u-blox")                      # even while waiting for the first position
        self.feed(TPV); self.assertEqual(app.gps_snapshot()["receiver"]["driver"], "u-blox")

if __name__ == "__main__": unittest.main()


class Disabled(unittest.TestCase):
    """GPS_ENABLED=0 is read at import time; check it in a fresh interpreter so other tests' module state is untouched."""
    def run_py(self, code, **env):
        import subprocess
        e = {**os.environ, "DATA_DIR": tempfile.mkdtemp(), **env}
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
        return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); " % root + code], capture_output=True, text=True, env=e, check=True).stdout.strip()
    def test_enabled_by_default(self):
        self.assertEqual(self.run_py("import app; print(app.GPS_ENABLED, app.state['gps_enabled'])"), "True True")
    def test_disabled(self):
        out = self.run_py("import app; print(app.GPS_ENABLED, app.GPS_EXPECTED, app.state['gps'], app.state['gps_enabled'], app.alert_status()['monitoring'])",
                          GPS_ENABLED="0", ALERT_GPS="on")
        self.assertEqual(out, "False False {'disabled': True} False ['sync', 'falseticker']")
