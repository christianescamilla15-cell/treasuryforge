"""Live supervisor — the execution-safety layer wired into one guarded step.

Proves the orchestration: startup refuses on a bad preflight; a step halts (and
places NOTHING) on stale data or a tripped dead-man's switch; an approved intent
is routed through the idempotent manager; every step beats the watchdog; and the
supervisor fires the fail-safe when the loop stops beating. All clocks/feeds/exec
are injected — no network, keys, or wall-clock.
"""

from __future__ import annotations

import dataclasses

import pytest

from treasuryforge.exchanges.bitso.errors import NON_RETRYABLE, BitsoError
from treasuryforge.exchanges.bitso.executor import OrderHandle, Unfilled
from treasuryforge.journal import Journal
from treasuryforge.live import LiveSupervisor, StepKind, StepResult
from treasuryforge.orders import IdempotentOrderManager, OrderState, Outcome
from treasuryforge.policy import PolicyConfig, PolicyEngine
from treasuryforge.preflight import PreflightInputs
from treasuryforge.staleness import NS_PER_S, StalenessGate
from treasuryforge.types import Fill, Intent, MarketTick, Side
from treasuryforge.wallet import SimWallet
from treasuryforge.watchdog import DeadMansSwitch

W = 1_700_000_000 * NS_PER_S       # a sane wall-clock base (ns)
M = 50_000 * NS_PER_S


class FakeAgent:
    def __init__(self, intent):
        self.intent = intent

    def decide(self, tick, wallet):
        return self.intent


class FakeExec:
    def __init__(self, land=True):
        self.land = land
        self.placed = []

    def place_order(self, intent, origin_id):
        self.placed.append(origin_id)
        return OrderHandle(origin_id=origin_id, oid=f"oid-{origin_id}", book="btc_mxn", side=intent.side)

    def reconcile(self, handle, symbol):
        if self.land:
            return Fill(symbol=symbol, side=handle.side, base_amount=0.001, price=1e6,
                        fee=0.0, ts=1, fee_currency="base")
        return Unfilled(handle, "no fills yet")


def _cfg(**over):
    base = dict(allowed_symbols=frozenset({"BTC"}), max_notional_per_tx=1e9,
                max_tx_per_window=100, window_steps=10, max_drawdown_pct=0.5,
                max_notional_per_window=1e12, max_staleness_ns=10 * NS_PER_S)
    base.update(over)
    return PolicyConfig(**base)


def _sup(tmp_path, *, intent=None, land=True, wall=W, mono=M, timeout=30.0, max_age=5 * NS_PER_S,
         cfg=None):
    ex = FakeExec(land=land)
    sup = LiveSupervisor(
        policy=PolicyEngine(cfg or _cfg()),
        agent=FakeAgent(intent),
        orders=IdempotentOrderManager(ex, Journal(str(tmp_path / "orders"))),
        watchdog=DeadMansSwitch(str(tmp_path / "hb.json"), timeout_s=timeout),
        staleness=StalenessGate(max_data_age_ns=max_age),
        wall_ns=lambda: wall,
        mono_ns=lambda: mono,
    )
    return sup, ex


def _tick():
    return MarketTick("BTC", 1_000_000.0, ts=1)


def _buy():
    return Intent("BTC", Side.BUY, 0.001)


# -- startup -----------------------------------------------------------------
def _inputs(tmp_path, **over):
    base = dict(mode="live", config=_cfg(), journal_dir=str(tmp_path / "j"),
                has_credentials=True, now_wall=1_700_000_000.0, exchange_reachable=True,
                data_age_s=1.0, clock_skew_s=0.3)
    base.update(over)
    return PreflightInputs(**base)


def test_start_refuses_on_bad_preflight(tmp_path):
    sup, _ = _sup(tmp_path)
    assert not sup.start(_inputs(tmp_path, has_credentials=False)).ready


