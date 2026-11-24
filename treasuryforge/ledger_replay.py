"""Rebuild the simulation run's durable state from its WAL alone — and check it.

The Runner's WAL carries four kinds of events:
  genesis  the full durable state at run start (wallet + policy latched state);
  anchor   the drawdown anchor the policy fixed on its first evaluation;
  fill     an execution: symbol, side, base, price, fee + fee currency, and the
           notional the rate/spend windows count;
  trip     the circuit breaker latched.

Two invariants make the WAL a real source of truth (verified at the end of every run):
  1. the checkpoint is never ahead of the WAL (its `wal_seq` <= the last WAL seq);
  2. replaying the WAL from scratch gives EXACTLY what recovery gives (checkpoint + the WAL
     tail it does not include). With an up-to-date checkpoint that is: replay == checkpoint.

"Exactly" is compared on the canonical form: the rate/spend windows pruned at the state's
`last_ts`, which is what any later evaluation would prune anyway — two states that agree
there make the same decision on every future intent. Replay applies fills through
SimWallet.apply_fill (the same code that moved the money), so floats match bit for bit.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable

from .journal import Journal
from .policy import PolicyConfig
from .types import Fill, Side
from .wallet import SimWallet

RUN_KINDS = frozenset({"genesis", "anchor", "fill", "trip"})


class ReplayError(ValueError):
    """The WAL cannot be replayed (an event before any genesis)."""


def fill_from_event(ev: dict) -> Fill:
    return Fill(symbol=ev["symbol"], side=Side(ev["side"]), base_amount=ev["base"],
                price=ev["price"], fee=ev["fee"], ts=ev["ts"], fee_currency=ev["fee_currency"])


def _apply(state: dict, ev: dict) -> None:
    kind, policy = ev["kind"], state["policy"]
    if kind == "anchor":
        policy["starting_equity"] = ev["starting_equity"]
    elif kind == "trip":
        policy["tripped"] = True
    else:                                                    # fill
        wallet = SimWallet.from_snapshot(state["wallet"])
        wallet.apply_fill(fill_from_event(ev))
        state["wallet"] = wallet.snapshot()
        policy["recent_ts"].append(ev["ts"])
        policy["spend"].append([ev["ts"], ev["notional"]])
    state["last_ts"] = ev["ts"]


def replay(events: Iterable[dict], start: dict | None = None) -> dict | None:
    """The durable state after applying `events` (non-run kinds are skipped) on top of
    `start` (None = from scratch: the state begins at the first genesis)."""
    state = copy.deepcopy(start)
    for ev in events:
        if ev.get("kind") not in RUN_KINDS:
            continue
        if ev["kind"] == "genesis":
            state = copy.deepcopy(ev["state"])
        elif state is None:
            raise ReplayError(f"WAL event seq={ev.get('seq')} ({ev['kind']}) before any genesis")
        else:
            _apply(state, ev)
        state["wal_seq"] = ev["seq"]
    return state


def recover(journal: Journal) -> dict | None:
    """Crash recovery: the checkpoint plus the WAL events it does not include yet."""
    checkpoint = journal.load_state()
    events = journal.read_ledger()
    if checkpoint is None:
        return replay(events)
    tail = [e for e in events if e.get("seq", 0) > checkpoint.get("wal_seq", 0)]
    return replay(tail, start=checkpoint)


def canonical(state: dict | None, config: PolicyConfig) -> dict | None:
    """The state as every FUTURE decision sees it: windows pruned at `last_ts` the way the
    engine prunes (an entry at ts <= now - window is evicted)."""
    if state is None:
        return None
    out = copy.deepcopy(state)
    last = out.get("last_ts")
    if last is not None:
        policy = out["policy"]
        policy["recent_ts"] = [t for t in policy["recent_ts"] if t > last - config.window_steps]
        policy["spend"] = [p for p in policy["spend"] if p[0] > last - config._spend_window]
    return out


def verify(journal: Journal, config: PolicyConfig) -> list[str]:
    """Cuadre of the durable state; an empty list means both invariants hold."""
    events = journal.read_ledger()
    last_seq = max((int(e.get("seq", 0)) for e in events), default=0)
    checkpoint = journal.load_state()
    problems = []
    if checkpoint is not None and checkpoint.get("wal_seq", 0) > last_seq:
        problems.append(f"checkpoint ahead of the WAL: wal_seq={checkpoint.get('wal_seq')} "
                        f"> last WAL seq={last_seq}")
    from_scratch = canonical(replay(events), config)
    recovered = canonical(recover(journal), config)
    if from_scratch != recovered:
        problems.append(f"WAL replay != recovered state: replay={from_scratch} recovered={recovered}")
    return problems
