#!/usr/bin/env python3
"""Tiny init for homelab-ntp: runs gpsd, chronyd and the dashboard; restarts any that die
(waiting longer each time one keeps dying), and a dashboard or chronyd that hangs."""
import os, shlex, shutil, signal, subprocess, sys, time
import watchdog

DEMO = os.environ.get("DEMO") == "1"
GPS_DEVICE = os.environ.get("GPS_DEVICE", "/dev/ttyACM0")
GPS_ENABLED = os.environ.get("GPS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")  # off: no gpsd, no GPS refclock
GPSD_LISTEN_ALL = os.environ.get("GPSD_LISTEN_ALL") == "1"      # off by default: only the dashboard needs gpsd
CHRONYD_ARGS = shlex.split(os.environ.get("CHRONYD_ARGS", "-d -x"))  # -x: don't steer the host clock

def log(m): print(f"[supervisor] {m}", flush=True)

def prepare():
    os.makedirs("/run/chrony", exist_ok=True); os.makedirs("/var/lib/chrony", exist_ok=True)
    try: os.remove("/run/chrony/chronyd.pid")
    except FileNotFoundError: pass
    for p in ("/run/chrony", "/var/lib/chrony"): shutil.chown(p, "chrony", "chrony")
    os.chmod("/run/chrony", 0o750)

def chrony_args_without_gps():
    """chrony's config minus its GPS refclocks (`refclock SHM` / `refclock PPS`), written to /run/chrony.
    Returns the args that make chronyd use it, or [] if the user already passes their own -f."""
    if any(a == "-f" or (a.startswith("-f") and not a.startswith("--")) for a in CHRONYD_ARGS): return []
    src = "/etc/chrony/chrony.conf"
    try:
        with open(src) as f: lines = f.read().splitlines()
    except OSError as e:
        log(f"WARNING: cannot read {src} ({e}); chrony may still wait for a GPS refclock"); return []
    is_gps = lambda l: [w.lower() for w in l.split()[:2]] in (["refclock", "shm"], ["refclock", "pps"])
    kept = [l for l in lines if not is_gps(l)]
    out = "/run/chrony/chrony.nogps.conf"
    with open(out, "w") as f: f.write("\n".join(kept) + "\n")
    removed = len([l for l in lines if l.strip()]) - len([l for l in kept if l.strip()])
    log(f"GPS disabled: removed {removed} refclock line(s) from {src}" if removed else f"GPS disabled: no refclock lines in {src}")
    return ["-f", out]

services = {}  # name -> cmd
if DEMO:
    log("DEMO=1: running dashboard only")
else:
    prepare()
    if not GPS_ENABLED:
        log("GPS_ENABLED=0: GPS disabled (no gpsd, network sources only)")
    elif os.path.exists(GPS_DEVICE):
        services["gpsd"] = ["gpsd", "-N", "-n", "-S", "2947"] + (["-G"] if GPSD_LISTEN_ALL else []) + [GPS_DEVICE]
    else:
        log(f"WARNING: {GPS_DEVICE} not found, starting without GPS (network sources only)")
    services["chronyd"] = ["chronyd"] + CHRONYD_ARGS + (chrony_args_without_gps() if not GPS_ENABLED else [])
services["dashboard"] = [sys.executable, "-u", os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")]

procs, stopping = {}, False
backoff = {n: watchdog.Backoff() for n in services}
retry_at = {}   # exited services -> when to start them again; waited for here without blocking the checks on the others
dogs = {"dashboard": watchdog.Watchdog(int(os.environ.get("PORT") or 8080), log=log)}
if "chronyd" in services:
    dogs["chronyd"] = watchdog.Watchdog(None, log=log, probe=watchdog.probe_chrony, name="chronyd", only_after_success=True)
def start(n):
    log(f"starting {n}: {' '.join(services[n])}")
    procs[n] = subprocess.Popen(services[n])
    backoff[n].started()
    if n in dogs: dogs[n].reset()

def stop(*_):
    global stopping; stopping = True
signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)

for n in services:
    start(n)
    if n == "gpsd": time.sleep(1.5)  # let gpsd create its SHM segment before chronyd attaches

while not stopping:
    time.sleep(1)
    for n, p in list(procs.items()):
        if stopping: break
        if n in retry_at:
            if time.monotonic() >= retry_at[n]: del retry_at[n]; start(n)
        elif p.poll() is not None:
            delay = backoff[n].exited()
            log(f"{n} exited with {p.returncode}; restarting in {delay}s")
            retry_at[n] = time.monotonic() + delay
    for n, dog in dogs.items():
        p = procs[n]
        if not stopping and p.poll() is None and dog.should_restart():
            log(f"{n} is hung; stopping it so it can be restarted")
            p.terminate()                          # lets it save its state
            try: p.wait(8)
            except subprocess.TimeoutExpired: p.kill(); p.wait()

log("shutting down")
for p in procs.values(): p.terminate()
for p in procs.values():
    try: p.wait(8)
    except subprocess.TimeoutExpired: p.kill()
