"""Unit tests for scripts/run_autonomous.py."""

from __future__ import annotations

from collections import deque
from unittest.mock import MagicMock, patch

from scripts import preflight_arm
from scripts.run_autonomous import (
    _build_policy,
    _gate_open,
    _interval_sharpe,
    _maybe_execute,
    _trial_sharpes,
    build_parser,
)
from treasuryforge import policy_state
from treasuryforge.exchanges.bitso.executor import OrderHandle
from treasuryforge.journal import Journal
from treasuryforge.orders import IdempotentOrderManager, OrderState, Outcome
from treasuryforge.policy import PolicyConfig, PolicyEngine
from treasuryforge.types import Fill


def test_interval_sharpe_handles_degenerate_inputs():
    assert _interval_sharpe([]) is None                 # too few
    assert _interval_sharpe([0.01]) is None             # n < 2
    assert _interval_sharpe([0.005, 0.005]) is None     # zero variance
    s = _interval_sharpe([0.003, 0.001])                # mean 0.002, std 0.001 -> 2.0
    assert s is not None and abs(s - 2.0) < 1e-9


def test_trial_sharpes_aggregates_only_computable_coins():
    j_good = MagicMock(spec=Journal)
    j_good.read_ledger.return_value = [{"kind": "scalp", "r": 0.003}, {"kind": "scalp", "r": 0.001}]
    j_flat = MagicMock(spec=Journal)
    j_flat.read_ledger.return_value = [{"kind": "scalp", "r": 0.002}, {"kind": "scalp", "r": 0.002}]
    j_empty = MagicMock(spec=Journal)
    j_empty.read_ledger.return_value = []
    out = _trial_sharpes({"A": j_good, "B": j_flat, "C": j_empty})
    assert out == [2.0]                                 # only the coin with non-zero variance


def _policy(max_notional: float) -> PolicyEngine:
    return PolicyEngine(PolicyConfig(
        allowed_symbols=frozenset({"BTC"}),
        max_notional_per_tx=max_notional,
        max_tx_per_window=5,
        window_steps=3600,
        max_drawdown_pct=0.10,
        min_notional_per_tx=10.0,
        max_notional_per_window=100.0,
        spend_window_steps=3600,
        fee_rate=0.001,
    ))


def test_gate_open_requires_both_gate_and_committee_approval():
    journal = MagicMock(spec=Journal)
    journal.read_ledger.return_value = [
        {"kind": "scalp", "ts": 1000, "r": 0.01},
        {"kind": "scalp", "ts": 2000, "r": -0.005},
    ]

    with patch("scripts.run_autonomous._GATE") as mock_gate, \
         patch("treasuryforge.consultants.Committee") as mock_committee_cls:

        mock_gate_evaluate_res = MagicMock()
        mock_gate.evaluate.return_value = mock_gate_evaluate_res

        mock_committee = MagicMock()
        mock_committee_cls.return_value = mock_committee
        mock_comm_verdict = MagicMock()
        mock_committee.review.return_value = mock_comm_verdict

        # Case 1: Standard gate says False -> _gate_open returns False immediately
        mock_gate_evaluate_res.deploy = False
        assert _gate_open(journal) is False
        mock_committee.review.assert_not_called()

        # Case 2: Standard gate says True, Committee says False -> _gate_open returns False
        mock_gate_evaluate_res.deploy = True
        mock_comm_verdict.approved = False
        mock_comm_verdict.render.return_value = "VETO:regime"
        assert _gate_open(journal) is False
        mock_committee.review.assert_called_once()

        # Case 3: Both standard gate and Committee approve -> _gate_open returns True
        mock_comm_verdict.approved = True
        mock_committee.review.reset_mock()
        assert _gate_open(journal) is True
        mock_committee.review.assert_called_once()


def test_maybe_execute_calculates_notional_from_tier_and_collateral():
    live = {
        "info": MagicMock(),
        "master": "0xmaster",
        "exchange": MagicMock(),
        "two_phase": MagicMock(),
        "mgr": MagicMock()
    }
    # Mock collateral to $20 USDC
    live["info"].available_collateral.return_value = 20.0
    journal = MagicMock(spec=Journal)

    with patch("scripts.run_autonomous._gate_open", return_value=True):
        # Case A: tier = 0.01 (1%), notional = $0.20 < $10.0 -> Sigue en papel
        with patch("builtins.print") as mock_print:
            _maybe_execute(live, "USDC", "ENTER", journal, tier=0.01)
            live["two_phase"].assert_not_called()
            printed_msgs = "".join(call[0][0] for call in mock_print.call_args_list)
            assert "Sigue en papel" in printed_msgs

        # Case B: tier = 0.55 (55%), notional = $11.0 >= $10.0 -> Live trade executed
        live["two_phase"].reset_mock()
        mock_mgr_instance = MagicMock()
        live["mgr"].return_value = mock_mgr_instance

        _maybe_execute(live, "USDC", "ENTER", journal, tier=0.55)

        # Verify the available_collateral call
        live["info"].available_collateral.assert_called_with("0xmaster")
        # Verify two_phase initialization with correct max_notional_usd (1.2 * 11.0 = 13.2)
        live["two_phase"].assert_called_once_with(
            live["exchange"](), live["info"], "0xmaster", max_notional_usd=13.2
        )
        # Verify submission
        mock_mgr_instance.submit.assert_called_once()


