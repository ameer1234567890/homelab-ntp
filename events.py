"""A small persistent event log: what went wrong (and what recovered), shown in the web UI. Stdlib only.

Repeats are folded, so something that keeps failing cannot push everything else out of the log:
  * flapping: a problem that recovers and comes back within `flap_window` seconds becomes ONE row, "<problem> — flapped N times",
    updated in place (current state, latest diagnostics, and the time of every transition in `marks` for the chart);
  * repeats: the same problem reported again and again with no recovery in between becomes one row, "<problem> (×N)".
Events that belong together share a `key` (for alerts: the alert, e.g. 'falseticker:Cloudflare'; otherwise the event's kind).
A row that is updated moves to the newest position, so what is happening now is always at the top.

File format, one JSON value per line, replayed in order: an event row (a new row, or the new state of an existing id, which
then moves to the end) or {"id": N, "del": true}."""
import json, os, threading, time
import durable

LEVELS = ("error", "warn", "ok", "info")
PROBLEMS = ("error", "warn")
CODE = {"error": "e", "warn": "w", "ok": "o"}
LEVEL_OF = {v: k for k, v in CODE.items()}
MAX_MARKS = 100                    # transitions remembered per flapping row (the newest ones)
KEEP = ("id", "t", "level", "kind", "title", "detail", "key")      # always present in a stored row


