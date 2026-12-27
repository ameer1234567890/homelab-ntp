"""The supervisor's restart decisions: how long to wait before starting a service that exited, and when one that is
still running but no longer working (the dashboard, chronyd or gpsd) should be restarted."""
import http.client, socket, subprocess, time

GRACE, EVERY, FAILS = 60, 30, 3   # seconds after a (re)start before the first check, seconds between checks, failures in a row

def probe(port, timeout=4):
    """None if the dashboard is alive, else why not. A 503 because chrony cannot be read counts as alive: restarting
    the dashboard would not help. Only "stuck" (its poll loop stopped turning) or no answer at all count against it."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)   # not urllib: a proxy variable must not divert this
    try:
        c.request("GET", "/healthz"); body = c.getresponse().read().decode(errors="replace")
    except (OSError, http.client.HTTPException) as e:
        return f"no answer on /healthz ({e.__class__.__name__})"
    finally:
        c.close()
    return body if body.startswith("stuck") else None

def probe_chrony(_=None, timeout=8):
    """None if chronyd answers chronyc, else why not. Only the local daemon is asked, so an offline network does not count."""
    try:
        r = subprocess.run(["chronyc", "-n", "tracking"], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"no answer from chronyc ({e.__class__.__name__})"
    return None if r.returncode == 0 else (r.stdout + r.stderr).strip() or f"chronyc exited with {r.returncode}"

def probe_gpsd(port, timeout=4):
    """None if gpsd greets a new connection, else why not. It does so with or without receiver data, so a missing fix or an
    unplugged antenna does not count. (A frozen gpsd still accepts the connection, so connecting alone proves nothing.)"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            return None if s.recv(64) else "gpsd closed the connection without a greeting"
    except OSError as e:
        return f"no greeting from gpsd ({e.__class__.__name__})"

FIRST_DELAY, MAX_DELAY, STABLE = 3, 60, 60   # seconds; a service that ran for STABLE starts again from FIRST_DELAY

class Backoff:
    """One service's restart delay: 3, 6, 12, 24, 48, then 60 s while it keeps exiting soon after being started."""
    def __init__(self, now=time.monotonic):
        self.now, self.delay, self.since = now, None, 0.0
    def started(self):
        self.since = self.now()
    def exited(self):
        """Seconds to wait before starting it again."""
        stable = self.now() - self.since >= STABLE
        self.delay = FIRST_DELAY if stable or self.delay is None else min(self.delay * 2, MAX_DELAY)
        return self.delay

class Watchdog:
    def __init__(self, target, log=print, now=time.monotonic, probe=probe, name="dashboard", only_after_success=False):
        """only_after_success: never restart a service that has not once answered. A setup where the check itself cannot
        work would otherwise be restarted for ever."""
        self.target, self.log, self.now, self.probe, self.name = target, log, now, probe, name
        self.armed = not only_after_success
        self.reset()
    def reset(self):   # call whenever the dashboard is started
        self.failures, self.due = 0, self.now() + GRACE
    def should_restart(self):
        if self.now() < self.due: return False
        self.due = self.now() + EVERY
        why = self.probe(self.target)
        if why is None: self.failures, self.armed = 0, True; return False
        if not self.armed: return False
        self.failures += 1; self.log(f"{self.name} check {self.failures}/{FAILS} failed: {why}")
        return self.failures >= FAILS
