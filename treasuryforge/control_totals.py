"""Control totals (cifras de control) and internal reconciliations (cuadres).

Checked on every run (Runner.run), not only in the tests:
  * per order: what the wallet actually moved == the order's breakdown — notional at the
    reference price, plus adverse slippage, plus the fee in the currency it was charged in —
    and slippage is never favorable (SimExecutor's contract: always adverse);
  * per run: for every asset, the sum of what the fills moved == final - initial balance,
    and no balance is negative.

The breakdown is computed in Decimal from the fill's own fields: Decimal(float) is exact, so
the parts carry no rounding of their own. The only tolerance is against the float balances
the wallet keeps: an absolute floor (the wallet's own 1e-9 clamp) or a relative bound far
below any economic error (1e-12 of the balance). A fee charged twice, a fee debited from the
wrong leg, a lost fill or a deposit nobody booked all exceed it by orders of magnitude.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from .types import Fill, Side

ABS_TOL = Decimal("1e-9")          # the wallet clamps float dust below this to 0
REL_TOL = Decimal("1e-12")
PRICE_QUANTUM = Decimal("0.000001")  # executors report prices rounded to 6 decimals
_ZERO = Decimal(0)
_FEE_CURRENCIES = ("quote", "base")


def _tol(*balances: Decimal) -> Decimal:
    return max(ABS_TOL, REL_TOL * max(abs(b) for b in balances))


@dataclass(frozen=True)
class OrderBreakdown:
    ref_notional: Decimal      # base x reference price
    slippage: Decimal          # cost of the fill price vs the reference (> 0 = adverse)
    fee_quote: Decimal
    fee_base: Decimal
    quote_delta: Decimal       # what the order must move in quote (signed)
    base_delta: Decimal        # what the order must move in base (signed)


def breakdown(fill: Fill, ref_price: float) -> OrderBreakdown:
    base, price, ref = Decimal(fill.base_amount), Decimal(fill.price), Decimal(ref_price)
    fee = Decimal(fill.fee)
    fee_quote = fee if fill.fee_currency == "quote" else _ZERO
    fee_base = fee if fill.fee_currency == "base" else _ZERO
    ref_notional = base * ref
    if fill.side is Side.BUY:
        slippage = base * (price - ref)
        return OrderBreakdown(ref_notional, slippage, fee_quote, fee_base,
                              -(ref_notional + slippage + fee_quote), base - fee_base)
    slippage = base * (ref - price)
    return OrderBreakdown(ref_notional, slippage, fee_quote, fee_base,
                          ref_notional - slippage - fee_quote, -(base + fee_base))


def _moved(before: dict[str, float], after: dict[str, float], key: str) -> tuple[Decimal, Decimal, Decimal]:
    b, a = Decimal(before.get(key, 0.0)), Decimal(after.get(key, 0.0))
    return a - b, b, a


def check_order(fill: Fill, ref_price: float, before: dict[str, float],
                after: dict[str, float]) -> list[str]:
    """Cuadre of ONE order: the wallet movement (snapshots taken around the execution)
    against the order's Decimal breakdown. Empty list = it adds up."""
    tag = f"{fill.side.value} {fill.base_amount} {fill.symbol} @ {fill.price} (ts={fill.ts})"
    if fill.fee_currency not in _FEE_CURRENCIES:
        return [f"{tag}: unknown fee currency {fill.fee_currency!r}"]
    out = []
    if fill.fee < 0:
        out.append(f"{tag}: negative fee {fill.fee}")
    parts = breakdown(fill, ref_price)
    if parts.slippage < -Decimal(fill.base_amount) * PRICE_QUANTUM:
        out.append(f"{tag}: favorable slippage {parts.slippage:.9f} vs reference {ref_price}")
    for key, expected in (("quote", parts.quote_delta), (fill.symbol, parts.base_delta)):
        moved, b, a = _moved(before, after, key)
        if abs(moved - expected) > _tol(b, a):
            out.append(f"{tag}: {key} moved {moved:.9f} but the order breaks down to {expected:.9f}")
    return out


def reconcile_balances(initial: dict[str, float], fills: Iterable[Fill],
                       final: dict[str, float]) -> list[str]:
    """Cuadre of a run: per asset, sum of the fills == final - initial; nothing negative."""
    expected: dict[str, Decimal] = {"quote": _ZERO}
    count = 0
    for fill in fills:
        count += 1
        parts = breakdown(fill, fill.price)            # no slippage term: the fill price IS the cost
        expected["quote"] += parts.quote_delta
        expected[fill.symbol] = expected.get(fill.symbol, _ZERO) + parts.base_delta
    out = []
    for key in sorted(set(expected) | set(initial) | set(final)):
        moved, b, a = _moved(initial, final, key)
        want = expected.get(key, _ZERO)
        if abs(moved - want) > _tol(b, a) * max(1, count):
            out.append(f"{key}: balance moved {moved:.9f} but the {count} fills add up to {want:.9f}")
    out += [f"{key}: negative balance {v}" for key, v in sorted(final.items()) if v < 0]
    return out


@dataclass(frozen=True)
class ControlTotals:
    """Cifras de control of a run, in Decimal (exact sums of the fills' own values)."""
    fills: int = 0
    buys: int = 0
    sells: int = 0
    base_bought: Decimal = _ZERO
    base_sold: Decimal = _ZERO
    quote_spent: Decimal = _ZERO       # sum of base x price on BUYs (before fees)
    quote_received: Decimal = _ZERO    # sum of base x price on SELLs (before fees)
    fees_quote: Decimal = _ZERO
    fees_base: Decimal = _ZERO
    slippage: Decimal = _ZERO          # adverse slippage cost vs the reference prices

    def render(self) -> str:
        return (f"{self.fills} fills ({self.buys} buy / {self.sells} sell) · fees {self.fees_quote:.6f} "
                f"quote + {self.fees_base:.8f} base · slippage {self.slippage:.6f}")


def control_totals(fills_with_refs: Iterable[tuple[Fill, float]]) -> ControlTotals:
    n = buys = 0
    bought = sold = spent = received = fees_q = fees_b = slip = _ZERO
    for fill, ref in fills_with_refs:
        parts = breakdown(fill, ref)
        base = Decimal(fill.base_amount)
        n += 1
        if fill.side is Side.BUY:
            buys += 1
            bought += base
            spent += base * Decimal(fill.price)
        else:
            sold += base
            received += base * Decimal(fill.price)
        fees_q += parts.fee_quote
        fees_b += parts.fee_base
        slip += parts.slippage
    return ControlTotals(n, buys, n - buys, bought, sold, spent, received, fees_q, fees_b, slip)