def iso_utc(t):
    """2026-12-12T09:12:08Z: an unambiguous time inside event text. The dashboard shows it in the viewer's local time."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class EventLog:
    """The newest `size` events are kept in memory (and in a JSONL file, if `path`).
    `rev` increases with every change (new row or update), and a new row's `id` is the `rev` it was created at, so ids only
    ever grow and a client can tell cheaply whether anything changed. `flap_window` is in seconds; 0 turns folding off."""
    def __init__(self, path=None, size=500, now=time.time, log=print, flap_window=1800):
        self.path, self.size, self.now, self.log = path, max(10, int(size)), now, log
        self.flap_window = max(0, flap_window)
        self.lock, self.items, self.rev, self._since_compact = threading.Lock(), [], 0, 0
        self._load()

    # ------------------------------------------------------------------ loading and saving
    @staticmethod
    def _valid(e):
        if not (isinstance(e, dict) and isinstance(e.get("id"), int) and not isinstance(e.get("id"), bool)
                and isinstance(e.get("t"), (int, float)) and not isinstance(e.get("t"), bool) and e.get("level") in LEVELS): return None
        row = {k: e.get(k, "") for k in KEEP}
        row["key"] = row["key"] or row["kind"]
        c = e.get("count")
        if isinstance(c, int) and not isinstance(c, bool) and c > 1:
            row["count"], row["base"] = c, str(e.get("base") or row["title"])
            if isinstance(e.get("first"), (int, float)): row["first"] = e["first"]
            if isinstance(e.get("last"), str): row["last"] = e["last"]
            if e.get("flap") is True:
                row["flap"] = True
                row["marks"] = [[float(m[0]), m[1]] for m in (e.get("marks") or []) if isinstance(m, list) and len(m) == 2
                                and isinstance(m[0], (int, float)) and m[1] in LEVEL_OF][-MAX_MARKS:]
        return row

    def _load(self):
        if not self.path: return
        try:
            with open(self.path, encoding="utf-8") as fh: lines = fh.readlines()
        except OSError: return
        rows = {}                                              # id -> row, in the order the file says (re-inserting moves a row to the end)
        for ln in lines:
            try: e = json.loads(ln)
            except ValueError: continue
            if isinstance(e, dict) and e.get("del") is True and isinstance(e.get("id"), int): rows.pop(e["id"], None); self.rev = max(self.rev, e["id"]); continue
            row = self._valid(e)
            if row: rows.pop(row["id"], None); rows[row["id"]] = row; self.rev = max(self.rev, row["id"])
        self.items = list(rows.values())[-self.size:]
        if len(lines) != len(self.items): self._rewrite()      # anything redundant (updates, deletions, bad lines, surplus rows): tidy up now

    def _rewrite(self, strict=False):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                for e in self.items: fh.write(json.dumps(e, ensure_ascii=False) + "\n")
                fh.flush(); os.fsync(fh.fileno())
            durable.replace(tmp, self.path); self._since_compact = 0
        except OSError as e:
            self.log(f"events: cannot rewrite {self.path}: {e}")
            if strict: raise

    def _save(self, ops):
        """ops: [('put', row) | ('del', id)] in order. Appended; the file is rewritten compactly every `size` appends."""
        if not self.path: return
        try:
            new = not os.path.exists(self.path)
            with open(self.path, "a", encoding="utf-8") as fh:
                for op, v in ops: fh.write(json.dumps(v if op == "put" else {"id": v, "del": True}, ensure_ascii=False) + "\n")
                fh.flush(); os.fsync(fh.fileno())      # events are few, and each is worth keeping through a power cut
            if new: durable.sync_folder(self.path)
            self._since_compact += len(ops)
            if self._since_compact >= self.size: self._rewrite()
        except OSError as ex: self.log(f"events: cannot write {self.path}: {ex}")

    # ------------------------------------------------------------------ adding
    def add(self, level, kind, title, detail="", t=None, key=None):
        """Record one event (or fold it into its stream's latest row) and return the row. Never raises."""
        if level not in LEVELS: level = "info"
        t, kind, key = float(t if t is not None else self.now()), str(kind)[:30], (str(key)[:160] if key else None)
        key, title, detail = key or kind, str(title)[:160], str(detail or "")[:3000]
        with self.lock:
            self.rev += 1
            ops = []
            row = self._fold(level, kind, title, detail, t, key, ops)
            if row is None:
                row = dict(id=self.rev, t=t, level=level, kind=kind, title=title, detail=detail, key=key)
                self.items.append(row); ops.append(("put", row))
            if len(self.items) > self.size: del self.items[:len(self.items) - self.size]
            self._save(ops)
            return self._public(row)

    def _fold(self, level, kind, title, detail, t, key, ops):
        """The row that absorbs this event, updated and moved to the end, or None if it is a new row. Caller holds the lock."""
        W = self.flap_window
        if not W or level == "info": return None
        mine = [i for i in range(len(self.items) - 1, -1, -1) if self.items[i]["key"] == key][:2]      # this stream's newest rows, newest first
        if not mine: return None
        last = self.items[mine[0]]
        if not 0 <= t - last["t"] <= W: return None                                                  # too long ago (a new run), or the clock went back
        prev = self.items[mine[1]] if len(mine) > 1 else None
        base = last.get("base", last["title"])
        if last.get("flap"):                                                                          # inside a flapping run
            if level == "ok": self._mark(last, t, level)
            elif level in PROBLEMS and title == last["base"] and kind == last["kind"]:
                last["count"] += 1; last["last"] = detail[:2000]; self._mark(last, t, level)
            else: return None
        elif level in PROBLEMS and last["level"] == "ok" and prev and prev["level"] in PROBLEMS and not prev.get("flap") \
                and prev["kind"] == kind and prev.get("base", prev["title"]) == title:               # it recovered, and now it is back: that is flapping
            rec = last                                                                                # the recovery row folds into the problem row
            self.items.remove(rec); ops.append(("del", rec["id"]))
            last = prev
            first = last.get("first", last["t"])
            last.update(flap=True, base=title, first=first, count=last.get("count", 1) + 1, last=detail[:2000],
                        marks=[[first, CODE[last["level"]]], [rec["t"], "o"], [t, CODE[level]]])
        elif level in PROBLEMS and last["level"] == level and kind == last["kind"] and base == title:   # the same problem again, no recovery between
            last["first"] = last.get("first", last["t"]); last["count"] = last.get("count", 1) + 1; last["base"] = title; last["last"] = detail[:2000]
        else: return None
        last["level"], last["t"] = level, t
        self._compose(last)
        self.items.remove(last); self.items.append(last)                                             # newest position
        ops.append(("put", last))
        return last

    @staticmethod
    def _mark(row, t, level): row["marks"] = (row["marks"] + [[t, CODE[level]]])[-MAX_MARKS:]

    @staticmethod
    def _compose(row):
        """Title and detail of a folded row, from its counts and the latest occurrence's own detail."""
        n, cause = row["count"], row.get("last", "")
        if row.get("flap"):
            state = ("Recovered at " if row["level"] == "ok" else "Down since ") + iso_utc(row["marks"][-1][0]) + "."
            row["title"] = f"{row['base']} — flapped {n} times"
            row["detail"] = f"Flapped {n} times between {iso_utc(row['first'])} and {iso_utc(row['t'])}. {state}" + (f"\n\nLatest problem:\n{cause}" if cause else "")
        else:
            row["title"] = f"{row['base']} (×{n})"
            row["detail"] = f"Happened {n} times, first {iso_utc(row['first'])}, latest {iso_utc(row['t'])}." + (f"\n\nLatest:\n{cause}" if cause else "")
        row["detail"] = row["detail"][:3000]

    @staticmethod
    def _public(row): return {k: v for k, v in row.items() if k != "last"}        # the raw latest detail is only kept to rebuild `detail`

    # ------------------------------------------------------------------ the rest
    def clear(self):
        """Remove every event, in memory and on disk; returns how many there were. `rev` keeps growing (so a client that last saw
        an older one notices the change). Raises OSError if the file cannot be emptied, rather than pretending it worked."""
        with self.lock:
            n, old = len(self.items), self.items
            self.items = []
            if self.path:
                try: self._rewrite(strict=True)
                except OSError: self.items = old; raise            # nothing changed: it would all come back after a restart anyway
            self.rev += 1
            return n

    def query(self, limit=None, levels=None):
        """Newest first."""
        with self.lock:
            out = [self._public(e) for e in reversed(self.items) if not levels or e["level"] in levels]
        return out[:limit] if limit else out
