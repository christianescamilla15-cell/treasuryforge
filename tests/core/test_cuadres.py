"""Cuadres internos: every order and every run must add up — checked by the domain on each run.

Reasons:
  * cuadre por orden (a lesson from production batch systems): what the wallet moved == notional at the
    reference price + adverse slippage + fee, in Decimal; the hand-written cases below use
    numbers exact in binary so the expected values are written, not computed;
  * fee in the wrong leg is a documented real defect class (Fill.fee_currency: Bitso charges
    a BUY fee in BASE; booking it in quote made every live BUY reconcile as a mismatch);
  * cuadre por corrida: per asset, sum of the fills == final - initial, nothing negative —
    across the stress market (jumps, crashes) the Runner already uses;
  * control negativo: executors with a known defect (fee twice, wrong leg, favorable
    slippage) and books with a lost fill or an unbooked deposit are reported.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from treasuryforge import (
    MarketSimulator,
    MeanReversionAgent,
    PolicyConfig,
    PolicyEngine,
    Runner,
    SimExecutor,
    SimWallet,
)
from treasuryforge.control_totals import (
    ABS_TOL,
    ControlTotals,
    breakdown,
    check_order,
    control_totals,
    reconcile_balances,
)
from treasuryforge.marketlab import Regime, SyntheticMarket
from treasuryforge.types import Fill, Intent, MarketTick, Side

D = Decimal


# -- breakdown written by hand (binary-exact numbers) ------------------------------
def test_buy_breaks_down_into_reference_notional_slippage_and_quote_fee():
    b = breakdown(Fill("T", Side.BUY, 2.0, 100.25, 0.5, 0), ref_price=100.0)
    assert (b.ref_notional, b.slippage, b.fee_quote, b.fee_base) == (D(200), D("0.5"), D("0.5"), D(0))
    assert (b.quote_delta, b.base_delta) == (D(-201), D(2))


def test_sell_breaks_down_into_reference_notional_minus_slippage_and_fee():
    b = breakdown(Fill("T", Side.SELL, 2.0, 99.75, 0.25, 0), ref_price=100.0)
    assert (b.ref_notional, b.slippage) == (D(200), D("0.5"))
    assert (b.quote_delta, b.base_delta) == (D("199.25"), D(-2))


def test_a_buy_fee_charged_in_base_reduces_the_base_received_not_the_quote():
    b = breakdown(Fill("BTC", Side.BUY, 0.5, 1000.0, 0.00390625, 0, fee_currency="base"), 1000.0)
    assert (b.quote_delta, b.base_delta) == (D(-500), D("0.49609375"))
    assert (b.fee_quote, b.fee_base) == (D(0), D("0.00390625"))


def test_a_sell_fee_charged_in_base_is_debited_from_base_not_vanished():
    # latent defect found 2026-11-24 writing this breakdown: Fill.base_delta ignored a SELL fee
    # in base, so that fee left NEITHER leg (value created). No venue charges it today.
    fill = Fill("T", Side.SELL, 2.0, 100.0, 0.125, 0, fee_currency="base")
    b = breakdown(fill, 100.0)
    assert (b.quote_delta, b.base_delta) == (D(200), D("-2.125"))
    wallet = SimWallet(quote=0.0, positions={"T": 3.0})
    before = wallet.snapshot()
    wallet.apply_fill(fill)
    assert wallet.snapshot() == {"quote": 200.0, "T": 0.875}
    assert check_order(fill, 100.0, before, wallet.snapshot()) == []


# -- per order, against the REAL executor and wallet --------------------------------
@settings(max_examples=150, deadline=None)
@given(side=st.sampled_from([Side.BUY, Side.SELL]), amount=st.floats(0.001, 50.0),
       price=st.floats(0.01, 100_000.0), fee=st.floats(0.0, 0.01), bps=st.floats(0.0, 100.0))
def test_every_simulated_order_adds_up_in_decimal(side, amount, price, fee, bps):
    wallet = SimWallet(quote=10_000_000.0, positions={"T": 100.0})
    before = wallet.snapshot()
    fill = SimExecutor(fee_rate=fee, slippage_bps=bps).execute(
        Intent("T", side, amount), MarketTick("T", price, 0), wallet)
    assert check_order(fill, price, before, wallet.snapshot()) == []


class _FeeTwice(SimExecutor):
    def execute(self, intent, tick, wallet):
        fill = super().execute(intent, tick, wallet)
        wallet.quote -= fill.fee                       # the defect: a second debit of the fee
        return fill


class _FeeBookedInQuoteButDeclaredBase(SimExecutor):
    """The Bitso BUY defect class: fee taken from the quote leg, fill says it was in base."""

    def execute(self, intent, tick, wallet):
        fill = super().execute(intent, tick, wallet)
        return Fill(fill.symbol, fill.side, fill.base_amount, fill.price, fill.fee, fill.ts,
                    fee_currency="base")


class _FavorableSlippage(SimExecutor):
    def execute(self, intent, tick, wallet):
        cheaper = MarketTick(tick.symbol, tick.price * 0.99, tick.ts)
        return super().execute(intent, cheaper, wallet)


def _run(executor, *, seed: int = 3, steps: int = 200):
    return Runner(market=MarketSimulator(seed=seed, volatility=0.02),
                  agent=MeanReversionAgent(window=10, threshold=0.01, trade_base=1.0),
                  policy=PolicyEngine(PolicyConfig(allowed_symbols=frozenset({"TOKEN"}),
                                                   max_notional_per_tx=1_000.0, max_tx_per_window=50,
                                                   window_steps=5, max_drawdown_pct=0.5)),
                  executor=executor, wallet=SimWallet(quote=10_000.0, positions={"TOKEN": 10.0})
                  ).run(steps)


@pytest.mark.parametrize("executor, symptom", [
    (_FeeTwice(), "quote moved"),
    (_FeeBookedInQuoteButDeclaredBase(), "TOKEN moved"),
    (_FavorableSlippage(), "favorable slippage"),
], ids=["fee-twice", "fee-wrong-leg", "favorable-slippage"])
def test_a_defective_executor_is_caught_by_the_runs_own_cuadre(executor, symptom):
    report = _run(executor)
    assert report.fills                                   # it did trade ...
    assert any(symptom in d for d in report.discrepancies)  # ... and the run says it does not add up
    assert "cuadres        : OK" not in report.summary()


def test_an_unknown_fee_currency_or_a_negative_fee_is_reported():
    w = {"quote": 100.0, "T": 1.0}
    odd = Fill("T", Side.SELL, 1.0, 10.0, 0.1, 7, fee_currency="usd")
    assert check_order(odd, 10.0, w, w) == ["SELL 1.0 T @ 10.0 (ts=7): unknown fee currency 'usd'"]
    neg = Fill("T", Side.SELL, 1.0, 10.0, -0.5, 7)
    assert check_order(neg, 10.0, w, {"quote": 110.5, "T": 0.0}) == [
        "SELL 1.0 T @ 10.0 (ts=7): negative fee -0.5"]


def test_slippage_within_the_price_quantum_is_not_called_favorable():
    # executors round prices to 6 decimals: a BUY 1e-6 under the reference is rounding, not a gift
    fill = Fill("T", Side.BUY, 1.0, 99.999999, 0.0, 0)
    before, after = {"quote": 1000.0, "T": 0.0}, {"quote": 1000.0 - 99.999999, "T": 1.0}
    assert check_order(fill, 100.0, before, after) == []
    worse = Fill("T", Side.BUY, 1.0, 99.99999, 0.0, 0)
    after2 = {"quote": 1000.0 - 99.99999, "T": 1.0}
    assert any("favorable slippage" in p for p in check_order(worse, 100.0, before, after2))


# -- per run -------------------------------------------------------------------------
CRASH_HEAVY = [Regime("calm", 0.0, 0.01, 0.85), Regime("storm", 0.0, 0.035, 0.85),
               Regime("crash", -0.008, 0.06, 0.82)]


@pytest.mark.parametrize("seed", range(12))
def test_runs_through_jumps_and_crashes_add_up(seed):
    report = Runner(
        market=SyntheticMarket(symbol="TOKEN", start_price=100.0, seed=seed, jump_prob=0.03,
                               regimes=list(CRASH_HEAVY)),
        agent=MeanReversionAgent(window=20, threshold=0.02, trade_base=2.0),
        policy=PolicyEngine(PolicyConfig(allowed_symbols=frozenset({"TOKEN"}), max_notional_per_tx=500.0,
                                         max_tx_per_window=5, window_steps=10, max_drawdown_pct=0.15,
                                         fee_rate=0.001)),
        executor=SimExecutor(fee_rate=0.001, slippage_bps=5.0),
        wallet=SimWallet(quote=10_000.0)).run(400)
    assert report.discrepancies == []
    assert report.controls == control_totals(zip(report.fills, report.ref_prices))


def test_a_lost_fill_an_unbooked_deposit_and_a_negative_balance_are_reported():
    fills = [Fill("T", Side.BUY, 2.0, 100.25, 0.5, 0), Fill("T", Side.SELL, 1.0, 101.0, 0.25, 1)]
    initial = {"quote": 1000.0, "T": 0.0}
    final = {"quote": 1000.0 - 201.0 + 100.75, "T": 1.0}
    assert reconcile_balances(initial, fills, final) == []
    assert reconcile_balances(initial, fills[:1], final) == [
        "T: balance moved 1.000000000 but the 1 fills add up to 2.000000000",
        "quote: balance moved -100.250000000 but the 1 fills add up to -201.000000000"]
    assert reconcile_balances(initial, fills, {**final, "quote": final["quote"] + 1.0}) == [
        "quote: balance moved -99.250000000 but the 2 fills add up to -100.250000000"]
    assert reconcile_balances({"quote": 0.0}, [], {"quote": -0.5})[-1] == "quote: negative balance -0.5"


def test_the_balance_tolerance_is_the_wallets_own_dust_floor():
    initial = {"quote": 1.0}
    assert reconcile_balances(initial, [], {"quote": 1.0 + float(ABS_TOL) / 2}) == []
    assert reconcile_balances(initial, [], {"quote": 1.0 + float(ABS_TOL) * 4}) != []


# -- control totals ------------------------------------------------------------------
def test_control_totals_of_a_known_book():
    book = [(Fill("T", Side.BUY, 2.0, 100.25, 0.5, 0), 100.0),
            (Fill("T", Side.SELL, 1.0, 99.75, 0.25, 1), 100.0),
            (Fill("T", Side.BUY, 0.5, 1000.0, 0.00390625, 2, fee_currency="base"), 1000.0)]
    t = control_totals(book)
    assert t == ControlTotals(fills=3, buys=2, sells=1, base_bought=D("2.5"), base_sold=D(1),
                              quote_spent=D("700.5"), quote_received=D("99.75"),
                              fees_quote=D("0.75"), fees_base=D("0.00390625"), slippage=D("0.75"))
    assert t.render() == ("3 fills (2 buy / 1 sell) · fees 0.750000 quote + 0.00390625 base · "
                          "slippage 0.750000")


def test_an_empty_run_has_zero_control_totals_and_adds_up():
    report = _run(SimExecutor(), steps=5)                 # still warming up: no trades
    assert report.controls == ControlTotals() and report.discrepancies == []
