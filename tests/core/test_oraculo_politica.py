"""The policy engine against a HAND-WRITTEN oracle, rule by rule (tests/golden/politica_8_reglas.json).

Reason (a lesson from production batch systems): a test that asserts an assumption without an oracle makes
the error permanent, and a total can hide a rule that is wrong. So the expected decisions were
computed by hand — not by running the engine — with binary-exact numbers at every boundary,
and the match is measured PER RULE ("coincide en N de M"), not only overall.

Control negativo: an engine that lost one rule must drop below 100 % on exactly that rule and
stay at 100 % on the other seven — the oracle really discriminates, rule by rule.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from treasuryforge import PolicyConfig, PolicyEngine, SimWallet
from treasuryforge.types import Intent, MarketTick, Side, Verdict

GOLDEN = Path(__file__).resolve().parent.parent / "golden" / "politica_8_reglas.json"
ORACLE = json.loads(GOLDEN.read_text(encoding="utf-8"))

# the denial token each rule names (rule 5 has four: no way to value the trade, the cap and the exchange's minimum)
RULE_OF_TOKEN = {"kill_switch": 1, "circuit_breaker": 2, "invalid_price": 3, "stale_data": 3, "symbol": 4,
                 "no_price": 5, "invalid_amount": 5, "notional": 5, "min_notional": 5, "rate_limit": 6,
                 "spend_budget": 7, "insufficient_quote": 8, "insufficient_base": 8}


def _merged(case: dict) -> dict:
    out = {}
    for key, base in ORACLE["base"].items():
        override = case.get(key)
        out[key] = {**base, **override} if isinstance(base, dict) and override is not None else (
            base if override is None else override)
    return out


def _decision(verdict: Verdict) -> dict:
    if verdict.allowed:
        return {"decision": "ALLOW"}
    return {"decision": "DENY", "motivo": verdict.reason.removeprefix("DENY:").split(" ", 1)[0]}


def _evaluate(make_engine: Callable[[PolicyConfig], PolicyEngine], case: dict) -> dict:
    c = _merged(case)
    cfg = PolicyConfig(**{**c["config"], "allowed_symbols": frozenset(c["config"]["allowed_symbols"])})
    engine = make_engine(cfg)
    wallet = SimWallet(quote=c["cartera"]["quote"], positions=dict(c["cartera"]["posiciones"]))
    i = c["intencion"]
    intent = Intent(i["simbolo"], Side(i["lado"]), float(i["base"]),
                    quote_amount=None if i["quote"] is None else float(i["quote"]))
    symbol = c["tick"].get("simbolo", i["simbolo"])
    for prior in c["previas"]:                            # earlier evaluations (anchor, a trip)
        engine.evaluate(intent, MarketTick(symbol, float(prior["precio"]), prior["ts"]), wallet)
    for ts, notional in c["llenados_previos"]:
        engine.register_fill(ts, notional)
    tick = MarketTick(symbol, float(c["tick"]["precio"]), c["tick"]["ts"])
    return _decision(engine.evaluate(intent, tick, wallet, data_age_ns=c["edad_datos_ns"]))


def _match_per_rule(make_engine) -> dict[int, tuple[int, int, list[str]]]:
    table: dict[int, tuple[int, int, list[str]]] = {}
    for case in ORACLE["casos"]:
        got = _evaluate(make_engine, case)
        ok, n, misses = table.get(case["regla"], (0, 0, []))
        hit = got == case["esperado"]
        table[case["regla"]] = (ok + hit, n + 1, misses if hit else [*misses, f"{case['id']}: {got}"])
    return table


def _render(table) -> str:
    return "\n".join(f"regla {r}: coincide en {ok} de {n}" + (f"  {miss}" if miss else "")
                     for r, (ok, n, miss) in sorted(table.items()))


def test_the_oracle_covers_each_rule_with_an_allow_and_a_deny_at_its_boundary():
    by_rule: dict[int, set[str]] = {}
    for case in ORACLE["casos"]:
        by_rule.setdefault(case["regla"], set()).add(case["esperado"]["decision"])
        if case["esperado"]["decision"] == "DENY":
            assert RULE_OF_TOKEN[case["esperado"]["motivo"]] == case["regla"], case["id"]
    assert by_rule == {r: {"ALLOW", "DENY"} for r in range(1, 9)}


def test_the_engine_matches_the_hand_written_oracle_rule_by_rule():
    table = _match_per_rule(PolicyEngine)
    assert {r: (ok, n) for r, (ok, n, _) in table.items()} == {r: (n, n) for r, (_, n, _) in table.items()}, \
        _render(table)
    assert sum(n for _, n, _ in table.values()) == len(ORACLE["casos"]) == 45


class _WithoutRule(PolicyEngine):
    """Control negativo: the real engine with ONE rule removed — its denials become ALLOW."""

    lost: int = 0

    def evaluate(self, intent, tick, wallet, data_age_ns=None):
        verdict = super().evaluate(intent, tick, wallet, data_age_ns)
        token = verdict.reason.removeprefix("DENY:").split(" ", 1)[0]
        if not verdict.allowed and RULE_OF_TOKEN.get(token) == self.lost:
            return Verdict(True, "ALLOW")
        return verdict


@pytest.mark.parametrize("lost", range(1, 9))
def test_an_engine_missing_one_rule_fails_exactly_that_rule(lost):
    def make(cfg):
        engine = _WithoutRule(cfg)
        engine.lost = lost
        return engine

    table = _match_per_rule(make)
    failing = {r for r, (ok, n, _) in table.items() if ok < n}
    assert failing == {lost}, _render(table)
