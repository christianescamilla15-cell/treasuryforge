"""Runner — orchestrates the 24/7 loop (here: N discrete steps).

For each tick:  agent.decide -> policy.evaluate -> (if allowed) executor.execute.
Every decision and ruling is appended to an auditable ledger, so we can verify
the system "makes correct operations" by reading exactly what happened and why.

With a Journal, the WAL alone rebuilds the durable state (see ledger_replay.py): a
`genesis` event with the state at run start, the drawdown `anchor` the policy fixes on
its first evaluation, every `fill` (symbol, fee currency and the notional the windows
count) and the breaker `trip`. A freshly latched breaker is persisted BEFORE the audit
log announces it, so no durable record can say "tripped" while the state says otherwise.

This is the loop you would later wrap in a service (nssm / VPS) for real 24/7
operation — but only after the local validation gates are green.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from . import control_totals, ledger_replay
from .agent import Strategy
from .audit import AuditLog
from .executor import Executor
from .journal import Journal
from .market import MarketSimulator
from .policy import PolicyEngine
from .types import Fill, Intent, MarketTick, Verdict, as_amount, shown
from .wallet import FillRejected, InsufficientFunds, SimWallet


def _written(value: object) -> object:
    """What somebody else wrote, as it came if JSON can hold it, or as text: NaN isn't JSON."""
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return shown(value)
    return value


def _order(intent: Intent) -> str:
    """The intent in words, for the ledger: "BUY 2.0", or "BUY $50.0" when it states money."""
    stated, sign = (intent.base_amount, "") if intent.quote_amount is None else (intent.quote_amount, "$")
    return f"{intent.side.value} {sign}{shown(stated) if intent.amount is None else intent.amount}"


def _decision(tick: MarketTick, intent: Intent, verdict: Verdict) -> dict:
    """The audit entry: what was proposed, as it was written, and what the policy answered."""
    proposed = {"symbol": _written(intent.symbol), "side": intent.side.value,
                "base_amount": _written(intent.base_amount)}
    if intent.quote_amount is not None:
        proposed["quote_amount"] = _written(intent.quote_amount)
    return {"ts": tick.ts, "price": _written(tick.price), "intent": proposed,
            "allowed": verdict.allowed, "reason": verdict.reason}


@dataclass
class LedgerEvent:
    ts: int
    price: float
    kind: str                 # "FILL", "DENIED", or "HOLD"
    detail: str
    equity: float


@dataclass
class RunReport:
    initial_equity: float
    final_equity: float
    fills: list[Fill] = field(default_factory=list)
    ledger: list[LedgerEvent] = field(default_factory=list)
    denials: dict[str, int] = field(default_factory=dict)
    breaker_tripped: bool = False
    ref_prices: list[float] = field(default_factory=list)    # reference price of each fill
    controls: control_totals.ControlTotals = field(default_factory=control_totals.ControlTotals)
    discrepancies: list[str] = field(default_factory=list)   # failed cuadres (empty = OK)

    @property
    def pnl(self) -> float:
        return self.final_equity - self.initial_equity

    @property
    def pnl_pct(self) -> float:
        return self.pnl / self.initial_equity if self.initial_equity else 0.0

    def summary(self) -> str:
        lines = [
            "=== treasuryforge run report ===",
            f"steps          : {len(self.ledger)}",
            f"fills executed : {len(self.fills)}",
            f"denied intents : {sum(self.denials.values())}",
            f"initial equity : {self.initial_equity:,.2f}",
            f"final equity   : {self.final_equity:,.2f}",
            f"pnl            : {self.pnl:+,.2f} ({self.pnl_pct:+.2%})",
            f"breaker tripped: {self.breaker_tripped}",
            f"controls       : {self.controls.render()}",
            f"cuadres        : {'OK' if not self.discrepancies else len(self.discrepancies)}",
        ]
        if self.denials:
            lines.append("denials by reason:")
            for reason, n in sorted(self.denials.items(), key=lambda kv: -kv[1]):
                lines.append(f"  {n:>4}x  {reason}")
        lines.extend(f"  ! {d}" for d in self.discrepancies)
        return "\n".join(lines)


