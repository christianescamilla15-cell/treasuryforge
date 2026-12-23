"""A number that can't be an amount, a price or a limit never opens a rule (docs/adr/0005).

The agent writes the amount, a feed writes the price and a person writes the limits. Every test
here is a way in that 0.1.0 left open, because each rule asked `if x > limit: deny` and NaN is
never greater than anything, while a negative amount fits under any limit.
"""

from __future__ import annotations

import json
import math
import re
from decimal import Decimal

import pytest

from treasuryforge import (
    Intent,
    MarketTick,
    OrderType,
    PolicyConfig,
    PolicyEngine,
    Side,
    SimExecutor,
    SimWallet,
)
from treasuryforge.types import Size, as_amount, shown, unmeasured

NAN, INF = math.nan, math.inf


class _Unprintable:
    def __repr__(self) -> str:
        raise RuntimeError("no")


# what an agent can write where an amount goes, and how the ledger shows it
NOT_AMOUNTS = [(NAN, "nan"), (INF, "inf"), (-INF, "-inf"), (-5.0, "-5.0"), (0.0, "0.0"), (-1e-300, "-1e-300"),
               ("5", "'5'"), ([5], "[5]"), (Decimal(5), "Decimal('5')"), (_Unprintable(), "_Unprintable")]
NOT_PRICES = [(NAN, "nan"), (INF, "inf"), (0.0, "0.0"), (-10.0, "-10.0"), (None, "None")]


def engine(**over) -> PolicyEngine:
    limits = dict(allowed_symbols=frozenset({"TOKEN", "BTC"}), max_notional_per_tx=100.0, max_tx_per_window=3,
                  window_steps=10, max_drawdown_pct=0.25)
    return PolicyEngine(PolicyConfig(**{**limits, **over}))


def wallet(quote=1000.0, held=10.0) -> SimWallet:
    return SimWallet(quote=quote, positions={"TOKEN": held})


def tick(price=10.0, ts=1, symbol="TOKEN") -> MarketTick:
    return MarketTick(symbol, price, ts)


BUY_ONE = Intent("TOKEN", Side.BUY, 1.0)


# -- the amount ----------------------------------------------------------------------------------


@pytest.mark.parametrize("side", list(Side))
@pytest.mark.parametrize(("written", "text"), NOT_AMOUNTS)
def test_what_cannot_be_an_amount_is_denied_and_counts_for_nothing(written, text, side):
    eng = engine()
    in_units = eng.evaluate(Intent("TOKEN", side, written), tick(), wallet())
    assert (in_units.allowed, in_units.reason) == (False, f"DENY:invalid_amount base={text} quote=None")
    in_money = eng.evaluate(Intent("TOKEN", side, 0.0, quote_amount=written), tick(), wallet())
    assert (in_money.allowed, in_money.reason) == (False, f"DENY:invalid_amount base=0.0 quote={text}")
    assert eng.snapshot() == {"starting_equity": 1100.0, "tripped": False, "recent_ts": [], "spend": []}


def test_two_amounts_at_once_are_denied_because_the_policy_could_judge_one_and_the_venue_trade_the_other():
    verdict = engine().evaluate(Intent("TOKEN", Side.BUY, 95.0, quote_amount=1.0), tick(), wallet())
    assert (verdict.allowed, verdict.reason) == (False, "DENY:invalid_amount base=95.0 quote=1.0")


@pytest.mark.parametrize("first", [Intent("TOKEN", Side.SELL, -5.0), Intent("TOKEN", Side.BUY, -5.0),
                                   Intent("TOKEN", Side.BUY, NAN), Intent("TOKEN", Side.SELL, NAN)])
