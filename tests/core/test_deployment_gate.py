"""The deployment gate can only WITHHOLD capital — never spend it. These tests prove
it stays HOLD on every unproven track record and only releases the micro tier when DSR,
net APR, intervals AND days all clear, sizing the freshly-promoted edge down to tier."""

from __future__ import annotations

import math

import pytest

from treasuryforge.backtest.metrics import deflated_sharpe_ratio
from treasuryforge.deployment_gate import DeploymentGate, GatedStrategy, GateVerdict
from treasuryforge.risk.stages import STAGE_CAPITAL, Stage
from treasuryforge.types import Intent, MarketTick, Side
from treasuryforge.wallet import SimWallet

# A strong, low-variance, positive series spanning ~20 days -> clears every gate.
_STRONG = [0.003, 0.001] * 25                       # n=50, mean 0.002, sr 2.0
_SPAN_20D = [i * (20 * 86400 // 49) for i in range(50)]   # max-min ~= 20 days


def test_strong_record_captures_a_passing_dsr() -> None:
    # ground truth: the realistic strong series really does clear the 0.60 DSR bar
    assert deflated_sharpe_ratio(_STRONG, n_trials=1) >= 0.60


def test_default_gate_deploys_on_strong_record_at_micro_tier() -> None:
    v = DeploymentGate().evaluate(_STRONG, _SPAN_20D)
    assert v.deploy is True
    assert v.tier_fraction == STAGE_CAPITAL[Stage.MICRO_CAPITAL] == 0.01
    assert v.n == 50 and v.days >= 14.0


def test_trial_sharpes_deflates_dsr_and_blocks_a_wide_scan() -> None:
    # _STRONG clears the gate as a single trial. Evaluated as ONE of 50 candidates, the
    # multiple-testing deflation raises the benchmark so the SAME record no longer deploys --
    # a wider universe cannot manufacture a false edge.
    trial_sharpes = [-2.0 + 4.0 * i / 49 for i in range(50)]   # 50 spread per-coin Sharpes
    single = DeploymentGate().evaluate(_STRONG, _SPAN_20D)
    wide = DeploymentGate().evaluate(_STRONG, _SPAN_20D, trial_sharpes=trial_sharpes)
    assert single.deploy is True
    assert wide.dsr < single.dsr             # deflation lowered the survival probability
    assert wide.deploy is False              # and pushed it below the 0.60 bar


def test_blocks_on_too_few_intervals() -> None:
    v = DeploymentGate().evaluate([0.002] * 10, list(range(0, 10 * 86400, 86400)))
    assert v.deploy is False
    assert "insufficient" in v.reason and v.tier_fraction == 0.0


def test_blocks_on_all_zero_returns() -> None:
    v = DeploymentGate().evaluate([0.0] * 50, _SPAN_20D)
    assert v.deploy is False and "insufficient" in v.reason


def test_dsr_gate_isolated() -> None:
    # an impossible DSR bar fails ONLY on DSR even though APR + sample pass
    v = DeploymentGate(min_dsr=1.01).evaluate(_STRONG, _SPAN_20D)
    assert v.deploy is False and "DSR" in v.reason and "APR" not in v.reason


def test_apr_gate_isolated() -> None:
    # a 10000% APR bar fails ONLY on APR even though DSR + sample pass
    v = DeploymentGate(min_net_apr=100.0).evaluate(_STRONG, _SPAN_20D)
    assert v.deploy is False and "APR" in v.reason and "DSR" not in v.reason


def test_days_gate_isolated() -> None:
    # 50 strong intervals but compressed into 2 days -> fails ONLY on days
    span_2d = [i * (2 * 86400 // 49) for i in range(50)]
    v = DeploymentGate().evaluate(_STRONG, span_2d)
    assert v.deploy is False and "d <" in v.reason


class _FakeSignal:
    """Records whether it was consulted, so we can prove the gate short-circuits."""

    def __init__(self, intent: Intent | None) -> None:
        self.intent = intent
        self.calls = 0
        self.seen: tuple[MarketTick, SimWallet] | None = None

    def decide(self, tick: MarketTick, wallet: SimWallet) -> Intent | None:
        self.calls += 1
        self.seen = (tick, wallet)
        return self.intent


def _tick() -> MarketTick:
    return MarketTick("BTC", 1_000_000.0, ts=1)


def test_gated_strategy_stays_hold_and_never_consults_signal_when_blocked() -> None:
    sig = _FakeSignal(Intent("BTC", Side.BUY, 0.001))
    gs = GatedStrategy(sig, track_record=lambda: ([0.0] * 50, _SPAN_20D))
    assert gs.decide(_tick(), SimWallet(10_000)) is None
    assert sig.calls == 0                              # gated BEFORE the signal runs
    assert gs.last_verdict is not None and gs.last_verdict.deploy is False


def test_gated_strategy_releases_signal_capped_to_tier_when_cleared() -> None:
    sig = _FakeSignal(Intent("BTC", Side.BUY, 0.001))      # wants 0.001 BTC
    gs = GatedStrategy(sig, track_record=lambda: (_STRONG, _SPAN_20D))
    out = gs.decide(_tick(), SimWallet(10_000))
    assert out is not None and sig.calls == 1
    # tier budget = 1% * 10_000 = 100 quote -> 100 / 1_000_000 = 0.0001 BTC max
    assert out.base_amount == 0.0001
    assert "tier-capped" in out.reason


def test_tier_cap_passes_small_intent_through_unchanged() -> None:
    sig = _FakeSignal(Intent("BTC", Side.BUY, 0.00005))    # already under the 0.0001 cap
    gs = GatedStrategy(sig, track_record=lambda: (_STRONG, _SPAN_20D))
    out = gs.decide(_tick(), SimWallet(10_000))
    assert out is not None and out.base_amount == 0.00005 and "tier-capped" not in out.reason


def test_tier_cap_applies_to_quote_amount_orders() -> None:
    sig = _FakeSignal(Intent("BTC", Side.BUY, 0.0, quote_amount=500.0))  # wants 500 quote
    gs = GatedStrategy(sig, track_record=lambda: (_STRONG, _SPAN_20D))
    out = gs.decide(_tick(), SimWallet(10_000))
    assert out is not None and out.quote_amount == 100.0   # capped to the 1% tier budget


# -- the exact figures it reports, and where each bar sits -------------------------------------
_DSR = deflated_sharpe_ratio(_STRONG, n_trials=1)
_DAYS = _SPAN_20D[-1] / 86400
_APR = (math.prod(1 + r for r in _STRONG) - 1) / (_DAYS / 365)


def test_the_verdict_reports_exactly_what_it_measured() -> None:
    assert DeploymentGate().evaluate(_STRONG, _SPAN_20D) == GateVerdict(
        True, _DSR, pytest.approx(_APR), 50, _DAYS, 0.01, f"DSR {_DSR:.3f} & APR {_APR:+.1%} over 50 intervals / 20.0d")
    assert DeploymentGate(min_days=21).evaluate(_STRONG, _SPAN_20D) == GateVerdict(
        False, _DSR, pytest.approx(_APR), 50, _DAYS, 0.0, "20.0d < 21d live")
    assert DeploymentGate().evaluate(_STRONG[:29], _SPAN_20D) == GateVerdict(
        False, 0.0, 0.0, 29, _DAYS, 0.0, "insufficient track record (n=29 < 30)")


def test_a_record_of_a_few_hours_still_has_an_apr() -> None:
    half_a_day = [i * 43200 // 49 for i in range(50)]
    v = DeploymentGate().evaluate(_STRONG, half_a_day)
    assert (v.days, v.reason) == (0.5, "0.5d < 14d live") and v.apr == pytest.approx(_APR * _DAYS / 0.5)


def test_the_days_live_are_a_span_whatever_the_calendar_says() -> None:
    today = [1_766_000_000 + t for t in _SPAN_20D]
    assert DeploymentGate().evaluate(_STRONG, today) == DeploymentGate().evaluate(_STRONG, _SPAN_20D)


def test_every_bar_is_cleared_by_reaching_it() -> None:
    v = DeploymentGate().evaluate(_STRONG, _SPAN_20D)
    assert DeploymentGate(min_dsr=v.dsr, min_net_apr=v.apr, min_intervals=v.n, min_days=v.days).evaluate(
        _STRONG, _SPAN_20D).deploy is True


def _gated(intent: Intent, tick: MarketTick, wallet: SimWallet) -> Intent:
    sig = _FakeSignal(intent)
    out = GatedStrategy(sig, track_record=lambda: (_STRONG, _SPAN_20D)).decide(tick, wallet)
    assert out is not None and sig.seen == (tick, wallet)       # the signal sees the real tick and wallet
    return out


@pytest.mark.parametrize("wants, gets", [
    (Intent("BTC", Side.BUY, 100.0, reason="dip"), Intent("BTC", Side.BUY, 60.0, reason="dip [tier-capped 1%]")),
    (Intent("BTC", Side.BUY, 60.0, reason="dip"), Intent("BTC", Side.BUY, 60.0, reason="dip")),
    (Intent("BTC", Side.BUY, 0.0, quote_amount=31.0, reason="dip"),
     Intent("BTC", Side.BUY, 0.0, quote_amount=30.0, reason="dip [tier-capped 1%]")),
    (Intent("BTC", Side.BUY, 0.0, quote_amount=30.0, reason="dip"),
     Intent("BTC", Side.BUY, 0.0, quote_amount=30.0, reason="dip")),
])
def test_the_tier_is_a_share_of_everything_the_wallet_is_worth(wants: Intent, gets: Intent) -> None:
    # 1,000 in cash + 4,000 units at 0.50 = 3,000 -> 1% is 30, or 60 units
    assert _gated(wants, MarketTick("BTC", 0.5, 1), SimWallet(1_000.0, {"BTC": 4_000.0})) == gets


def test_without_a_price_the_tier_has_room_for_nothing() -> None:
    assert _gated(Intent("BTC", Side.BUY, 1.0), MarketTick("BTC", 0.0, 1), SimWallet(1_000.0)).base_amount == 0.0


# -- what isn't a number (docs/adr/0005) -----------------------------------------------------
_IMPOSSIBLE = (math.nan, math.inf, -math.inf)


@pytest.mark.parametrize("bad", _IMPOSSIBLE)
@pytest.mark.parametrize("where", [0, 25, 49])
def test_a_record_with_an_impossible_return_or_date_does_not_deploy(bad: float, where: int) -> None:
    returns, dates = list(_STRONG), list(_SPAN_20D)
    returns[where] = bad
    assert DeploymentGate().evaluate(returns, _SPAN_20D).deploy is False
    dates[where] = bad
    v = DeploymentGate().evaluate(_STRONG, dates)
    assert (v.deploy, v.days, v.reason) == (False, 0.0, "net APR +0.0% < 5%; 0.0d < 14d live")


@pytest.mark.parametrize("bar", ["min_dsr", "min_net_apr", "min_days"])
def test_a_bar_that_is_not_a_number_is_not_cleared(bar: str) -> None:
    v = DeploymentGate(**{bar: math.nan}).evaluate(_STRONG, _SPAN_20D)
    assert v.deploy is False and v.tier_fraction == 0.0 and v.reason.count(";") == 0


@pytest.mark.parametrize("intent", [Intent("BTC", Side.BUY, bad) for bad in (*_IMPOSSIBLE, -1.0)]
                         + [Intent("BTC", Side.BUY, 0.0, quote_amount=bad) for bad in (*_IMPOSSIBLE, -1.0)]
                         + [Intent("BTC", Side.BUY, 5.0, quote_amount=500.0)])
def test_the_tier_cap_does_not_turn_nonsense_into_an_order(intent: Intent) -> None:
    # trimmed to the cap, NaN used to come out as the largest order the tier allows
    gs = GatedStrategy(_FakeSignal(intent), track_record=lambda: (_STRONG, _SPAN_20D))
    assert gs.decide(_tick(), SimWallet(10_000)) is intent
