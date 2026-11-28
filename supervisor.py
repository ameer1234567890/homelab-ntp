#!/usr/bin/env python3
"""Tiny init for homelab-ntp: runs gpsd, chronyd and the dashboard; restarts any that die."""
import os, shlex, shutil, signal, subprocess, sys, time

DEMO = os.environ.get("DEMO") == "1"
GPS_DEVICE = os.environ.get("GPS_DEVICE", "/dev/ttyACM0")
GPSD_LISTEN_ALL = os.environ.get("GPSD_LISTEN_ALL") == "1"      # off by default: only the dashboard needs gpsd
CHRONYD_ARGS = shlex.split(os.environ.get("CHRONYD_ARGS", "-d -x"))  # -x: don't steer the host clock

def log(m): print(f"[supervisor] {m}", flush=True)

def prepare():
    os.makedirs("/run/chrony", exist_ok=True); os.makedirs("/var/lib/chrony", exist_ok=True)
    try: os.remove("/run/chrony/chronyd.pid")
    except FileNotFoundError: pass
    for p in ("/run/chrony", "/var/lib/chrony"): shutil.chown(p, "chrony", "chrony")
    os.chmod("/run/chrony", 0o750)

services = {}  # name -> cmd
if DEMO:
    log("DEMO=1: running dashboard only")
else:
    prepare()
    if os.path.exists(GPS_DEVICE):
        services["gpsd"] = ["gpsd", "-N", "-n", "-S", "2947"] + (["-G"] if GPSD_LISTEN_ALL else []) + [GPS_DEVICE]
    else:
        log(f"WARNING: {GPS_DEVICE} not found, starting without GPS (network sources only)")
    services["chronyd"] = ["chronyd"] + CHRONYD_ARGS
services["dashboard"] = [sys.executable, "-u", os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")]

procs, stopping = {}, False
def start(n):
    log(f"starting {n}: {' '.join(services[n])}")
    procs[n] = subprocess.Popen(services[n])

def stop(*_):
    global stopping; stopping = True
signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)

for n in services:
    start(n)
    if n == "gpsd": time.sleep(1.5)  # let gpsd create its SHM segment before chronyd attaches

while not stopping:
    time.sleep(1)
    for n, p in list(procs.items()):
        if p.poll() is not None and not stopping:
            log(f"{n} exited with {p.returncode}; restarting in 3s")
            time.sleep(3); start(n)

log("shutting down")
for p in procs.values(): p.terminate()
for p in procs.values():
    try: p.wait(8)
    except subprocess.TimeoutExpired: p.kill()
