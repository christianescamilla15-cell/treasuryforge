"""Wallet + executor: value is never created out of thin air."""

from __future__ import annotations

import pytest

from treasuryforge import Fill, Intent, MarketTick, Side, SimExecutor, SimWallet
from treasuryforge.wallet import ImpossibleFill, InsufficientFunds


def test_buy_moves_quote_to_base():
    w = SimWallet(quote=10_000.0)
    ex = SimExecutor(fee_rate=0.001, slippage_bps=0.0)
    fill = ex.execute(Intent("TOKEN", Side.BUY, 2.0), MarketTick("TOKEN", 100.0, 0), w)
    # spent 2*100 + 0.001*200 = 200.2
    assert w.quote == pytest.approx(10_000.0 - 200.2)
    assert w.base_balance("TOKEN") == pytest.approx(2.0)
    assert fill.fee == pytest.approx(0.2)


def test_slippage_is_adverse():
    ex = SimExecutor(fee_rate=0.0, slippage_bps=10.0)  # 0.10%
    buy = ex.execute(Intent("TOKEN", Side.BUY, 1.0), MarketTick("TOKEN", 100.0, 0),
                     SimWallet(10_000))
    sell = ex.execute(Intent("TOKEN", Side.SELL, 1.0), MarketTick("TOKEN", 100.0, 0),
                      SimWallet(0, {"TOKEN": 1.0}))
    assert buy.price > 100.0      # buy fills higher
    assert sell.price < 100.0     # sell fills lower


def test_round_trip_only_loses_fees_and_slippage():
    """Buy then sell at the same mid price: you can only end with LESS quote."""
    w = SimWallet(quote=10_000.0)
    ex = SimExecutor(fee_rate=0.001, slippage_bps=5.0)
    px = MarketTick("TOKEN", 100.0, 0)
    ex.execute(Intent("TOKEN", Side.BUY, 1.0), px, w)
    ex.execute(Intent("TOKEN", Side.SELL, 1.0), px, w)
    assert w.base_balance("TOKEN") == pytest.approx(0.0)
    assert w.quote < 10_000.0                      # never more than we started
    assert w.quote > 9_900.0                       # but only frictional loss


def test_wallet_refuses_to_go_negative():
    w = SimWallet(quote=50.0)
    ex = SimExecutor(fee_rate=0.0, slippage_bps=0.0)
    with pytest.raises(InsufficientFunds):
        ex.execute(Intent("TOKEN", Side.BUY, 10.0), MarketTick("TOKEN", 100.0, 0), w)


def test_equity_is_quote_plus_marked_positions():
    w = SimWallet(quote=1_000.0, positions={"TOKEN": 3.0})
    assert w.equity({"TOKEN": 50.0}) == pytest.approx(1_150.0)


def test_a_position_nobody_priced_is_worth_nothing():
    assert SimWallet(quote=100.0, positions={"A": 2.0, "B": 9.0}).equity({"A": 10.0}) == 120.0


def test_a_wallet_can_spend_its_last_cent_but_not_one_more():
    w = SimWallet(quote=10.0)
    w.apply_fill(Fill("TOKEN", Side.BUY, 1.0, 9.0, 1.0, 0))
    assert w.snapshot() == {"quote": 0.0, "TOKEN": 1.0}
    with pytest.raises(InsufficientFunds, match=r"^quote would go negative: -0\.500000 \(have 0\.000000\)$"):
        w.apply_fill(Fill("TOKEN", Side.BUY, 0.05, 9.0, 0.05, 0))
    w.apply_fill(Fill("TOKEN", Side.SELL, 1.0, 9.0, 0.0, 0))
    assert w.snapshot() == {"quote": 9.0, "TOKEN": 0.0}
    with pytest.raises(InsufficientFunds, match=r"^TOKEN would go negative: -0\.500000$"):
        w.apply_fill(Fill("TOKEN", Side.SELL, 0.5, 9.0, 0.0, 0))
    assert w.snapshot() == {"quote": 9.0, "TOKEN": 0.0}


def test_a_billionth_is_float_noise_and_two_are_not():
    w = SimWallet(quote=0.0)
    w.apply_fill(Fill("TOKEN", Side.BUY, 5e-10, 1.0, 5e-10, 0))       # short by exactly 1e-9
    w.apply_fill(Fill("OTHER", Side.SELL, 1e-9, 1.0, 0.0, 0))
    assert w.base_balance("OTHER") == 0.0 and w.quote == 1e-9
    for overdraft in (Fill("TOKEN", Side.BUY, 3e-9, 1.0, 0.0, 0), Fill("OTHER", Side.SELL, 2e-9, 1.0, 0.0, 0)):
        with pytest.raises(InsufficientFunds):
            w.apply_fill(overdraft)


def test_the_wallet_says_what_it_refused():
    with pytest.raises(ImpossibleFill, match=r"^base=1\.0 price=nan fee=0\.0$"):
        SimWallet(quote=10.0).apply_fill(Fill("TOKEN", Side.BUY, 1.0, float("nan"), 0.0, 0))


def test_the_simulator_charges_ten_and_five_basis_points_unless_told_otherwise():
    buy = SimExecutor().execute(Intent("TOKEN", Side.BUY, 2.0), MarketTick("TOKEN", 100.0, 7), SimWallet(1_000))
    assert buy == Fill("TOKEN", Side.BUY, 2.0, 100.05, 0.2001, 7)
    sell = SimExecutor().execute(Intent("TOKEN", Side.SELL, 2.0), MarketTick("TOKEN", 100.0, 7),
                                 SimWallet(0, {"TOKEN": 2.0}))
    assert sell == Fill("TOKEN", Side.SELL, 2.0, 99.95, 0.1999, 7)


def test_prices_and_fees_are_rounded_to_six_decimals():
    fill = SimExecutor(fee_rate=0.001, slippage_bps=0.0).execute(
        Intent("TOKEN", Side.BUY, 1.0), MarketTick("TOKEN", 1.23456789, 0), SimWallet(10))
    assert (fill.price, fill.fee) == (1.234568, 0.001235)
