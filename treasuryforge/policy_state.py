"""The LIVE policy engine's latched state, persisted and read in ONE place.

scripts/run_autonomous.py writes it and scripts/preflight_arm.py reads it. Until 2026-11-24
they disagreed — different directory ('policy_live' vs 'policy') and different key ('tripped'
vs '_tripped') — so the arm preflight's latch check passed whatever the breaker said, and the
autonomous loop only persisted after a fill (never after the drawdown anchor was fixed or the
breaker latched), so a restart re-anchored the floor to the post-loss equity and un-tripped
the breaker: the Phase-2 bug, alive in the one loop that trades.

Each snapshot is one WAL event; the latest one is the state.
"""

from __future__ import annotations

from .journal import Journal
from .policy import PolicyEngine

KIND = "policy_state"
LIVE_DIR = "policy_live"          # under the state directory


def latched(policy: PolicyEngine) -> tuple[float | None, bool]:
    """What must survive a restart no matter what: the drawdown anchor and the breaker."""
    snap = policy.snapshot()
    return snap["starting_equity"], snap["tripped"]


def persist(journal: Journal, policy: PolicyEngine, ts: int) -> None:
    journal.append_event({"kind": KIND, "ts": ts, "state": policy.snapshot()})


def latest(journal: Journal) -> dict | None:
    snaps = [e["state"] for e in journal.read_ledger() if e.get("kind") == KIND]
    return snaps[-1] if snaps else None


def restore_into(policy: PolicyEngine, journal: Journal) -> bool:
    """Restore the latest persisted state; False if there is none yet."""
    state = latest(journal)
    if state is not None:
        policy.restore(state)
    return state is not None


def is_tripped(journal: Journal) -> bool:
    state = latest(journal)
    return bool(state and state.get("tripped"))
