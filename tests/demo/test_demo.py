"""The public demo (`demo/`) runs a JavaScript copy of the engine. Here it answers to the original.

Random histories are played by the real `Runner`, with a new process after every restart, and by the page in a headless
Chrome: same decisions, same balances, same final seal. To record the market again:
`WAX_REGENERATE_DEMO=1 pytest tests/demo`
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
from pathlib import Path

import pytest

from tests.demo import browser
from treasuryforge import (
    AuditLog,
    Journal,
    MarketSimulator,
    MeanReversionAgent,
    PolicyConfig,
    PolicyEngine,
    Runner,
    SimExecutor,
    SimWallet,
    verify_chain,
)
from treasuryforge.audit import GENESIS
from treasuryforge.ledger_replay import recover
from treasuryforge.types import MarketTick

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "demo"
VISITOR = (ROOT / "tests" / "demo" / "visitor.js").read_text(encoding="utf-8")
MARKET = json.loads((DEMO / "market.json").read_text(encoding="utf-8"))
KEY = b"wax-demo"


def _simulated(**market) -> list[float]:
    return [round(tick.price, 2) for tick in MarketSimulator(start_price=100.0, **market).ticks(160)]


CRASH = _simulated(seed=3, drift=-0.02, volatility=0.02)          # the one on the page
CHOPPY = _simulated(seed=55, drift=0.0, volatility=0.04)          # rises and falls: every rule fires, and it also sells


class _Prices:
    """A market from the price where the previous process died."""

    symbol = "TOKEN"

    def __init__(self, prices: list[float], start: int) -> None:
        self.prices, self.start = prices, start

    def ticks(self, n: int):
        for ts in range(self.start, self.start + n):
            yield MarketTick(self.symbol, self.prices[ts], ts)


def _play(history: dict, remembers: bool, folder: Path) -> dict:
    """A history on the real engine. Between processes, only the money and what Wax keeps on disk survive."""
    wallet, seal, start = SimWallet(MARKET["cash"]), GENESIS, 0
    log, outcomes = folder / "audit.jsonl", set()
    for end in [*(last + 1 for last in history["restarts"]), history["until"] + 1]:
        journal = Journal(str(folder / "state")) if remembers else None
        policy = PolicyEngine(PolicyConfig(allowed_symbols=frozenset({"TOKEN"}), **MARKET["policy"]))
        if journal and (state := recover(journal)):
            policy.restore(state["policy"])
        audit = AuditLog(str(log), KEY, seal)
        runner = Runner(_Prices(history.get("prices", CRASH), start), MeanReversionAgent(**MARKET["agent"]), policy,
                        SimExecutor(MARKET["policy"]["fee_rate"], **MARKET["execution"]), wallet, journal, audit)
        report = runner.run(end - start)
        assert report.discrepancies == []
        outcomes |= {fill.side.value for fill in report.fills} | report.denials.keys()
        seal, start = audit.prev, end
    assert verify_chain(str(log), KEY)
    entries = [json.loads(line)["entry"] for line in log.read_text().splitlines()] if log.exists() else []
    anchor = policy.snapshot()["starting_equity"]
    return {"decisions": len(entries), "seal": seal if entries else None, "cash": wallet.quote,
            "tokens": wallet.base_balance("TOKEN"), "tripped": policy.tripped, "entries": entries,
            "floor": anchor and anchor * (1 - MARKET["policy"]["max_drawdown_pct"]), "outcomes": outcomes}


@pytest.fixture
def play(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(os, "fsync", lambda fd: None)     # what survives a real kill is tests/core's business
    return lambda history: [_play(history, remembers, tmp_path_factory.mktemp("run")) for remembers in (False, True)]


@pytest.fixture(scope="module")
def visit(tmp_path_factory):
    if browser.CHROME is None:
        assert not os.environ.get("CI"), "CI needs Chrome: without it nobody compares the page with the engine"
        pytest.skip("without Chrome there is no way to see the demo")
    return lambda *visits, folder=DEMO: browser.visit(
        folder, [(query, f"{VISITOR}\n{call}") for query, call in visits], tmp_path_factory.mktemp("chrome"))


@pytest.fixture(scope="module", params=["es", "en"])
def page(request, visit) -> list[dict]:
    """Three restarts with the button, and then a reload."""
    query = f"?lang={request.param}"
    pages, errors = visit((query, "visitDemo(3)"), (query, "visitDemo(0)"))
    assert errors == [] and {p["language"] for p in pages} == {request.param}
    return pages


def _histories(prices: list[float], n: int, seed: int) -> list[dict]:
    rng, last = random.Random(seed), len(prices) - 1
    histories = [{"restarts": [], "until": last}, {"restarts": list(range(last)), "until": last}]
    for _ in range(n - 2):
        restarts = sorted(rng.sample(range(last), rng.randint(0, 12)))
        histories.append({"restarts": restarts, "until": rng.randint(max(restarts, default=0) + 1, last)})
    return [{**history, "prices": prices} for history in histories]


def test_the_market_of_the_demo_is_the_simulators():
    if os.environ.get("WAX_REGENERATE_DEMO"):
        text = json.dumps({**MARKET, "prices": CRASH}, separators=(",", ":"))
        (DEMO / "market.json").write_text(text + "\n", encoding="utf-8")
        pytest.fail("demo/market.json recorded again: review the diff and run without the variable")
    assert MARKET["prices"] == CRASH


def test_the_page_decides_the_same_as_the_engine(visit, play):
    histories = _histories(CRASH, 60, seed=1) + _histories(CHOPPY, 40, seed=2)
    (in_the_page,), errors = visit(("", f"playInThePage({json.dumps(histories)})"))
    assert errors == [] and len(in_the_page) == len(histories)
    forgot, outcomes = 0, set()
    for history, copies in zip(histories, in_the_page, strict=True):
        for name, original, copy in zip(("forgetful", "wax"), play(history), copies, strict=True):
            reasons = [entry["reason"].split()[0] for entry in original.pop("entries")]
            outcomes |= original.pop("outcomes")
            assert copy == original, (name, history)
            braked = reasons.index("DENY:circuit_breaker") if "DENY:circuit_breaker" in reasons else len(reasons)
            if name == "wax":
                assert "ALLOW" not in reasons[braked:], history         # no restart ever releases it
            else:
                forgot += "ALLOW" in reasons[braked:]
    assert forgot > 30
    assert outcomes == {"BUY", "SELL", "DENY:circuit_breaker", "DENY:notional", "DENY:rate_limit",
                        "DENY:insufficient_quote", "DENY:fill_aborted"}, "a branch of the copy goes unproven"


def test_the_page_shows_what_the_engine_did(page, play):
    texts = page[0]["texts"][page[0]["language"]]
    stops = [*page[0]["stops"], page[1]["stops"][0]]
    assert [len(stop["history"]["restarts"]) for stop in stops] == [0, 1, 2, 3, 4]       # the reload is the fourth
    for stop in stops:
        forgetful, wax = play(stop["history"])
        price = CRASH[stop["history"]["until"]]
        for copy, shown in zip((forgetful, wax), stop["copies"], strict=True):
            money = [f"${n:,.0f}" for n in (copy["cash"], copy["tokens"] * price, copy["floor"])]
            assert shown == [*money, texts["brake_on" if copy["tripped"] else "brake_off"]]
        n = len(stop["history"]["restarts"])
        gaps = {"n": n, "cash": f"${wax['cash']:,.0f}", "spent": f"${wax['cash'] - forgetful['cash']:,.0f}"}
        assert stop["status"] == texts["status_spent" if n else "status_start"].format(**gaps)
        assert (wax["cash"] > forgetful["cash"]) == (n > 0)


def test_the_log_on_the_page_is_sealed_and_finds_the_altered_line(page, play):
    for visited in page:
        texts = visited["texts"][visited["language"]]
        _, wax = play(visited["stops"][-1]["history"])
        entries = wax["entries"][-8:]
        for (step, price, ruling, _), entry in zip(visited["log"], entries, strict=True):
            order = texts[entry["intent"]["side"]].format(n=f"{entry['intent']['base_amount']:g}")
            reason = texts[entry["reason"].removeprefix("DENY:").split()[0]]
            assert (step, float(price), ruling) == (texts["step"].format(n=entry["ts"]), entry["price"], f"{order}, {reason}")
        assert visited["log"][-1][3] == wax["seal"][:8]
        intact, broken, marks, mended, clean = visited["verdicts"]
        assert intact == mended == texts["seals_ok"].format(n=wax["decisions"])
        assert broken == texts["seals_broken"].format(n=entries[2]["ts"])
        assert marks == ["", "", "broken"] + ["doubted"] * 5 and clean == [""] * 8


def test_the_page_says_the_same_in_both_languages(page):
    es, en = page[0]["texts"]["es"], page[0]["texts"]["en"]
    gaps = [{key: sorted(re.findall(r"\{\w+\}", text)) for key, text in texts.items()} for texts in (es, en)]
    assert gaps[0] == gaps[1]
    assert page[0]["translated"]
    assert all(text == page[0]["texts"][page[0]["language"]][key] for key, text in page[0]["translated"])


def test_changing_language_keeps_the_run_and_is_not_a_restart(visit):
    (es, en), errors = visit(("?lang=es", "visitDemo(2)"), ("?lang=en", "visitDemo(0)"))
    left, found = es["stops"][-1], en["stops"][0]
    assert errors == [] and (es["language"], en["language"]) == ("es", "en")
    assert found["history"] == left["history"] and len(left["history"]["restarts"]) == 2
    assert [copy[:3] for copy in found["copies"]] == [copy[:3] for copy in left["copies"]]


def test_when_the_market_ends_there_is_nothing_left_to_restart(visit, play):
    (played, reloaded), errors = visit(("?lang=en", "visitDemo(99)"), ("?lang=en", "visitDemo(0)"))
    start, *_, end = played["stops"]
    forgetful, wax = (f"${copy['cash']:,.0f}" for copy in play(end["history"]))
    assert errors == [] and end["history"]["until"] == len(CRASH) - 1
    assert end["status"] == played["texts"]["en"]["status_end"].format(
        n=len(end["history"]["restarts"]), price=f"${CRASH[-1]:,.2f}", forgetful=forgetful, wax=wax)
    assert (start["offers"], end["offers"]) == (["restart", "reload"], ["again"])
    assert reloaded["stops"] == [end]


def test_a_language_that_does_not_exist_does_not_leave_the_page_blank(visit):
    (page,), errors = visit(("?lang=constructor", "visitDemo(0)"))
    assert errors == [] and page["language"] in ("es", "en") and "play" in page["sections"]


@pytest.mark.parametrize("stalled", [False, True])
def test_without_its_market_the_page_says_so(visit, tmp_path, stalled):
    folder = shutil.copytree(DEMO, tmp_path / "demo", ignore=shutil.ignore_patterns("market.json"))
    if stalled:
        os.mkfifo(folder / "market.json")                 # whoever asks for it waits forever
        app = (folder / "app.mjs").read_text(encoding="utf-8")
        assert "PATIENCE = 10_000" in app
        (folder / "app.mjs").write_text(app.replace("PATIENCE = 10_000", "PATIENCE = 200"), encoding="utf-8")
    (page,), errors = visit(("?lang=en", "visitDemo(0)"), folder=folder)
    assert page["sections"] == ["failed", "why"] and errors
