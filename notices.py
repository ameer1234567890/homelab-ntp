"""How the supervisor tells the dashboard what it restarted: one JSON line per restart in a file, which the dashboard
takes and empties. (They are separate processes, and the dashboard may be the very thing that was restarted.)"""
import json, os

def post(path, service, why):
    """Leave a notice. Never raises: reporting must not get in the way of restarting."""
    try:
        with open(path, "a", encoding="utf-8") as fh: fh.write(json.dumps({"service": service, "why": why}) + "\n")
    except OSError as e:
        print(f"[supervisor] cannot report the restart to the dashboard: {e}", flush=True)

def take(path):
    """The notices left since the last call, oldest first, as (service, why) pairs."""
    taken = path + ".taking"
    try:
        os.replace(path, taken)      # aside first, so a notice posted meanwhile goes to a new file
        with open(taken, encoding="utf-8") as fh: lines = fh.readlines()
        os.remove(taken)
    except OSError:
        return []
    found = []
    for line in lines:
        try: n = json.loads(line); found.append((str(n["service"]), str(n["why"])))
        except (ValueError, KeyError, TypeError): continue
    return found
