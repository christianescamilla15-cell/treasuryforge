"""Crash-only durable state — fixes a real money-relevant bug.

Phase-2 discovery found that the PolicyEngine's latched state (tripped breaker,
drawdown anchor, rate/spend windows) and the run ledger lived only in memory. A
crash + restart silently UN-TRIPPED a latched drawdown breaker and re-anchored
the drawdown floor to the post-loss equity — i.e. the safety stop evaporated
exactly when it mattered.

This module persists that state durably:
  - the ledger is an append-only WAL (one JSON line per event, fsync'd), and every
    event carries a monotonic `seq`;
  - the latched state is checkpointed atomically (temp file + os.replace, which
    is atomic on both POSIX and Windows) so a crash mid-write can never leave a
    half-written checkpoint. The checkpoint records `wal_seq`, the last WAL event it
    already includes, so recovery knows exactly which WAL tail to replay on top.

"Crash-only": recovery is the normal path. A torn final ledger line (process
killed mid-write) is tolerated on read AND cut off when the journal is reopened:
otherwise the next append would be glued onto the fragment and that good event
would become unreadable too (a real loss, reproduced in the tests).
"""

from __future__ import annotations

import json
import os
import tempfile

_TAIL_CHUNK = 4096


class Journal:
    def __init__(self, directory: str) -> None:
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self.ledger_path = os.path.join(directory, "ledger.jsonl")
        self.state_path = os.path.join(directory, "state.json")
        self._repair_torn_tail()
        self.last_seq = max((int(e.get("seq", 0)) for e in self.read_ledger()), default=0)

    def _repair_torn_tail(self) -> None:
        """Cut an unterminated last line (a crash mid-append) back to the last newline."""
        if not os.path.exists(self.ledger_path):
            return
        with open(self.ledger_path, "rb+") as f:
            end = f.seek(0, os.SEEK_END)
            if end == 0:
                return
            f.seek(end - 1)
            if f.read(1) == b"\n":
                return
            pos = end
            cut = 0
            while pos > 0:                      # scan backwards for the last complete line
                start = max(0, pos - _TAIL_CHUNK)
                f.seek(start)
                nl = f.read(pos - start).rfind(b"\n")
                if nl >= 0:
                    cut = start + nl + 1
                    break
                pos = start
            f.truncate(cut)
            f.flush()
            os.fsync(f.fileno())

    def append_event(self, event: dict) -> int:
        """Durably append one event; returns the `seq` it was stamped with."""
        seq = self.last_seq + 1
        line = json.dumps({**event, "seq": seq}, separators=(",", ":"), sort_keys=True)
        with open(self.ledger_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.last_seq = seq
        return seq

    def checkpoint(self, state: dict) -> None:
        """Atomically replace the checkpoint. Never leaves a partial file.

        The stored state is stamped with `wal_seq` = the last event appended so far, i.e.
        the checkpoint already includes every WAL event up to that seq."""
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({**state, "wal_seq": self.last_seq}, f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)   # atomic on POSIX and Windows
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    def load_state(self) -> dict | None:
        if not os.path.exists(self.state_path):
            return None
        with open(self.state_path, encoding="utf-8") as f:
            return json.load(f)

    def read_ledger(self) -> list[dict]:
        if not os.path.exists(self.ledger_path):
            return []
        out: list[dict] = []
        with open(self.ledger_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    # a torn last line from a crash mid-write — safe to drop
                    pass
        return out
