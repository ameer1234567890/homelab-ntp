#!/usr/bin/env python3
"""Tiny init for homelab-ntp: runs gpsd, chronyd and the dashboard; restarts any that die
(waiting longer each time one keeps dying), and a dashboard, chronyd or gpsd that hangs."""
import os, shlex, shutil, signal, subprocess, sys, tempfile, time
import notices, watchdog

DEMO = os.environ.get("DEMO") == "1"
GPSD_PORT = 2947   # where the gpsd started here listens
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

def build_services():
    """name -> command, in the order they are started. Prepares chrony's directories when it is going to run."""
    services = {}
    if DEMO:
        log("DEMO=1: running dashboard only")
    else:
        prepare()
        if not GPS_ENABLED:
            log("GPS_ENABLED=0: GPS disabled (no gpsd, network sources only)")
        elif os.path.exists(GPS_DEVICE):
            services["gpsd"] = ["gpsd", "-N", "-n", "-S", str(GPSD_PORT)] + (["-G"] if GPSD_LISTEN_ALL else []) + [GPS_DEVICE]
        else:
            log(f"WARNING: {GPS_DEVICE} not found, starting without GPS (network sources only)")
        services["chronyd"] = ["chronyd"] + CHRONYD_ARGS + (chrony_args_without_gps() if not GPS_ENABLED else [])
    services["dashboard"] = [sys.executable, "-u", os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")]
    return services

def watchdogs(services):
    dogs = {"dashboard": watchdog.Watchdog(int(os.environ.get("PORT") or 8080), log=log)}
    if "chronyd" in services:
        dogs["chronyd"] = watchdog.Watchdog(None, log=log, probe=watchdog.probe_chrony, name="chronyd", only_after_success=True, startup_limit=watchdog.STARTUP_LIMIT)
    if "gpsd" in services:
        dogs["gpsd"] = watchdog.Watchdog(GPSD_PORT, log=log, probe=watchdog.probe_gpsd, name="gpsd", only_after_success=True)
    return dogs

class Supervisor:
    def __init__(self, services, dogs, popen=subprocess.Popen, now=time.monotonic, sleep=time.sleep, log=log, report=lambda service, why: None):
        self.services, self.dogs, self.popen, self.now, self.sleep, self.log = services, dogs, popen, now, sleep, log
        self.procs, self.stopping = {}, False
        self.report, self.hung = report, set()   # hung: stopped by us, so their exit is reported as a hang
        self.backoff = {n: watchdog.Backoff(now) for n in services}
        self.retry_at = {}   # exited services -> when to start them again; waited for here without blocking the checks on the others

    def start(self, n):
        self.log(f"starting {n}: {' '.join(self.services[n])}")
        self.procs[n] = self.popen(self.services[n])
        self.backoff[n].started()
        if n in self.dogs: self.dogs[n].reset()

    def stop(self, *_):
        self.stopping = True

    def tick(self):
        """One pass: restart what exited, once its delay is over, and stop what has hung so a later pass restarts it."""
        for n, p in list(self.procs.items()):
            if self.stopping: return
            if n in self.retry_at:
                if self.now() >= self.retry_at[n]: del self.retry_at[n]; self.start(n)
            elif p.poll() is not None:
                delay = self.backoff[n].exited()
                self.log(f"{n} exited with {p.returncode}; restarting in {delay}s")
                what = "was not responding" if n in self.hung else f"exited with code {p.returncode}"
                self.hung.discard(n); self.report(n, f"It {what}; the supervisor restarts it after {delay}s.")
                self.retry_at[n] = self.now() + delay
        for n, dog in self.dogs.items():
            p = self.procs[n]
            if not self.stopping and p.poll() is None and dog.should_restart():
                self.log(f"{n} is hung; stopping it so it can be restarted"); self.hung.add(n)
                p.terminate()                          # lets it save its state
                try: p.wait(8)
                except subprocess.TimeoutExpired: p.kill(); p.wait()

    def run(self):
        for n in self.services:
            self.start(n)
            if n == "gpsd": self.sleep(1.5)  # let gpsd create its SHM segment before chronyd attaches
        while not self.stopping:
            self.sleep(1)
            self.tick()
        self.log("shutting down")
        for p in self.procs.values(): p.terminate()
        for p in self.procs.values():
            try: p.wait(8)
            except subprocess.TimeoutExpired: p.kill()

def main():
    services = build_services()
    path = os.path.join(tempfile.mkdtemp(prefix="homelab-ntp-"), "restarts.jsonl")
    os.environ["RESTART_NOTICES"] = path   # inherited by the dashboard, which reads them
    supervisor = Supervisor(services, watchdogs(services), report=lambda service, why: notices.post(path, service, why))
    signal.signal(signal.SIGTERM, supervisor.stop); signal.signal(signal.SIGINT, supervisor.stop)
    supervisor.run()

if __name__ == "__main__": main()
