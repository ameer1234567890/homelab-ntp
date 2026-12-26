"""Decides when the supervisor should restart a dashboard that is still running but no longer working."""
import http.client, time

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

class Watchdog:
    def __init__(self, port, log=print, now=time.monotonic, probe=probe):
        self.port, self.log, self.now, self.probe = port, log, now, probe
        self.reset()
    def reset(self):   # call whenever the dashboard is started
        self.failures, self.due = 0, self.now() + GRACE
    def should_restart(self):
        if self.now() < self.due: return False
        self.due = self.now() + EVERY
        why = self.probe(self.port)
        if why is None: self.failures = 0; return False
        self.failures += 1; self.log(f"dashboard check {self.failures}/{FAILS} failed: {why}")
        return self.failures >= FAILS