def test_no_first_order_makes_room_for_more_than_the_window_allows(first):
    """0.1.0: a sale of -5 ran as a purchase and gave $50 of budget back; NaN switched the budget off for good."""
    eng, w, ex = engine(max_tx_per_window=1000, max_notional_per_window=300.0), wallet(), SimExecutor(0.0, 0.0)
    spent = 0.0
    for ts, intent in enumerate([first] + [Intent("TOKEN", Side.BUY, 9.0)] * 40):
        now = tick(ts=ts // 10)                       # 41 attempts inside one 10-step window
        if eng.evaluate(intent, now, w).allowed:
            fill = ex.execute(intent, now, w)
            eng.register_fill(now.ts, fill.base_amount * fill.price)
            spent += fill.base_amount * fill.price
    assert spent == 270.0                             # three of $90; a fourth would pass $300


@pytest.mark.parametrize("side", list(Side))
def test_an_order_in_money_trades_exactly_what_was_approved(side):
    w = wallet()
    intent = Intent("TOKEN", side, 0.0, quote_amount=50.0)
    assert engine().evaluate(intent, tick(), w).reason == "ALLOW"
    fill = SimExecutor(0.0, 0.0).execute(intent, tick(), w)
    assert (fill.base_amount, fill.price) == (5.0, 10.0)
    assert (w.quote, w.positions["TOKEN"]) == ((950.0, 15.0) if side is Side.BUY else (1050.0, 5.0))


def test_a_sale_in_money_needs_the_units_too():
    eng, sale = engine(), Intent("TOKEN", Side.SELL, 0.0, quote_amount=50.0)
    assert eng.evaluate(sale, tick(), wallet(held=5.0)).reason == "ALLOW"
    assert eng.evaluate(sale, tick(), wallet(held=4.0)).reason == \
        "DENY:insufficient_base need=5.000000 have=4.000000"


def test_amounts_are_read_as_numbers_and_nothing_else():
    assert [as_amount(v) for v in (2, 2.5, 5e-324, 1e308)] == [2.0, 2.5, 5e-324, 1e308]
    assert [as_amount(v) for v, _ in NOT_AMOUNTS] == [None] * len(NOT_AMOUNTS)
    assert as_amount(10**400) is None                 # an integer that doesn't fit in a float


def test_unmeasured_names_what_no_guard_can_compare():
    assert unmeasured(zero=0.0, loss=-1.5, count=3, blind=NAN, best=INF, worst=-INF) == ["blind", "best", "worst"]
    assert unmeasured() == []


def test_size_is_none_unless_amount_and_price_make_a_trade():
    assert Intent("TOKEN", Side.BUY, 4.0).size(2.5) == Size(base=4.0, quote=10.0)
    assert Intent("TOKEN", Side.BUY, 0.0, quote_amount=10.0).size(2.5) == Size(base=4.0, quote=10.0)
    assert Intent("TOKEN", Side.BUY, 1e308).size(1e10) is None                         # worth more than a float holds
    assert Intent("TOKEN", Side.BUY, 0.0, quote_amount=1e308).size(1e-10) is None      # and the same in units
    assert Intent("TOKEN", Side.BUY, 1e-300).size(1e-300) is None                      # worth nothing
    for price, _ in NOT_PRICES:
        assert BUY_ONE.size(price) is None
        assert math.isnan(BUY_ONE.notional(price))
    assert BUY_ONE.notional(2.5) == 2.5


# -- the price -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("price", "text"), NOT_PRICES)
def test_a_price_that_cannot_be_one_is_denied_without_touching_the_breaker(price, text):
    eng, w = engine(), wallet()
    verdict = eng.evaluate(BUY_ONE, tick(price), w)
    assert (verdict.allowed, verdict.reason) == (False, f"DENY:invalid_price {text} is not a number above zero")
    assert eng.snapshot()["starting_equity"] is None  # 0.1.0 anchored the floor to NaN, and it never tripped again
    assert eng.evaluate(BUY_ONE, tick(10.0), w).allowed
    assert eng.snapshot()["starting_equity"] == 1100.0
    assert eng.evaluate(BUY_ONE, tick(price), w).reason.startswith("DENY:invalid_price")
    assert not eng.tripped                            # one bad tick is not a loss
    crash = eng.evaluate(BUY_ONE, tick(10.0), SimWallet(quote=824.0))
    assert crash.reason == "DENY:circuit_breaker equity=824.00 < floor=825.00"


def test_the_kill_switch_and_a_tripped_breaker_answer_before_a_bad_price():
    assert engine(kill_switch=True).evaluate(BUY_ONE, tick(NAN), wallet()).reason == "DENY:kill_switch active"
    eng = engine()
    eng.restore({"starting_equity": 1100.0, "tripped": True})
    assert eng.evaluate(BUY_ONE, tick(NAN), wallet()).reason == "DENY:circuit_breaker equity=nan < floor=825.00"
    eng.restore({"tripped": True})                    # tripped, and nobody knows from where
    assert eng.evaluate(BUY_ONE, tick(NAN), wallet()).reason == "DENY:circuit_breaker equity=nan < floor=nan"


@pytest.mark.parametrize("accounts", [SimWallet(quote=NAN), SimWallet(1000.0, {"TOKEN": NAN})])
def test_accounts_that_are_not_a_number_trip_the_breaker_for_good(accounts):
    eng = engine()
    assert eng.evaluate(BUY_ONE, tick(), wallet()).allowed
    assert eng.evaluate(BUY_ONE, tick(), accounts).reason == "DENY:circuit_breaker equity=nan < floor=825.00"
    assert eng.tripped
    assert eng.evaluate(BUY_ONE, tick(), wallet()).reason.startswith("DENY:circuit_breaker")


def test_an_anchor_that_an_older_version_left_broken_comes_back_closed():
    eng = engine()
    eng.restore(json.loads('{"starting_equity": NaN, "tripped": false, "recent_ts": [], "spend": []}'))
    assert eng.evaluate(BUY_ONE, tick(), wallet()).reason == "DENY:circuit_breaker equity=1100.00 < floor=nan"


def test_one_asset_is_never_valued_at_the_price_of_another():
    """0.1.0 let a whole BTC through a $100 cap, because the price at hand was the one of a $10 token."""
    whole_btc = Intent("BTC", Side.BUY, 1.0)
    verdict = engine().evaluate(whole_btc, tick(10.0, symbol="TOKEN"), wallet())
    assert (verdict.allowed, verdict.reason) == (False, "DENY:no_price for 'BTC', the tick is 'TOKEN'")
    assert engine().evaluate(whole_btc, tick(60_000.0, symbol="BTC"), wallet()).reason == \
        "DENY:notional 60000.00 > cap 100.00"


def test_an_age_that_is_not_a_number_is_stale():
    verdict = engine(max_staleness_ns=1000).evaluate(BUY_ONE, tick(), wallet(), data_age_ns=NAN)
    assert (verdict.allowed, verdict.reason) == (False, "DENY:stale_data age=nanns > 1000ns")


# -- what was already spent ----------------------------------------------------------------------


@pytest.mark.parametrize("unknown", [NAN, INF, -90.0, None])
def test_a_trade_nobody_can_value_takes_the_whole_window(unknown):
    eng = engine(max_notional_per_window=300.0)
    eng.register_fill(1, unknown)                     # it already happened: raising would lose count of it
    assert eng.snapshot()["spend"] == [[1, INF]]
    assert eng.evaluate(BUY_ONE, tick(ts=10), wallet()).reason == "DENY:spend_budget inf > 300.00/10 steps"
    assert eng.evaluate(BUY_ONE, tick(ts=11), wallet()).allowed          # and the window does pass


def test_a_known_trade_counts_for_what_it_was():
    eng = engine()
    eng.register_fill(1, 90.0)
    eng.register_fill(2, 0.0)
    eng.register_fill(3)
    assert eng.snapshot()["spend"] == [[1, 90.0], [2, 0.0], [3, 0.0]]


def test_a_saved_state_with_impossible_amounts_comes_back_closed():
    eng = engine(max_notional_per_window=300.0)
    eng.restore(json.loads('{"starting_equity": 1100.0, "tripped": false, "recent_ts": [1, 2], '
                           '"spend": [[1, 90.0], [2, -500.0]]}'))
    assert eng.snapshot()["spend"] == [[1, 90.0], [2, INF]]
    assert not eng.evaluate(BUY_ONE, tick(ts=3), wallet()).allowed


# -- the limits ----------------------------------------------------------------------------------

AT_LEAST_ZERO = ("max_notional_per_tx", "max_tx_per_window", "fee_rate", "min_notional_per_tx",
                 "max_notional_per_window", "max_staleness_ns")


@pytest.mark.parametrize("name", AT_LEAST_ZERO)
def test_a_limit_below_zero_or_that_is_not_a_number_is_refused(name):
    for bad in (NAN, -0.01):
        with pytest.raises(ValueError, match=rf"^{name} must be a number >= 0, got {bad!r}$"):
            engine(**{name: bad})
    assert getattr(engine(**{name: 0}).config, name) == 0
    assert getattr(engine(**{name: INF}).config, name) == INF            # "no limit", said on purpose


@pytest.mark.parametrize("name", ["window_steps", "spend_window_steps"])
def test_a_window_of_no_length_is_refused(name):
    for bad in (0, -1, NAN):
        with pytest.raises(ValueError, match=rf"^{name} must be a number > 0, got {bad!r}$"):
            engine(**{name: bad})
    assert getattr(engine(**{name: 1}).config, name) == 1


def test_a_drawdown_written_as_a_percentage_is_refused():
    for bad in (15, 1.01, -0.01, NAN):                # 15 meant 15 %, and the floor came out negative: never tripped
        with pytest.raises(ValueError, match=re.escape(f"max_drawdown_pct is a fraction between 0 and 1, got {bad!r}")
                           + "$"):
            engine(max_drawdown_pct=bad)
    assert [engine(max_drawdown_pct=ok).config.max_drawdown_pct for ok in (0, 1)] == [0, 1]


def test_the_symbol_list_is_a_list_and_nobody_edits_it_afterwards():
    with pytest.raises(TypeError, match=r"^allowed_symbols must be a collection of names, not a string$"):
        engine(allowed_symbols="ETH-USDT")            # "ETH" is in it, letter by letter
    names = {"TOKEN"}
    eng = engine(allowed_symbols=names)
    names.add("SCAM")
    assert eng.config.allowed_symbols == frozenset({"TOKEN"})


# -- the rest of the proposal --------------------------------------------------------------------


def test_a_side_written_as_text_is_that_side_and_an_unknown_one_is_no_intent():
    """0.1.0 compared `side is Side.BUY`, so "BUY" as plain text went out as a sale."""
    intent = Intent("TOKEN", "BUY", 1.0, order_type="LIMIT", limit_price=10.0)
    assert intent.side is Side.BUY and intent.order_type is OrderType.LIMIT
    with pytest.raises(ValueError, match="HOLD"):
        Intent("TOKEN", "HOLD", 1.0)


@pytest.mark.parametrize(("symbol", "text"), [("SCAM", "'SCAM'"), ("X\nALLOW", r"'X\nALLOW'"), (["TOKEN"], "['TOKEN']"),
                                              ("x" * 80, "'" + "x" * 56 + "..."), (None, "None")])
def test_a_name_that_is_not_on_the_list_is_denied_on_one_short_line(symbol, text):
    verdict = engine().evaluate(Intent(symbol, Side.BUY, 1.0), tick(), wallet())
    assert (verdict.allowed, verdict.reason) == (False, f"DENY:symbol {text} not in allowlist")


def test_shown_keeps_up_to_60_characters():
    assert shown("x" * 58) == "'" + "x" * 58 + "'"    # 60 with its quotes
    assert shown("x" * 59) == "'" + "x" * 56 + "..."
    assert shown(_Unprintable()) == "_Unprintable"