def test_start_ready_on_healthy_preflight(tmp_path):
    sup, _ = _sup(tmp_path)
    assert sup.start(_inputs(tmp_path)).ready


# -- the guarded step --------------------------------------------------------
def test_stale_data_halts_and_places_nothing(tmp_path):
    sup, ex = _sup(tmp_path, intent=_buy(), max_age=5 * NS_PER_S)
    sup.observe_data(W - 60 * NS_PER_S)            # data is 60s old, budget 5s
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.HALTED_STALE and not r.traded
    assert ex.placed == []                          # nothing routed to the exchange


def test_no_data_observed_halts(tmp_path):
    sup, ex = _sup(tmp_path, intent=_buy())
    r = sup.step(_tick(), SimWallet(10_000))        # never observed data
    assert r.kind is StepKind.HALTED_STALE and ex.placed == []


def test_fresh_allowed_intent_routes_through_idempotent_submit(tmp_path):
    sup, ex = _sup(tmp_path, intent=_buy(), land=True)
    sup.observe_data(W)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.FILLED and r.traded
    assert ex.placed == ["live:BTC:1"]              # deterministic origin_id


def test_resting_order_reports_open(tmp_path):
    sup, _ = _sup(tmp_path, intent=_buy(), land=False)    # accepted, no fill yet
    sup.observe_data(W)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.OPEN


def test_hold_when_agent_has_no_signal(tmp_path):
    sup, ex = _sup(tmp_path, intent=None)
    sup.observe_data(W)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.HOLD and ex.placed == []


def test_policy_denial_blocks_order(tmp_path):
    sup, ex = _sup(tmp_path, intent=Intent("SCAM", Side.BUY, 0.001))   # not in allowlist
    sup.observe_data(W)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.DENIED and "allowlist" in r.reason and ex.placed == []


def test_step_beats_the_watchdog(tmp_path):
    sup, _ = _sup(tmp_path, intent=None)
    sup.observe_data(W)
    sup.step(_tick(), SimWallet(10_000))
    assert sup.watchdog.read().ts == W / NS_PER_S   # liveness recorded


def test_tripped_dead_man_switch_halts_step(tmp_path):
    sup, ex = _sup(tmp_path, intent=_buy(), timeout=10.0)
    sup.watchdog.beat(now=100.0)
    sup.watchdog.supervise(now=200.0, on_trip=lambda r: None)   # trip it
    sup.observe_data(W)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.HALTED_DEAD and ex.placed == []


# -- dead-man's switch -------------------------------------------------------
def test_supervise_fires_failsafe_when_loop_stops_beating(tmp_path):
    sup, _ = _sup(tmp_path, intent=None, timeout=10.0)
    sup.observe_data(W)
    sup.step(_tick(), SimWallet(10_000))            # beats at W/1e9 = 1.7e9 s
    calls = []
    fired = sup.supervise(now_wall_s=W / NS_PER_S + 20.0, on_trip=calls.append)   # 20s later
    assert fired and len(calls) == 1


# -- mutation hardening: exact StepKind values, reasons, frozen result --------
def test_step_kind_values_are_exact():
    assert [k.value for k in StepKind] == [
        "HALTED_DEAD", "HALTED_STALE", "HOLD", "DENIED", "SUBMITTED", "FILLED", "OPEN", "REJECTED"]


def test_step_result_frozen_and_outcome_defaults_none():
    r = StepResult(StepKind.HOLD, "x")
    assert r.outcome is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.kind = StepKind.FILLED


def test_traded_flag_per_kind():
    traded = {StepKind.SUBMITTED, StepKind.FILLED, StepKind.OPEN}
    for k in StepKind:
        assert StepResult(k, "x").traded == (k in traded)


def test_dead_man_reason_exact(tmp_path):
    sup, _ = _sup(tmp_path, intent=_buy(), timeout=10.0)
    sup.watchdog.beat(now=100.0)
    sup.watchdog.supervise(now=200.0, on_trip=lambda r: None)
    sup.observe_data(W)
    assert sup.step(_tick(), SimWallet(10_000)).reason == "dead-man's switch tripped"