def test_maybe_execute_policy_denies_oversized_enter():
    # tier 0.55 of $20 = $11 notional, but the per-tx cap is $4 -> policy DENIES, no order.
    live = {"info": MagicMock(), "master": "0xm", "exchange": MagicMock(),
            "two_phase": MagicMock(), "mgr": MagicMock(),
            "policy": _policy(max_notional=4.0), "policy_journal": MagicMock(spec=Journal)}
    live["info"].available_collateral.return_value = 20.0
    journal = MagicMock(spec=Journal)

    with patch("scripts.run_autonomous._gate_open", return_value=True), \
         patch("builtins.print") as mock_print:
        _maybe_execute(live, "BTC", "ENTER", journal, tier=0.55, price=100.0)
        live["two_phase"].assert_not_called()                 # blocked before the rail
        printed = "".join(c[0][0] for c in mock_print.call_args_list)
        assert "policy dispose" in printed and "DENY:notional" in printed


def test_maybe_execute_policy_allows_and_registers_fill(tmp_path):
    # tier 0.55 of $20 = $11 notional, within the $15 cap -> ALLOW, submit, and record the fill.
    # The manager answers with the REAL OrderState (the old test faked state.value = "FILLED",
    # which the real enum never is — "filled" — and hid that live fills were never counted).
    policy = _policy(max_notional=15.0)
    pj = Journal(str(tmp_path / "policy_live"))
    live = {"info": MagicMock(), "master": "0xm", "exchange": MagicMock(),
            "two_phase": MagicMock(), "mgr": MagicMock(), "policy": policy, "policy_journal": pj}
    live["info"].available_collateral.return_value = 20.0
    mgr_instance = MagicMock()
    mgr_instance.submit.return_value = Outcome("auto:BTC:1", OrderState.FILLED, reason="")
    live["mgr"].return_value = mgr_instance
    journal = MagicMock(spec=Journal)

    with patch("scripts.run_autonomous._gate_open", return_value=True):
        _maybe_execute(live, "BTC", "ENTER", journal, tier=0.55, price=100.0)
        mgr_instance.submit.assert_called_once()
        assert len(policy._recent_ts) == 1                    # register_fill counted it
    # persisted twice: when the anchor was fixed, and after the fill
    assert [e["state"]["recent_ts"] == [] for e in pj.read_ledger()] == [True, False]


def test_maybe_execute_alerts_on_gate_cross_once():
    import scripts.run_autonomous as ra
    ra._GATE_ALERTED.clear()
    live = {"info": MagicMock(), "master": "0xm", "exchange": MagicMock(),
            "two_phase": MagicMock(), "mgr": MagicMock(),
            "policy": _policy(max_notional=4.0), "policy_journal": MagicMock(spec=Journal)}
    live["info"].available_collateral.return_value = 20.0   # tier 0.55 -> $11 > $4 cap -> policy denies
    journal = MagicMock(spec=Journal)

    with patch("scripts.run_autonomous._gate_open", return_value=True), \
         patch("scripts.run_autonomous._notify") as mock_notify:
        _maybe_execute(live, "BTC", "ENTER", journal, tier=0.55, price=100.0)
        assert any("GATE OPEN" in c.args[0] for c in mock_notify.call_args_list)
        mock_notify.reset_mock()
        _maybe_execute(live, "BTC", "ENTER", journal, tier=0.55, price=100.0)   # same coin again
        assert not any("GATE OPEN" in c.args[0] for c in mock_notify.call_args_list)  # deduped


def test_notify_swallows_send_errors(monkeypatch):
    import scripts.run_autonomous as ra
    import scripts.telegram_report as tr

    def boom(text):
        raise RuntimeError("telegram down")

    monkeypatch.setattr(tr, "send", boom)
    ra._notify("x")                                          # must NOT raise -- trading is sacred