@dataclass
class Runner:
    market: MarketSimulator
    agent: Strategy
    policy: PolicyEngine
    executor: Executor
    wallet: SimWallet
    journal: Journal | None = None          # durable crash-safe state (optional)
    audit: AuditLog | None = None           # tamper-evident decision log (optional)
    execution_delay: int = 1                # fill at t+execution_delay (1 = next tick).
    #   Point-in-time discipline: the agent decides on tick t but the order fills
    #   at the NEXT tick's price, so it can never trade on the bar it is still
    #   forming (kills the #1 backtest bug: signal-on-close / fill-on-same-close).

    def _state(self, ts: int) -> dict:
        return {"last_ts": ts, "policy": self.policy.snapshot(), "wallet": self.wallet.snapshot()}

    def run(self, steps: int) -> RunReport:
        report = RunReport(initial_equity=0.0, final_equity=0.0)
        first = True
        pending: tuple[Intent, int] | None = None     # (approved intent, decided_ts)
        initial_balances = self.wallet.snapshot()
        anchored = True
        if self.journal is not None:
            self.journal.append_event({"kind": "genesis", "state": {
                "policy": self.policy.snapshot(), "wallet": self.wallet.snapshot()}})
            anchored = self.policy.snapshot()["starting_equity"] is not None

        for tick in self.market.ticks(steps):
            if first and as_amount(tick.price) is not None:
                report.initial_equity = self.wallet.equity({tick.symbol: tick.price})
                first = False

            # settle a previously-approved intent at THIS tick's price
            if pending is not None:
                self._settle(report, pending[0], tick)
                pending = None

            intent = self.agent.decide(tick, self.wallet)
            if intent is None:
                self._log(report, tick.ts, tick.price, "HOLD", "no signal")
                continue

            was_tripped = self.policy.tripped
            verdict: Verdict = self.policy.evaluate(intent, tick, self.wallet)
            if self.journal is not None:
                anchor = self.policy.snapshot()["starting_equity"]
                if not anchored and anchor is not None:      # None until the first price that can be one
                    anchored = True
                    self.journal.append_event({"kind": "anchor", "ts": tick.ts, "starting_equity": anchor})
                if self.policy.tripped and not was_tripped:
                    # a freshly latched breaker is money-relevant — persist it before announcing it
                    self.journal.append_event({"kind": "trip", "ts": tick.ts, "reason": verdict.reason})
                    self.journal.checkpoint(self._state(tick.ts))
            if self.audit is not None:
                self.audit.record(_decision(tick, intent, verdict))
            if not verdict.allowed:
                self._tally_denial(report, verdict.reason)
                self._log(report, tick.ts, tick.price, "DENIED",
                          f"{_order(intent)} :: {verdict.reason}")
                continue

            if self.execution_delay <= 0:
                self._settle(report, intent, tick)       # same-tick fill (opt-out)
            else:
                pending = (intent, tick.ts)              # fill on the next tick

        report.final_equity = self.wallet.equity(self._last_prices)
        report.breaker_tripped = self.policy.tripped
        report.controls = control_totals.control_totals(zip(report.fills, report.ref_prices))
        report.discrepancies.extend(
            control_totals.reconcile_balances(initial_balances, report.fills, self.wallet.snapshot()))
        if self.journal is not None:
            report.discrepancies.extend(ledger_replay.verify(self.journal, self.policy.config))
        return report

    def _settle(self, report: RunReport, intent: Intent, tick: MarketTick) -> None:
        before = self.wallet.snapshot()
        try:
            fill = self.executor.execute(intent, tick, self.wallet)
        except FillRejected as refused:
            # between decision and fill the price moved, or stopped being one — abort, never overdraw
            why = "price moved" if isinstance(refused, InsufficientFunds) else "impossible fill"
            self._tally_denial(report, f"DENY:fill_aborted {why.replace(' ', '_')}")
            self._log(report, tick.ts, tick.price, "DENIED", f"{_order(intent)} :: fill_aborted ({why})")
            return
        report.discrepancies.extend(
            control_totals.check_order(fill, tick.price, before, self.wallet.snapshot()))
        notional = fill.base_amount * fill.price
        self.policy.register_fill(tick.ts, notional)
        report.fills.append(fill)
        report.ref_prices.append(tick.price)
        self._log(report, tick.ts, tick.price, "FILL",
                  f"{fill.side.value} {fill.base_amount} @ {fill.price} "
                  f"fee={fill.fee} :: {intent.reason}")
        if self.journal is not None:
            self.journal.append_event({
                "kind": "fill", "ts": fill.ts, "symbol": fill.symbol, "side": fill.side.value,
                "base": fill.base_amount, "price": fill.price, "fee": fill.fee,
                "fee_currency": fill.fee_currency, "notional": notional, "ref_price": tick.price,
            })
            self.journal.checkpoint(self._state(fill.ts))

    # -- helpers -----------------------------------------------------------
    _last_prices: dict[str, float] = field(default_factory=dict)

    def _log(self, report: RunReport, ts: int, price: float, kind: str, detail: str) -> None:
        if as_amount(price) is not None:           # a price that can't be one doesn't mark the wallet
            self._last_prices = {self.market.symbol: price}
        report.ledger.append(
            LedgerEvent(ts, price, kind, detail, self.wallet.equity(self._last_prices))
        )

    @staticmethod
    def _tally_denial(report: RunReport, reason: str) -> None:
        # collapse to the rule name (text before the first space) for the histogram
        key = reason.split(" ", 1)[0]
        report.denials[key] = report.denials.get(key, 0) + 1
