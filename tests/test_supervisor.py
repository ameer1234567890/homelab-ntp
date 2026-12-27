"""The loop that starts the services, restarts the ones that exit or hang, and stops them all. Fake processes and clock."""
import os, subprocess, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import supervisor

class Proc:
    def __init__(self, name, events, stubborn=False):
        self.name, self.events, self.stubborn, self.returncode = name, events, stubborn, None
    def poll(self): return self.returncode
    def terminate(self):
        self.events.append(("terminate", self.name))
        if not self.stubborn and self.returncode is None: self.returncode = -15
    def kill(self): self.events.append(("kill", self.name)); self.returncode = -9
    def wait(self, timeout=None):
        if self.returncode is None: raise subprocess.TimeoutExpired(self.name, timeout)
        return self.returncode

class Dog:
    hung = False
    resets = 0
    def reset(self): self.resets += 1; self.hung = False
    def should_restart(self): return self.hung

class Loop(unittest.TestCase):
    def setUp(self):
        self.t, self.events, self.procs, self.stubborn = [0.0], [], {}, set()
        self.dogs = {"chronyd": Dog(), "dashboard": Dog()}
        def popen(cmd):
            n = cmd[0]; self.events.append(("start", n, self.t[0])); self.procs[n] = Proc(n, self.events, n in self.stubborn); return self.procs[n]
        self.sup = supervisor.Supervisor({n: [n] for n in ("gpsd", "chronyd", "dashboard")}, self.dogs, popen=popen,
                                         now=lambda: self.t[0], sleep=self.sleep, log=lambda m: None)
        self.on_sleep = lambda: None
    def sleep(self, s):
        self.t[0] += s; self.on_sleep()
    def begin(self):
        for n in self.sup.services: self.sup.start(n)
    def seconds(self, n):
        for _ in range(n): self.t[0] += 1; self.sup.tick()
    def starts(self, name): return [e[2] for e in self.events if e[:2] == ("start", name)]

    def test_run_starts_in_order_waits_for_gpsd_and_stops_everything(self):
        self.on_sleep = lambda: self.t[0] > 5 and self.sup.stop()
        self.sup.run()
        self.assertEqual(self.events[:3], [("start", "gpsd", 0.0), ("start", "chronyd", 1.5), ("start", "dashboard", 1.5)])
        self.assertEqual(self.events[3:], [("terminate", n) for n in ("gpsd", "chronyd", "dashboard")])
    def test_one_that_ignores_terminate_is_killed_at_shutdown(self):
        self.stubborn = {"chronyd"}; self.on_sleep = lambda: self.t[0] > 3 and self.sup.stop()
        self.sup.run()
        self.assertEqual([e for e in self.events if e[0] == "kill"], [("kill", "chronyd")])
    def test_an_exited_service_is_restarted_after_a_growing_delay(self):
        self.begin()
        self.procs["gpsd"].returncode = 1; self.seconds(4); self.assertEqual(self.starts("gpsd"), [0, 4])      # noticed at 1, +3 s
        self.procs["gpsd"].returncode = 1; self.seconds(7); self.assertEqual(self.starts("gpsd"), [0, 4, 11])  # noticed at 5, +6 s
        self.assertEqual(self.starts("chronyd"), [0])
    def test_a_pending_restart_does_not_delay_the_others(self):
        self.begin(); self.procs["gpsd"].returncode = 1; self.seconds(1)
        self.dogs["dashboard"].hung = True; self.seconds(1)
        self.assertIn(("terminate", "dashboard"), self.events); self.assertEqual(self.starts("gpsd"), [0])
    def test_a_hung_service_is_stopped_then_restarted_with_a_fresh_watchdog(self):
        self.begin(); self.dogs["chronyd"].hung = True; self.seconds(5)
        self.assertEqual(self.starts("chronyd"), [0, 5]); self.assertEqual(self.dogs["chronyd"].resets, 2)
        self.assertNotIn(("kill", "chronyd"), self.events)
    def test_a_hung_service_that_ignores_terminate_is_killed(self):
        self.stubborn = {"dashboard"}; self.begin(); self.dogs["dashboard"].hung = True; self.seconds(1)
        self.assertEqual(self.events[-2:], [("terminate", "dashboard"), ("kill", "dashboard")])
    def test_restarts_are_reported_with_the_reason(self):
        told = []; self.sup.report = lambda *a: told.append(a); self.begin()
        self.procs["gpsd"].returncode = 1; self.dogs["chronyd"].hung = True; self.seconds(3)
        self.assertEqual([n for n, _ in told], ["gpsd", "chronyd"])
        self.assertIn("exited with code 1", told[0][1]); self.assertIn("stopped responding", told[1][1])
    def test_nothing_is_restarted_while_stopping(self):
        self.begin(); self.procs["gpsd"].returncode = 1; self.dogs["dashboard"].hung = True; self.sup.stop(); self.seconds(10)
        self.assertEqual(len(self.events), 3)

if __name__ == "__main__": unittest.main()