class _FillingTwoPhase:
    """Two-phase executor that lands and fills every order (the exchange side of the rail)."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def place_order(self, intent, origin_id):
        return OrderHandle(origin_id=origin_id, oid="oid-1", book="BTC", side=intent.side)

    def reconcile(self, handle, symbol):
        return Fill(symbol, handle.side, 0.11, 100.0, 0.0, 1, fee_currency="quote")


def _live(tmp_path, policy, collateral):
    info = MagicMock()
    info.available_collateral.return_value = collateral
    return {"info": info, "master": "0xm", "exchange": MagicMock(), "two_phase": _FillingTwoPhase,
            "mgr": lambda ex, _journal: IdempotentOrderManager(ex, Journal(str(tmp_path / "hl_live"))),
            "policy": policy, "policy_journal": Journal(str(tmp_path / policy_state.LIVE_DIR))}


def test_a_real_live_fill_counts_against_the_rate_limit(tmp_path):
    # defect 2026-11-24: `out.state.value in ("FILLED", "OPEN")` never matched the real enum, so
    # live fills never reached register_fill: rate limit and spend budget were inert in the loop.
    policy = PolicyEngine(PolicyConfig(allowed_symbols=frozenset({"BTC"}), max_notional_per_tx=50.0,
                                       max_tx_per_window=1, window_steps=3600, max_drawdown_pct=0.10,
                                       min_notional_per_tx=10.0, max_notional_per_window=100.0))
    live = _live(tmp_path, policy, collateral=20.0)
    with patch("scripts.run_autonomous._gate_open", return_value=True), patch("builtins.print") as out:
        _maybe_execute(live, "BTC", "ENTER", MagicMock(spec=Journal), tier=0.55, price=100.0)
        _maybe_execute(live, "BTC", "ENTER", MagicMock(spec=Journal), tier=0.55, price=100.0)
    assert len(policy._recent_ts) == 1
    printed = "".join(c.args[0] for c in out.call_args_list)
    assert "DENY:rate_limit" in printed                      # the 2nd entry is blocked by rule 6


def test_a_breaker_tripped_live_survives_a_restart_and_blocks_arming(tmp_path):
    # defect 2026-11-24: the loop persisted the policy only after a fill, so a breaker latched by a
    # denial (and the drawdown anchor) died with the process; Restart=always then traded again.
    cfg = _policy(max_notional=50.0).config
    first = PolicyEngine(cfg)
    with patch("scripts.run_autonomous._gate_open", return_value=True), patch("builtins.print"):
        _maybe_execute(_live(tmp_path, first, 100.0), "BTC", "ENTER", MagicMock(spec=Journal),
                       tier=0.11, price=100.0)                # anchors at 100 (and fills $11)
        _maybe_execute(_live(tmp_path, first, 85.0), "BTC", "ENTER", MagicMock(spec=Journal),
                       tier=0.15, price=100.0)                # 85 < 90 floor -> trips, no order
    assert first.tripped
    # --- restart: a new process rebuilds the policy from disk ---
    info = MagicMock()
    info.available_collateral.return_value = 100.0           # collateral recovered meanwhile
    args = MagicMock(max_notional_pct=0.5, max_tx=5, policy_window=3600, max_dd=0.10, max_spend_pct=1.0,
                     max_data_age=120)
    revived, _ = _build_policy(info, "0xm", ["BTC"], args, state_dir=str(tmp_path))
    assert revived.tripped
    assert policy_state.latest(Journal(str(tmp_path / policy_state.LIVE_DIR)))["starting_equity"] == 100.0
    assert preflight_arm._check_latch(str(tmp_path)) is False


def test_a_stale_bar_is_refused_by_rule_3_in_the_armed_loop(tmp_path):
    # defect 2026-11-24: the live unit's comment said staleness "stays live", but the loop never
    # set max_staleness_ns nor passed a data age, so rule 3 was inert. Now the bar's age counts.
    info = MagicMock()
    info.available_collateral.return_value = 20.0
    args = build_parser().parse_args(["--arm", "--allow-high-limits", "--tier", "0.55"])
    policy, _ = _build_policy(info, "0xm", ["BTC"], args, state_dir=str(tmp_path))
    assert policy.config.max_staleness_ns == 120 * 1_000_000_000
    live = _live(tmp_path, policy, collateral=20.0)
    with patch("scripts.run_autonomous._gate_open", return_value=True), patch("builtins.print") as out:
        _maybe_execute(live, "BTC", "ENTER", MagicMock(spec=Journal), tier=0.55, price=100.0,
                       data_age_ns=121 * 1_000_000_000)
    assert "DENY:stale_data" in "".join(c.args[0] for c in out.call_args_list)
    assert policy._recent_ts == deque()                        # nothing reached the book


def test_the_armed_allowlist_is_the_reviewed_markets_unless_opted_in(tmp_path):
    info = MagicMock()
    info.available_collateral.return_value = 1000.0
    scanned = ["BTC", "FRESHPUMP", "ETH"]
    reviewed, _ = _build_policy(info, "0xm", scanned, build_parser().parse_args(["--arm"]),
                                state_dir=str(tmp_path / "a"))
    opted, _ = _build_policy(info, "0xm", scanned,
                             build_parser().parse_args(["--arm", "--allow-new-markets"]),
                             state_dir=str(tmp_path / "b"))
    assert reviewed.config.allowed_symbols == {"BTC", "ETH"}
    assert opted.config.allowed_symbols == set(scanned)
