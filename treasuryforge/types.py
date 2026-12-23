"""Core value objects shared across the system.

Everything is a frozen dataclass: intents and fills are immutable records, which
makes the ledger auditable and the whole run reproducible.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from numbers import Real
from typing import NamedTuple


def as_amount(value: object) -> float | None:
    """`value` as an amount or a price: a finite number above zero, or None if it can't be one.

    The agent writes the amount and a feed writes the price, so anything can arrive. A negative amount trades
    backwards, and NaN is never greater than a limit: left alone, both walk past every check.
    """
    if not isinstance(value, Real):
        return None
    try:
        number = float(value)
    except OverflowError:          # an integer too large for a float
        return None
    return number if 0.0 < number < math.inf else None


def unmeasured(**figures: float) -> list[str]:
    """Names of the figures that are NaN or infinite. NaN compares false with everything and infinity
    beats any threshold, so a guard asks this before it says yes."""
    return [name for name, value in figures.items() if not math.isfinite(value)]


def shown(value: object) -> str:
    """What somebody else wrote, on one short line: it ends up in the ledger and in the audit log."""
    try:
        text = repr(value)         # escapes line breaks, so a name can't forge another entry
    except Exception:              # an integer with more digits than Python agrees to print
        text = type(value).__name__
    return text if len(text) <= 60 else f"{text[:57]}..."


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


@dataclass(frozen=True)
class MarketTick:
    """A single observation of the market at a discrete time step."""

    symbol: str
    price: float          # quote per 1 unit of base (e.g. USDC per TOKEN)
    ts: int               # integer time step (deterministic, no wall-clock)


class Size(NamedTuple):
    """How big a trade is, in both currencies."""

    base: float
    quote: float


@dataclass(frozen=True)
class Intent:
    """What the agent WANTS to do. It is only a proposal — never an action.

    The agent emits intents; nothing moves until the policy engine approves and
    the executor fills. The amount goes in ONE of two fields: units of the risky
    asset in base_amount, or money in quote_amount with base_amount at zero.
    """

    symbol: str
    side: Side
    base_amount: float    # quantity of base asset to buy/sell
    reason: str = ""      # agent's rationale, kept for the audit ledger
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None      # required for LIMIT orders
    quote_amount: float | None = None     # "trade exactly N quote" (on Bitso, MARKET BUY only)

    def __post_init__(self) -> None:
        # "BUY" as plain text is not `Side.BUY`, and whoever asked `is Side.BUY` took it for a sale
        object.__setattr__(self, "side", Side(self.side))
        object.__setattr__(self, "order_type", OrderType(self.order_type))

    @property
    def amount(self) -> float | None:
        """The one amount this intent states: quote if `quote_amount` is set, base otherwise.

        None if it isn't a real amount, or if it states two: the policy could judge one while the
        executor trades the other.
        """
        if self.quote_amount is None:
            return as_amount(self.base_amount)
        return as_amount(self.quote_amount) if self.base_amount == 0 else None

    def size(self, price: float) -> Size | None:
        """What would trade at `price`, or None if amount and price don't make a real trade.

        Policy and executors read the size HERE, so what gets approved is what gets traded.
        """
        amount, price_ = self.amount, as_amount(price)
        if amount is None or price_ is None:
            return None
        base, quote = (amount, amount * price_) if self.quote_amount is None else (amount / price_, amount)
        return None if as_amount(base) is None or as_amount(quote) is None else Size(base, quote)

    def notional(self, price: float) -> float:
        """Quote value of the intent at `price`; NaN if it isn't a real trade."""
        size = self.size(price)
        return math.nan if size is None else size.quote


@dataclass(frozen=True)
class Verdict:
    """The policy engine's ruling on an intent."""

    allowed: bool
    reason: str           # human-readable: why allowed, or why denied


@dataclass(frozen=True)
class Fill:
    """A completed execution. The only thing allowed to mutate the wallet.

    `fee_currency` matters on real venues: Bitso charges a BUY fee in the BASE
    asset received (not in quote). Defaulting to "quote" preserves the simulator's
    original semantics exactly; the live executor sets "base" for buys so the fee
    is debited from the correct leg — otherwise every live BUY reconciles as a
    mismatch and permanently false-trips the kill-switch.
    """

    symbol: str
    side: Side
    base_amount: float    # base actually transacted (positive)
    price: float          # effective fill price after slippage
    fee: float            # fee paid (>= 0), denominated in fee_currency
    ts: int
    fee_currency: str = "quote"           # "quote" or "base"

    @property
    def quote_delta(self) -> float:
        """Signed change to the quote balance caused by this fill.

        BUY  -> negative (we spend quote, plus the fee if it is charged in quote).
        SELL -> positive (we receive quote, minus the fee if charged in quote).
        """
        gross = self.base_amount * self.price
        quote_fee = self.fee if self.fee_currency == "quote" else 0.0
        if self.side is Side.BUY:
            return -(gross + quote_fee)
        return gross - quote_fee

    @property
    def base_delta(self) -> float:
        """Signed change to the base balance caused by this fill.

        A fee charged in base comes out of base on either side: a BUY receives less, a SELL
        gives up more (before, a SELL fee in base was debited from NEITHER leg).
        """
        base_fee = self.fee if self.fee_currency == "base" else 0.0
        if self.side is Side.BUY:
            return self.base_amount - base_fee
        return -(self.base_amount + base_fee)
