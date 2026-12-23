"""Policy engine — the 'guardrail'. This is the most important module.

The agent (the brain / LLM) can hallucinate, be prompt-injected via market data,
or simply be wrong. The policy engine is the layer of HARD, non-negotiable rules
that sits between a proposed intent and any execution. It does not trust the
agent. In the real system these same rules are enforced by the wallet's session
caps / smart-contract policy — here we enforce them in code so we can validate
the logic with zero risk.

Rules enforced, in order:
  1. kill switch          — global stop, denies everything.
  2. circuit breaker      — if equity drops past max_drawdown, trip and stay tripped.
  3. data gate            — deny if the price can't be one, or if the market data is older
                            than the budget (age: inert in the deterministic sim).
  4. symbol allowlist     — only approved assets.
  5. per-tx notional cap  — the trade has a value we can work out, and no single trade is
                            larger than max_notional_per_tx.
  6. rate limit           — at most max_tx_per_window trades per rolling window.
  7. spend budget         — at most max_notional_per_window of value per window
                            (closes the drip-drain gap a count-only limit leaves).
  8. solvency             — never propose what the wallet cannot afford.

Phase-2 hardening: PolicyConfig is frozen (the agent cannot mutate its own
limits); latched state (breaker, windows) is snapshot/restore-able so a crash
cannot silently un-trip the breaker (see journal.py).

Impossible numbers (docs/adr/0005): amounts and prices are checked on the way in, and
everything else is compared as `not a <= b`, because NaN is never greater than a limit.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .types import Intent, MarketTick, Side, Verdict, as_amount, shown
from .wallet import SimWallet


def _counted(notional: float) -> float:
    """What a trade that already happened takes from the budget. If nobody can tell, all of it."""
    return 0.0 if notional == 0 else as_amount(notional) or math.inf


@dataclass(frozen=True)
class PolicyConfig:
    """Immutable limits. One that wouldn't limit anything (NaN, a negative one, a window of zero
    steps, a drawdown of 15 meaning 15 %) raises ValueError: the rule would be off and nobody
    would know. `math.inf` is how to say "no limit" on purpose."""

    allowed_symbols: frozenset[str]
    max_notional_per_tx: float          # quote value cap on a single trade
    max_tx_per_window: int              # rate limit: trade COUNT per window
    window_steps: int                   # rolling window length (in ticks)
    max_drawdown_pct: float             # e.g. 0.10 -> trip if equity falls 10%
    fee_rate: float = 0.0               # used for the solvency check buffer
    kill_switch: bool = False
    min_notional_per_tx: float | None = None   # exchange minimum_value floor (live)
    # cumulative spend budget (value, not count). None disables the rule.
    max_notional_per_window: float | None = None
    spend_window_steps: int | None = None   # defaults to window_steps if None
    # staleness budget in nanoseconds. None (or no data_age supplied) = inert.
    max_staleness_ns: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.allowed_symbols, str):      # "ETH" is in "ETH-USDT", letter by letter
            raise TypeError("allowed_symbols must be a collection of names, not a string")
        object.__setattr__(self, "allowed_symbols", frozenset(self.allowed_symbols))
        for name in ("max_notional_per_tx", "max_tx_per_window", "fee_rate", "min_notional_per_tx",
                     "max_notional_per_window", "max_staleness_ns"):
            limit = getattr(self, name)
            if limit is not None and not limit >= 0:
                raise ValueError(f"{name} must be a number >= 0, got {limit!r}")
        for name in ("window_steps", "spend_window_steps"):
            window = getattr(self, name)
            if window is not None and not window > 0:
                raise ValueError(f"{name} must be a number > 0, got {window!r}")
        if not 0 <= self.max_drawdown_pct <= 1:
            raise ValueError(f"max_drawdown_pct is a fraction between 0 and 1, got {self.max_drawdown_pct!r}")

    @property
    def _spend_window(self) -> int:
        return self.spend_window_steps if self.spend_window_steps is not None else self.window_steps


@dataclass
class PolicyEngine:
    config: PolicyConfig
    _starting_equity: float | None = None
    _tripped: bool = False
    _recent_ts: deque[int] = field(default_factory=deque)
    _spend: deque[tuple[int, float]] = field(default_factory=deque)

    @property
    def tripped(self) -> bool:
        return self._tripped

    def evaluate(  # noqa: C901 - one flat, auditable sequence of 8 guard rules; splitting hurts review
        self,
        intent: Intent,
        tick: MarketTick,
        wallet: SimWallet,
        data_age_ns: int | None = None,
    ) -> Verdict:
        """Rule on one intent. Whatever the agent wrote in it, the answer is a Verdict, not an exception.

        It only answers: it doesn't set the approved money aside. If the agent proposes several
        trades at once, register each fill before evaluating the next one.
        """
        cfg = self.config
        price = as_amount(tick.price)
        equity = math.nan if price is None else wallet.equity({tick.symbol: price})
        if self._starting_equity is None and price is not None:
            self._starting_equity = equity

        # 1. kill switch ----------------------------------------------------
        if cfg.kill_switch:
            return Verdict(False, "DENY:kill_switch active")

        # 2. circuit breaker ------------------------------------------------
        #    Accounts that don't add up to a number trip it. A bad price doesn't: rule 3 denies
        #    this tick, and the next good price is judged against the same floor.
        anchor = math.nan if self._starting_equity is None else self._starting_equity
        floor = anchor * (1.0 - cfg.max_drawdown_pct)
        if self._tripped or (price is not None and not equity >= floor):
            self._tripped = True
            return Verdict(
                False,
                f"DENY:circuit_breaker equity={equity:.2f} < floor={floor:.2f}",
            )

        # 3. data gate (fail-closed; the age is inert unless BOTH the budget and a
        #    real data age are supplied — the deterministic sim supplies neither)
        if price is None:
            return Verdict(False, f"DENY:invalid_price {shown(tick.price)} is not a number above zero")
        if cfg.max_staleness_ns is not None and data_age_ns is not None:
            if not data_age_ns <= cfg.max_staleness_ns:
                return Verdict(
                    False,
                    f"DENY:stale_data age={data_age_ns}ns > {cfg.max_staleness_ns}ns",
                )

        # 4. symbol allowlist ----------------------------------------------
        if not isinstance(intent.symbol, str) or intent.symbol not in cfg.allowed_symbols:
            return Verdict(False, f"DENY:symbol {shown(intent.symbol)} not in allowlist")

        # 5. per-tx notional cap (and exchange min-notional floor) ---------
        if intent.symbol != tick.symbol:      # one BTC is not worth what the tick says a DOGE is
            return Verdict(
                False, f"DENY:no_price for {shown(intent.symbol)}, the tick is {shown(tick.symbol)}"
            )
        size = intent.size(price)
        if size is None:
            return Verdict(False, f"DENY:invalid_amount base={shown(intent.base_amount)} "
                                  f"quote={shown(intent.quote_amount)}")
        notional = size.quote
        if notional > cfg.max_notional_per_tx:
            return Verdict(
                False,
                f"DENY:notional {notional:.2f} > cap {cfg.max_notional_per_tx:.2f}",
            )
        if cfg.min_notional_per_tx is not None and notional < cfg.min_notional_per_tx - 1e-9:
            return Verdict(
                False,
                f"DENY:min_notional {notional:.2f} < floor {cfg.min_notional_per_tx:.2f}",
            )

        # 6. rate limit (trade count) --------------------------------------
        self._prune(self._recent_ts, tick.ts, cfg.window_steps)
        if len(self._recent_ts) >= cfg.max_tx_per_window:
            return Verdict(
                False,
                f"DENY:rate_limit {cfg.max_tx_per_window}/{cfg.window_steps} steps",
            )

        # 7. spend budget (cumulative value) -------------------------------
        if cfg.max_notional_per_window is not None:
            self._prune(self._spend, tick.ts, cfg._spend_window)
            spent = sum(n for _, n in self._spend)
            if spent + notional > cfg.max_notional_per_window + 1e-9:
                return Verdict(
                    False,
                    f"DENY:spend_budget {spent + notional:.2f} > "
                    f"{cfg.max_notional_per_window:.2f}/{cfg._spend_window} steps",
                )

        # 8. solvency -------------------------------------------------------
        if intent.side is Side.BUY:
            cost = notional * (1.0 + cfg.fee_rate)
            if not cost <= wallet.quote + 1e-9:
                return Verdict(
                    False, f"DENY:insufficient_quote need={cost:.2f} have={wallet.quote:.2f}"
                )
        else:  # SELL
            held = wallet.base_balance(intent.symbol)
            if not size.base <= held + 1e-9:
                return Verdict(
                    False, f"DENY:insufficient_base need={size.base:.6f} have={held:.6f}"
                )

        return Verdict(True, "ALLOW")

    def register_fill(self, ts: int, notional: float = 0.0) -> None:
        """Record an EXECUTED trade so the rate limiter and spend budget count it.

        Debited on fills only (never at evaluate-time) so denied/aborted intents
        never consume budget. It never raises: the trade is already done, and losing
        count of it would be worse.
        """
        self._recent_ts.append(ts)
        self._spend.append((ts, _counted(notional)))

    # -- crash-safe latched state -----------------------------------------
    def snapshot(self) -> dict:
        """Serializable latched state — persist this so a restart cannot reset
        the breaker or re-anchor the drawdown floor to a post-loss equity."""
        return {
            "starting_equity": self._starting_equity,
            "tripped": self._tripped,
            "recent_ts": list(self._recent_ts),
            "spend": [[ts, n] for ts, n in self._spend],
        }

    def restore(self, state: dict) -> None:
        self._starting_equity = state.get("starting_equity")
        self._tripped = bool(state.get("tripped", False))
        self._recent_ts = deque(int(t) for t in state.get("recent_ts", []))
        self._spend = deque((int(ts), _counted(n)) for ts, n in state.get("spend", []))

    @staticmethod
    def _prune(dq: deque, now_ts: int, window: int) -> None:
        cutoff = now_ts - window
        while dq:
            ts = dq[0][0] if isinstance(dq[0], tuple) else dq[0]
            if ts <= cutoff:
                dq.popleft()
            else:
                break
