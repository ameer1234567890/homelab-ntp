"""A small persistent event log: what went wrong (and what recovered), shown in the web UI. Stdlib only."""
import json, os, threading, time

LEVELS = ("error", "warn", "ok", "info")


class EventLog:
    """Newest events are kept in memory (and in a JSONL file, if `path`), at most `size` of them.
    Every event gets an increasing `id`; `rev` is the latest id, so a client can tell cheaply whether anything new happened."""
    def __init__(self, path=None, size=500, now=time.time, log=print):
        self.path, self.size, self.now, self.log = path, max(10, int(size)), now, log
        self.lock, self.items, self.rev, self._since_compact = threading.Lock(), [], 0, 0
        self._load()

    def _load(self):
        if not self.path: return
        try:
            with open(self.path, encoding="utf-8") as fh: lines = fh.readlines()
        except OSError: return
        for ln in lines:
            try: e = json.loads(ln)
            except ValueError: continue
            if isinstance(e, dict) and isinstance(e.get("t"), (int, float)) and isinstance(e.get("id"), int) and e.get("level") in LEVELS:
                self.items.append({k: e.get(k, "") for k in ("id", "t", "level", "kind", "title", "detail")})
        self.items = self.items[-self.size:]
        self.rev = max((e["id"] for e in self.items), default=0)
        if len(lines) > self.size: self._rewrite()

    def _rewrite(self, strict=False):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                for e in self.items: fh.write(json.dumps(e, ensure_ascii=False) + "\n")
            os.replace(tmp, self.path); self._since_compact = 0
        except OSError as e:
            self.log(f"events: cannot rewrite {self.path}: {e}")
            if strict: raise

    def add(self, level, kind, title, detail="", t=None):
        """Record one event and return it. Never raises."""
        if level not in LEVELS: level = "info"
        with self.lock:
            self.rev += 1
            e = dict(id=self.rev, t=float(t if t is not None else self.now()), level=level, kind=str(kind)[:30],
                     title=str(title)[:160], detail=str(detail or "")[:3000])
            self.items.append(e)
            if len(self.items) > self.size: del self.items[:len(self.items) - self.size]
            if self.path:
                try:
                    with open(self.path, "a", encoding="utf-8") as fh: fh.write(json.dumps(e, ensure_ascii=False) + "\n")
                    self._since_compact += 1
                    if self._since_compact >= self.size: self._rewrite()
                except OSError as ex: self.log(f"events: cannot write {self.path}: {ex}")
            return dict(e)

    def clear(self):
        """Remove every event, in memory and on disk; returns how many there were. Ids keep counting up (so a client that last saw
        an older `rev` notices the change). Raises OSError if the file cannot be emptied, rather than pretending it worked."""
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
            out = [dict(e) for e in reversed(self.items) if not levels or e["level"] in levels]
        return out[:limit] if limit else out