def test_hold_reason_exact(tmp_path):
    sup, _ = _sup(tmp_path, intent=None)
    sup.observe_data(W)
    assert sup.step(_tick(), SimWallet(10_000)).reason == "no signal"


# -- mutation hardening (mutmut 3): step() hands each guard the RIGHT values ----------
class SpyAgent(FakeAgent):
    def __init__(self, intent):
        super().__init__(intent)
        self.seen = []

    def decide(self, tick, wallet):
        self.seen.append((tick, wallet))
        return self.intent


class SpyPolicy(PolicyEngine):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.kwargs = []

    def evaluate(self, intent, tick, wallet, **kwargs):
        self.kwargs.append(kwargs)
        return super().evaluate(intent, tick, wallet, **kwargs)


class SpyOrders:
    """Stands in for the idempotent manager: records the call, answers a fixed Outcome."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def submit(self, intent, origin_id, symbol):
        self.calls.append((intent, origin_id, symbol))
        return self.outcome


def test_stale_halt_carries_the_gate_reason(tmp_path):
    sup, _ = _sup(tmp_path, intent=_buy(), max_age=5 * NS_PER_S)
    sup.observe_data(W - 60 * NS_PER_S)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.reason == f"stale data: age {60 * NS_PER_S}ns > budget {5 * NS_PER_S}ns"


def test_step_feeds_the_monotonic_clock_to_the_gate(tmp_path):
    # wall advances 1 s while the monotonic clock advances 100 s: only a gate that
    # receives BOTH clocks can see the drift and halt
    clocks = {"wall": W, "mono": M}
    sup, _ = _sup(tmp_path, intent=None)
    sup.wall_ns = lambda: clocks["wall"]
    sup.mono_ns = lambda: clocks["mono"]
    sup.observe_data(W)
    assert sup.step(_tick(), SimWallet(10_000)).kind is StepKind.HOLD
    clocks["wall"] += NS_PER_S
    clocks["mono"] += 100 * NS_PER_S
    sup.observe_data(clocks["wall"])
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.HALTED_STALE and r.reason.startswith("clock drift")


def test_agent_decides_on_the_tick_and_wallet_it_was_given(tmp_path):
    sup, _ = _sup(tmp_path, intent=None)
    sup.agent = SpyAgent(None)
    sup.observe_data(W)
    tick, wallet = _tick(), SimWallet(10_000)
    sup.step(tick, wallet)
    assert sup.agent.seen == [(tick, wallet)]


def test_policy_gets_the_measured_data_age(tmp_path):
    sup, _ = _sup(tmp_path, intent=_buy())
    sup.policy = SpyPolicy(_cfg())
    sup.observe_data(W - 2 * NS_PER_S)                 # data is 2 s old
    sup.step(_tick(), SimWallet(10_000))
    assert sup.policy.kwargs == [{"data_age_ns": 2 * NS_PER_S}]


def test_order_is_submitted_with_the_intent_origin_and_symbol(tmp_path):
    outcome = Outcome(origin_id="o-1", state=OrderState.FILLED, reason="filled")
    sup, _ = _sup(tmp_path, intent=_buy())
    sup.orders = SpyOrders(outcome)
    sup.origin_for = lambda intent, tick: f"{intent.side.value}:{intent.symbol}:{tick.ts}"
    sup.observe_data(W)
    sup.step(_tick(), SimWallet(10_000))
    (intent, origin_id, symbol), = sup.orders.calls
    assert intent == _buy() and origin_id == f"{Side.BUY.value}:BTC:1" and symbol == "BTC"


def test_unmapped_order_state_reports_submitted_with_its_outcome(tmp_path):
    # an accepted order whose fate is still unknown is SUBMITTED (it traded), and the
    # result carries the manager's own reason and outcome for the caller to act on
    outcome = Outcome(origin_id="o-1", state=OrderState.UNKNOWN, reason="POST timed out")
    sup, _ = _sup(tmp_path, intent=_buy())
    sup.orders = SpyOrders(outcome)
    sup.observe_data(W)
    r = sup.step(_tick(), SimWallet(10_000))
    assert r.kind is StepKind.SUBMITTED and r.traded
    assert r.reason == "POST timed out" and r.outcome is outcome


# -- rules 6 and 7 see what the live loop executed (defect 2026-11-24) ---------
# step() never called policy.register_fill, so the rate limit and the spend budget never
# counted a live order: both rules were inert on the live path.
def test_a_live_fill_counts_against_the_rate_limit(tmp_path):
    sup, ex = _sup(tmp_path, intent=_buy(), cfg=_cfg(max_tx_per_window=1))
    sup.observe_data(W)
    assert sup.step(_tick(), SimWallet(10_000)).kind is StepKind.FILLED
    second = sup.step(MarketTick("BTC", 1_000_000.0, ts=2), SimWallet(10_000))
    assert second.kind is StepKind.DENIED and second.reason.startswith("DENY:rate_limit")
    assert ex.placed == ["live:BTC:1"]


def test_a_live_fill_spends_its_filled_notional_from_the_budget(tmp_path):
    # the fill is 0.001 BTC @ 1e6 = 1000 of quote; a 1500 budget allows one, not two
    sup, _ = _sup(tmp_path, intent=_buy(), cfg=_cfg(max_notional_per_window=1500.0))
    sup.observe_data(W)
    sup.step(_tick(), SimWallet(10_000))
    assert sup.policy.snapshot()["spend"] == [[1, 1000.0]]
    second = sup.step(MarketTick("BTC", 1_000_000.0, ts=2), SimWallet(10_000))
    assert second.reason.startswith("DENY:spend_budget")


def test_a_resting_order_is_charged_at_its_intent_notional(tmp_path):
    sup, _ = _sup(tmp_path, intent=Intent("BTC", Side.BUY, 0.002), land=False)
    sup.observe_data(W)
    assert sup.step(_tick(), SimWallet(10_000)).kind is StepKind.OPEN
    assert sup.policy.snapshot()["spend"] == [[1, 2000.0]]


def test_a_replayed_tick_is_charged_once(tmp_path):
    # after a restart the feed may replay the last tick: same origin_id -> the manager replays
    # the fill, and the windows must not count it twice
    sup, ex = _sup(tmp_path, intent=_buy(), cfg=_cfg(max_tx_per_window=2))
    sup.observe_data(W)
    sup.step(_tick(), SimWallet(10_000))
    again = sup.step(_tick(), SimWallet(10_000))
    assert again.kind is StepKind.FILLED and ex.placed == ["live:BTC:1"]
    assert sup.policy.snapshot()["recent_ts"] == [1]


def test_a_denied_or_rejected_step_charges_nothing(tmp_path):
    sup, _ = _sup(tmp_path, intent=Intent("ETH", Side.BUY, 0.001))     # not in the allowlist
    sup.observe_data(W)
    assert sup.step(MarketTick("ETH", 1.0, ts=1), SimWallet(10_000)).kind is StepKind.DENIED
    assert sup.policy.snapshot()["recent_ts"] == []

    class Rejecting(FakeExec):
        def place_order(self, intent, origin_id):
            raise BitsoError(NON_RETRYABLE, "0379", "insufficient funds", 400)

    sup2, _ = _sup(tmp_path / "r", intent=_buy())
    sup2.orders = IdempotentOrderManager(Rejecting(), Journal(str(tmp_path / "r" / "orders")))
    sup2.observe_data(W)
    assert sup2.step(_tick(), SimWallet(10_000)).kind is StepKind.REJECTED
    assert sup2.policy.snapshot()["recent_ts"] == []
