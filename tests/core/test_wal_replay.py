"""The run's WAL rebuilds its durable state exactly — after a clean run and after a SIGKILL
at any durable write.

Reasons:
  * invariant between runs (2026-11-24): replaying the WAL from scratch gives exactly the
    checkpoint. Before this round the WAL had no genesis, no symbol, no fee currency and no
    breaker trip, so it could NOT rebuild the state at all;
  * defect class from Phase 2, re-checked with a real kill: the breaker never un-trips on
    its own — if any durable record (WAL or audit log) says it tripped, recovery is tripped;
  * control negativo: a WAL with a fill removed or altered, or a checkpoint ahead of its WAL,
    is reported by verify() — the cuadre is not vacuous.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from treasuryforge import (
    Journal,
    MarketSimulator,
    MeanReversionAgent,
    PolicyConfig,
    PolicyEngine,
    Runner,
    SimExecutor,
    SimWallet,
)
from treasuryforge.ledger_replay import ReplayError, canonical, recover, replay, verify
from treasuryforge.types import Intent, MarketTick, Side

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from _crash_wal_child import CONFIG as CHILD_CONFIG

CFG = PolicyConfig(allowed_symbols=frozenset({"TOKEN"}), max_notional_per_tx=400.0,
                   max_tx_per_window=4, window_steps=6, max_drawdown_pct=0.2,
                   fee_rate=0.001, max_notional_per_window=800.0)


def _runner(journal: Journal, *, seed: int = 7, vol: float = 0.02, cfg: PolicyConfig = CFG,
            quote: float = 2_000.0, base: float = 5.0) -> Runner:
    return Runner(market=MarketSimulator(seed=seed, volatility=vol),
                  agent=MeanReversionAgent(window=10, threshold=0.01, trade_base=1.0),
                  policy=PolicyEngine(cfg), executor=SimExecutor(),
                  wallet=SimWallet(quote=quote, positions={"TOKEN": base}), journal=journal)


def test_replaying_the_wal_from_scratch_gives_exactly_the_checkpoint(tmp_path):
    j = Journal(str(tmp_path))
    report = _runner(j).run(300)
    assert len(report.fills) > 5 and report.discrepancies == []
    checkpoint = j.load_state()
    assert checkpoint["wal_seq"] == j.last_seq                     # checkpoint is current ...
    rebuilt = replay(j.read_ledger())
    assert rebuilt["wallet"] == checkpoint["wallet"]                # ... the money matches bit for bit
    assert canonical(rebuilt, CFG) == canonical(checkpoint, CFG)    # ... and so does every future decision


def test_the_wal_alone_reproduces_the_live_wallet_and_every_future_decision(tmp_path):
    j = Journal(str(tmp_path))
    runner = _runner(j)
    runner.run(300)
    rebuilt = replay(j.read_ledger())
    assert rebuilt["wallet"] == runner.wallet.snapshot()
    cfg, at_end = runner.policy.config, 299          # the last tick: from here both must decide alike
    from_wal = canonical({**rebuilt, "last_ts": at_end}, cfg)["policy"]
    in_memory = canonical({**rebuilt, "policy": runner.policy.snapshot(), "last_ts": at_end}, cfg)["policy"]
    assert from_wal == in_memory


@settings(max_examples=25, deadline=None)
@given(seed=st.integers(0, 10_000), vol=st.floats(0.005, 0.06),
       max_tx=st.integers(1, 6), window=st.integers(1, 12), dd=st.sampled_from([0.05, 0.1, 0.3]),
       spend=st.one_of(st.none(), st.floats(100.0, 2_000.0)), steps=st.integers(20, 250))
def test_property_replay_equals_recovery_for_arbitrary_runs(tmp_path_factory, seed, vol, max_tx,
                                                            window, dd, spend, steps):
    cfg = PolicyConfig(allowed_symbols=frozenset({"TOKEN"}), max_notional_per_tx=400.0,
                       max_tx_per_window=max_tx, window_steps=window, max_drawdown_pct=dd,
                       fee_rate=0.001, max_notional_per_window=spend)
    j = Journal(str(tmp_path_factory.mktemp("wal")))
    runner = _runner(j, seed=seed, vol=vol, cfg=cfg)
    report = runner.run(steps)
    assert report.discrepancies == []
    assert replay(j.read_ledger())["wallet"] == runner.wallet.snapshot()
    assert replay(j.read_ledger())["policy"]["tripped"] is runner.policy.tripped


# -- control negativo: the cuadre catches a WAL that does not match -----------------
def _rewrite(path: str, lines: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(e, separators=(",", ":"), sort_keys=True) + "\n" for e in lines)


def test_a_fill_missing_from_the_wal_is_reported(tmp_path):
    j = Journal(str(tmp_path))
    runner = _runner(j)
    runner.run(300)
    events = j.read_ledger()
    first_fill = next(i for i, e in enumerate(events) if e["kind"] == "fill")
    _rewrite(j.ledger_path, events[:first_fill] + events[first_fill + 1:])
    problems = verify(Journal(str(tmp_path)), runner.policy.config)
    assert len(problems) == 1 and problems[0].startswith("WAL replay != recovered state")


def test_an_altered_fill_price_is_reported(tmp_path):
    j = Journal(str(tmp_path))
    runner = _runner(j)
    runner.run(300)
    events = j.read_ledger()
    fill = next(e for e in events if e["kind"] == "fill")
    fill["price"] = fill["price"] * 0.99
    _rewrite(j.ledger_path, events)
    assert verify(Journal(str(tmp_path)), runner.policy.config) != []


def test_a_checkpoint_ahead_of_its_wal_is_reported(tmp_path):
    j = Journal(str(tmp_path))
    runner = _runner(j)
    runner.run(300)
    state = j.load_state()
    with open(j.state_path, "w", encoding="utf-8") as f:
        json.dump({**state, "wal_seq": j.last_seq + 5}, f)
    problems = verify(Journal(str(tmp_path)), runner.policy.config)
    assert problems[0] == f"checkpoint ahead of the WAL: wal_seq={j.last_seq + 5} > last WAL seq={j.last_seq}"


def test_an_event_before_any_genesis_cannot_be_replayed():
    with pytest.raises(ReplayError, match="seq=3 \\(fill\\) before any genesis"):
        replay([{"kind": "fill", "seq": 3}])


def test_events_of_other_kinds_are_ignored_by_the_replay():
    genesis = {"kind": "genesis", "seq": 1, "state": {"wallet": {"quote": 5.0}, "policy": {}}}
    assert replay([genesis, {"kind": "order", "seq": 2}]) == {"wallet": {"quote": 5.0}, "policy": {},
                                                               "wal_seq": 1}


def test_recovery_applies_only_the_wal_tail_the_checkpoint_lacks(tmp_path):
    j = Journal(str(tmp_path))
    runner = _runner(j)
    runner.run(300)
    full = j.load_state()
    events = j.read_ledger()
    # pretend the process died right after the last fill reached the WAL but before its checkpoint
    lagging = replay(events[:-1])
    with open(j.state_path, "w", encoding="utf-8") as f:
        json.dump(lagging, f)
    assert lagging["wal_seq"] < full["wal_seq"]
    cfg = runner.policy.config
    assert canonical(recover(Journal(str(tmp_path))), cfg) == canonical(full, cfg)


# -- a real SIGKILL at every durable write ---------------------------------------------
def _child(directory: str, kill_at: int, mode: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=ROOT)
    return subprocess.run([sys.executable, os.path.join(HERE, "_crash_wal_child.py"), directory,
                           str(kill_at), mode], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=60)


def _audit_announced_trip(path: str) -> bool:
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8") as f:
        lines = [line for line in f if line.endswith("\n")]       # a torn last line says nothing
    return any(json.loads(line)["entry"]["reason"].startswith("DENY:circuit_breaker") for line in lines)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL no existe en Windows; el CI corre en Linux")
def test_a_sigkill_at_every_durable_write_recovers_exactly_and_keeps_the_breaker(tmp_path):
    clean = _child(str(tmp_path / "clean"), 0, "before")
    assert clean.returncode == 0, clean.stderr
    total, fills, tripped, discrepancies = clean.stdout.split()
    assert int(fills) == 8 and tripped == "True" and discrepancies == "0"

    points = [(k, mode) for k in range(1, int(total) + 1) for mode in ("before", "halfway")]
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:   # each child owns its dir
        procs = list(pool.map(lambda p: _child(str(tmp_path / f"k{p[0]}-{p[1]}"), *p), points))

    failures, lagging = [], 0
    for (k, mode), proc in zip(points, procs):
        d = str(tmp_path / f"k{k}-{mode}")
        if proc.returncode != -signal.SIGKILL:
            failures.append(f"step {k} {mode}: exit {proc.returncode} {proc.stderr[-200:]}")
            continue
        j = Journal(os.path.join(d, "wal"))
        failures += [f"step {k} {mode}: {p}" for p in verify(j, CHILD_CONFIG)]
        state = recover(j)
        checkpoint = j.load_state()
        lagging += checkpoint is not None and checkpoint["wal_seq"] < j.last_seq
        durable_trip = (any(e["kind"] == "trip" for e in j.read_ledger())
                        or _audit_announced_trip(os.path.join(d, "audit.jsonl")))
        if durable_trip:
            engine = PolicyEngine(CHILD_CONFIG)
            engine.restore(state["policy"])
            wallet = SimWallet.from_snapshot(state["wallet"])
            verdict = engine.evaluate(Intent("TOKEN", Side.SELL, 0.1), MarketTick("TOKEN", 500.0, 999),
                                      wallet)                          # price fully recovered
            if verdict.allowed:
                failures.append(f"step {k} {mode}: breaker un-tripped after recovery")
    assert failures == []
    assert lagging > 0            # the WAL-tail path was really exercised, not only clean checkpoints
