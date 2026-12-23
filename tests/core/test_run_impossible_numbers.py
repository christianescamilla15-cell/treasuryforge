"""A whole run with a feed that has holes and an agent that writes nonsense (docs/adr/0005).

The policy says no; these tests are about everything around it: nothing is filled at a price that
isn't one, the accounts still add up, the WAL still rebuilds the state and the audit log can be
read by any JSON parser.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal

import pytest

from treasuryforge import (
    AuditLog,
    Fill,
    Intent,
    Journal,
    MarketSimulator,
    MarketTick,
    PolicyConfig,
    PolicyEngine,
    Runner,
    Side,
    SimExecutor,
    SimWallet,
    verify_chain,
)
from treasuryforge.wallet import ImpossibleFill, InsufficientFunds

NAN, INF = math.nan, math.inf


class Script:
    """Proposes a fixed list of intents, one per tick."""

    def __init__(self, *intents: Intent) -> None:
        self._left = iter(intents)

    def decide(self, tick: MarketTick, wallet: SimWallet) -> Intent | None:
        return next(self._left, None)


def run(prices, *intents, audit=None, journal=None):
    runner = Runner(
        market=MarketSimulator(symbol="TOKEN", prices=prices), agent=Script(*intents),
        policy=PolicyEngine(PolicyConfig(allowed_symbols=frozenset({"TOKEN"}), max_notional_per_tx=100.0,
                                         max_tx_per_window=9, window_steps=9, max_drawdown_pct=0.25)),
        executor=SimExecutor(fee_rate=0.0, slippage_bps=0.0), wallet=SimWallet(quote=1000.0),
        audit=audit, journal=journal)
    return runner.run(len(prices)), runner


BUY_ONE = Intent("TOKEN", Side.BUY, 1.0)


def test_a_feed_with_holes_fills_nothing_in_them_and_the_accounts_still_add_up(tmp_path):
    prices = [NAN, 10.0, 12.0, NAN, 12.0, 12.0]
    report, runner = run(prices, *[BUY_ONE] * 6, journal=Journal(str(tmp_path)))
    # approved at ts 1, 2, 4 and 5. The one from ts 2 would fill at ts 3, where there is no price
    assert [(f.ts, f.price) for f in report.fills] == [(2, 12.0), (5, 12.0)]
    assert report.denials == {"DENY:invalid_price": 2, "DENY:fill_aborted": 1}
    refused = "BUY 1.0 :: DENY:invalid_price nan is not a number above zero"
    assert [(e.ts, e.detail) for e in report.ledger if e.kind == "DENIED"] == [
        (0, refused), (3, "BUY 1.0 :: fill_aborted (impossible fill)"), (3, refused)]
    assert (report.initial_equity, report.final_equity, report.pnl) == (1000.0, 1000.0, 0.0)
    assert {e.equity for e in report.ledger} == {1000.0}      # marked at the last price there was, never at NaN
    assert not report.breaker_tripped
    assert report.discrepancies == []                 # balances, and the WAL replayed from scratch
    anchors = [e for e in runner.journal.read_ledger() if e["kind"] == "anchor"]
    assert [(e["ts"], e["starting_equity"]) for e in anchors] == [(1, 1000.0)]     # not at ts 0: nothing to anchor to


def test_a_price_move_and_an_impossible_fill_are_told_apart():
    report, _ = run([10.0, 200.0], Intent("TOKEN", Side.BUY, 9.0))     # $90 when approved, $1,800 a tick later
    assert report.ledger[0].detail == "BUY 9.0 :: fill_aborted (price moved)"
    assert report.denials == {"DENY:fill_aborted": 1}


def test_the_audit_log_is_plain_json_whatever_the_agent_wrote(tmp_path):
    path = str(tmp_path / "audit.jsonl")
    loop: list = []
    loop.append(loop)
    run([10.0, 10.0, 10.0, 10.0, 10.0, NAN],
        Intent("TOKEN", Side.BUY, NAN), Intent("TOKEN", Side.SELL, Decimal(1)), Intent(["TOKEN"], Side.BUY, loop),
        Intent("TOKEN", Side.BUY, 0.0, quote_amount=-INF), Intent("TOKEN", Side.BUY, 0.0, quote_amount=50.0), BUY_ONE,
        audit=AuditLog(path, key=b"k"))

    def not_json(name: str):
        raise AssertionError(f"{name} is not JSON")

    with open(path, encoding="utf-8") as f:
        entries = [json.loads(line, parse_constant=not_json)["entry"] for line in f]
    assert [e["intent"] for e in entries] == [
        {"symbol": "TOKEN", "side": "BUY", "base_amount": "nan"},
        {"symbol": "TOKEN", "side": "SELL", "base_amount": "Decimal('1')"},
        {"symbol": ["TOKEN"], "side": "BUY", "base_amount": "[[...]]"},
        {"symbol": "TOKEN", "side": "BUY", "base_amount": 0.0, "quote_amount": "-inf"},
        {"symbol": "TOKEN", "side": "BUY", "base_amount": 0.0, "quote_amount": 50.0},
        {"symbol": "TOKEN", "side": "BUY", "base_amount": 1.0},
    ]
    assert [e["allowed"] for e in entries] == [False, False, False, False, True, False]
    assert (entries[0]["price"], entries[5]["price"]) == (10.0, "nan")
    assert verify_chain(path, b"k")


def test_the_ledger_says_money_when_the_order_was_in_money():
    report, _ = run([10.0, 10.0], Intent("TOKEN", Side.BUY, 0.0, quote_amount=500.0),
                    Intent("TOKEN", Side.BUY, 0.0, quote_amount=NAN))
    assert [e.detail for e in report.ledger] == [
        "BUY $500.0 :: DENY:notional 500.00 > cap 100.00",
        "BUY $nan :: DENY:invalid_amount base=0.0 quote=nan",
    ]


# -- the last line of defence, on its own ---------------------------------------------------------


@pytest.mark.parametrize(("intent", "tick"), [
    *[(BUY_ONE, MarketTick("TOKEN", price, 0)) for price in (NAN, INF, 0.0, -10.0)],
    *[(Intent("TOKEN", Side.SELL, amount), MarketTick("TOKEN", 10.0, 0)) for amount in (NAN, INF, 0.0, -1.0)],
    (Intent("TOKEN", Side.BUY, 95.0, quote_amount=1.0), MarketTick("TOKEN", 10.0, 0)),
    (BUY_ONE, MarketTick("DOGE", 0.1, 0)),
])
def test_the_simulator_refuses_what_is_not_a_trade_even_if_nobody_asked_the_policy(intent, tick):
    w = SimWallet(quote=1000.0, positions={"TOKEN": 5.0})
    with pytest.raises(ImpossibleFill):
        SimExecutor().execute(intent, tick, w)
    assert w.snapshot() == {"quote": 1000.0, "TOKEN": 5.0}


def test_a_refused_fill_says_what_it_was():
    with pytest.raises(ImpossibleFill, match=r"^BUY base=1\.0 quote=None 'TOKEN' on a 'DOGE' tick at 0\.1$"):
        SimExecutor().execute(BUY_ONE, MarketTick("DOGE", 0.1, 0), SimWallet(quote=1000.0))
    with pytest.raises(ImpossibleFill, match=r"^SELL base=9\.0 quote=1\.0 'TOKEN' on a 'TOKEN' tick at 10\.0$"):
        SimExecutor().execute(Intent("TOKEN", Side.SELL, 9.0, quote_amount=1.0), MarketTick("TOKEN", 10.0, 0),
                              SimWallet(quote=1000.0))


def test_a_purchase_in_money_spends_that_money_plus_the_fee():
    w = SimWallet(quote=1000.0)
    fill = SimExecutor(fee_rate=0.001, slippage_bps=5.0).execute(
        Intent("TOKEN", Side.BUY, 0.0, quote_amount=50.0), MarketTick("TOKEN", 10.0, 0), w)
    assert (fill.price, fill.fee) == (10.005, 0.05)
    assert fill.base_amount == pytest.approx(50.0 / 10.005)
    assert w.quote == pytest.approx(1000.0 - 50.0 - 0.05)


@pytest.mark.parametrize("wrong", [{"base_amount": bad} for bad in (NAN, INF, 0.0, -1.0)]
                         + [{"price": bad} for bad in (NAN, INF, 0.0, -1.0)]
                         + [{"fee": bad} for bad in (NAN, INF, -0.01)])
@pytest.mark.parametrize("side", list(Side))
def test_the_wallet_books_nothing_that_cannot_be_a_fill(side, wrong):
    w = SimWallet(quote=1000.0, positions={"TOKEN": 5.0})
    fill = {"symbol": "TOKEN", "side": side, "base_amount": 1.0, "price": 10.0, "fee": 0.0, "ts": 0, **wrong}
    with pytest.raises(ImpossibleFill):
        w.apply_fill(Fill(**fill))
    assert w.snapshot() == {"quote": 1000.0, "TOKEN": 5.0}


@pytest.mark.parametrize("accounts", [SimWallet(quote=NAN), SimWallet(1000.0, {"TOKEN": NAN})])
def test_a_wallet_that_does_not_know_its_balance_spends_nothing(accounts):
    with pytest.raises(InsufficientFunds):
        accounts.apply_fill(Fill("TOKEN", Side.BUY, 1.0, 10.0, 0.0, 0))
