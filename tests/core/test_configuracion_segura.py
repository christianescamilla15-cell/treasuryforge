"""Regla ↔ prueba ↔ bandera: every risky capability sits behind a flag that is OFF by default,
no test or demo profile can switch real operation on, and the one live profile opts in
explicitly to exactly what it uses.

Reasons (lessons from production batch systems + defects found 2026-11-24):
  * operating live, high limits and new markets are risky capabilities: each needs its own
    flag, off by default. Before this round, arming run_autonomous with tier 0.55 / caps 0.60
    needed no opt-in, and the armed allowlist was whatever the volume scan returned (a pumped
    listing entered rule 4 on its own volume);
  * the default configuration must be safe without anybody remembering to pass a flag;
  * a test or demo profile (CI, Docker, compose, Makefile, the API image, the paper units, the
    VPS smoke test) must not be able to switch real operation on;
  * the live unit must pass the script's own refusal logic, or a redeploy fails closed.
"""

from __future__ import annotations

import ast
import itertools
import re
import shlex
import socket
from pathlib import Path

import pytest

from scripts.run_autonomous import REVIEWED_MARKETS, SAFE_LIMITS, armed_markets, build_parser, risk_violations
from treasuryforge.run_live import main as run_live_main
from treasuryforge.service import ServiceExit

ROOT = Path(__file__).resolve().parents[2]
RISKY_FLAGS = ("--arm", "--send", "--allow-high-limits", "--allow-new-markets")
# modules/names that can reach real money: real transports, credentials, signing SDKs
REAL_RAIL = ("treasuryforge.exchanges.bitso.transport", "treasuryforge.exchanges.bitso.secrets",
             "treasuryforge.exchanges.hyperliquid.secrets", "treasuryforge.exchanges.hyperliquid.live_executor",
             "hyperliquid", "eth_account", "keyring")
REAL_NAMES = {"make_http_transport", "resolve_credentials", "resolve_agent_credentials",
              "HlTwoPhaseExecutor"}
# the ONLY profile allowed to arm, and why
LIVE_UNITS = {"treasuryforge-scalp.service": "owner decision on owner funds (see the unit's comment)"}


# -- the default configuration is safe ---------------------------------------------
def test_run_autonomous_defaults_are_paper_safe_limits_and_reviewed_markets():
    args = build_parser().parse_args([])
    assert (args.arm, args.allow_high_limits, args.allow_new_markets) == (False, False, False)
    assert {k: getattr(args, k) for k in SAFE_LIMITS} == {k: v for k, (v, _) in SAFE_LIMITS.items()}
    assert risk_violations(args) == []
    assert armed_markets(["BTC", "PUMPCOIN", "ETH"], args) == ["BTC", "ETH"]


def test_run_live_with_no_configuration_refuses_to_operate():
    assert run_live_main({}) == int(ServiceExit.SAFE_HALTED)


def _add_arguments(path: Path) -> list[tuple[str, dict]]:
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                kw = {k.arg: k.value.value for k in node.keywords if isinstance(k.value, ast.Constant)}
                out.append((first.value, kw))
    return out


def _imports(path: Path) -> tuple[set[str], set[str]]:
    modules, names = set(), set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module or "")
            names.update(a.name for a in node.names)
    return modules, names


def _reaches_real_money(path: Path) -> bool:
    """Touches anything real: credentials, a real transport or a signing SDK."""
    modules, names = _imports(path)
    return bool(names & REAL_NAMES) or any(m == r or m.startswith(r + ".") for m in modules for r in REAL_RAIL)


def _can_place_real_orders(path: Path) -> bool:
    """Holds the ORDER rail: the HL exchange client, or Bitso's executor over the real transport.
    (Loading a key to sign without sending, or reading balances, is not placing an order.)"""
    modules, names = _imports(path)
    return bool({"hyperliquid.exchange", "treasuryforge.exchanges.hyperliquid.live_executor"} & modules
                or {"make_http_transport", "BitsoExecutor"} <= names)


SCRIPTS = sorted((ROOT / "scripts").glob("*.py"))


def test_every_script_that_can_place_real_orders_needs_an_explicit_flag_off_by_default():
    rail = [p for p in SCRIPTS if _can_place_real_orders(p)]
    # an explicit registry: a NEW script that can place orders must be looked at and added here
    assert {p.name for p in rail} == {"run_autonomous.py", "hl_live_order.py", "hl_scalp.py",
                                      "validate_live.py", "validate_hyperliquid.py"}
    problems = []
    for path in rail:
        args = dict(_add_arguments(path))
        risky = [f for f in RISKY_FLAGS if f in args]
        if not risky:
            problems.append(f"{path.name}: can place real orders with no --arm/--send flag")
        problems += [f"{path.name}: {f} is not a store_true flag off by default"
                     for f in risky if args[f].get("action") != "store_true" or args[f].get("default")]
        if "--mode" in args and args["--mode"].get("default") != "paper":
            problems.append(f"{path.name}: --mode defaults to {args['--mode'].get('default')!r}, not paper")
    assert problems == []


# -- the flags do what they say -------------------------------------------------------
@pytest.mark.parametrize("argv, refused", [
    (["--arm"], []),
    (["--arm", "--tier", "0.02"], ["--tier"]),
    (["--arm", "--max-notional-pct", "0.21"], ["--max-notional-pct"]),
    (["--arm", "--max-spend-pct", "0.6"], ["--max-spend-pct"]),
    (["--arm", "--max-dd", "0.2"], ["--max-dd"]),
    (["--arm", "--max-tx", "6"], ["--max-tx"]),
    (["--arm", "--policy-window", "600"], ["--policy-window"]),
    (["--arm", "--max-data-age", "600"], ["--max-data-age"]),
    (["--arm", "--tier", "0.01", "--max-dd", "0.05", "--policy-window", "7200"], []),  # stricter is fine
    (["--tier", "0.9", "--max-dd", "0.9"], []),                                       # paper: never refused
    (["--arm", "--allow-high-limits", "--tier", "0.9"], []),
], ids=["safe", "tier", "notional", "spend", "dd", "rate", "window", "staleness", "stricter",
        "paper", "opted-in"])
def test_arming_beyond_a_safe_limit_needs_allow_high_limits(argv, refused):
    problems = risk_violations(build_parser().parse_args(argv))
    assert [p.split(" ", 1)[0] for p in problems] == refused
    assert all(p.endswith("needs --allow-high-limits") for p in problems)


def test_new_markets_need_allow_new_markets():
    scanned = ["BTC", "NEWLISTING", "SOL", "ETH", "PUMP"]
    assert armed_markets(scanned, build_parser().parse_args(["--arm"])) == ["BTC", "SOL", "ETH"]
    assert armed_markets(scanned, build_parser().parse_args(["--arm", "--allow-new-markets"])) == scanned
    assert REVIEWED_MARKETS == {"BTC", "ETH", "SOL"}


# -- profiles: who may switch real operation on ------------------------------------
def _activates_real_operation(command: str) -> list[str]:
    try:
        tokens = shlex.split(command, comments=True)
    except ValueError:                       # unbalanced quotes in a YAML/Makefile fragment
        tokens = command.split()
    out = [t for t in tokens if t in ("--send", "--allow-high-limits", "--allow-new-markets")]
    pairs = list(itertools.pairwise(tokens))
    if "--arm" in tokens and ("--mode", "paper") not in pairs:
        out.append("--arm")
    if ("--mode", "live") in pairs:
        out.append("--mode live")
    out += [t for t in tokens if re.fullmatch(r"TF_MODE=live", t)]
    return out


def _executed_shell_lines(text: str) -> list[str]:
    """Shell lines that run (comments and heredoc bodies — printed instructions — excluded)."""
    lines, heredoc_end = [], None
    for raw in text.replace("\\\n", " ").splitlines():      # join continuation lines
        line = raw.strip()
        if heredoc_end is not None:
            heredoc_end = None if line == heredoc_end else heredoc_end
            continue
        m = re.search(r"<<-?\s*'?\"?(\w+)'?\"?", line)
        if m:
            heredoc_end = m.group(1)
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def _profile_commands() -> dict[str, list[str]]:
    profiles: dict[str, list[str]] = {}
    for name in ("Dockerfile", "api/Dockerfile"):
        profiles[name] = [line for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
                          if line.startswith(("CMD", "RUN", "ENTRYPOINT"))]
    profiles["docker-compose.yml"] = [line.split("command:", 1)[1] for line in
                                      (ROOT / "docker-compose.yml").read_text(encoding="utf-8").splitlines()
                                      if "command:" in line]
    profiles["Makefile"] = [line for line in (ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
                            if line.startswith("\t")]
    shell = [ROOT / "scripts" / "ci.sh", ROOT / "scripts" / "scan.sh", ROOT / "scripts" / "mutation.sh",
             ROOT / "deploy" / "setup_on_vps.sh", ROOT / "herramientas" / "humo.sh"]
    for path in [*sorted((ROOT / ".github" / "workflows").glob("*.yml")), *shell]:
        profiles[str(path.relative_to(ROOT))] = _executed_shell_lines(path.read_text(encoding="utf-8"))
    for unit in sorted((ROOT / "deploy").glob("*.service")):
        if unit.name not in LIVE_UNITS:
            profiles[str(unit.relative_to(ROOT))] = [
                line.split("=", 1)[1] for line in unit.read_text(encoding="utf-8").splitlines()
                if line.startswith("ExecStart=")]
    return profiles


def test_no_test_or_demo_profile_can_switch_real_operation_on():
    profiles = _profile_commands()
    assert len(profiles) >= 15 and sum(map(len, profiles.values())) >= 40   # it really read them
    offenders = {name: hits for name, cmds in profiles.items()
                 for hits in [[h for c in cmds for h in _activates_real_operation(c)]] if hits}
    assert offenders == {}


def test_the_vps_smoke_test_arms_only_against_the_emulator():
    lines = _executed_shell_lines((ROOT / "deploy" / "setup_on_vps.sh").read_text(encoding="utf-8"))
    armed = [line for line in lines if "--arm" in line]
    assert armed == ["./.venv/bin/python scripts/validate_live.py --mode paper --arm"]
    assert _activates_real_operation(armed[0]) == []
    assert _activates_real_operation("python scripts/validate_live.py --mode live --arm") == ["--arm", "--mode live"]


DEMO_MODULES = ["api/main.py", "run_demo.py", "scripts/sandbox.py", "scripts/stress.py", "scripts/dry_run_e2e.py"]


def test_demo_code_cannot_import_anything_that_reaches_real_money():
    assert {m: _reaches_real_money(ROOT / m) for m in DEMO_MODULES} == dict.fromkeys(DEMO_MODULES, False)
    assert _reaches_real_money(ROOT / "scripts" / "run_autonomous.py")     # control: the detector sees it


def test_the_test_profile_cannot_reach_an_exchange(network_attempts):
    from treasuryforge.exchanges.bitso.transport import make_http_transport

    with pytest.raises(RuntimeError, match="test profile: no network"):
        make_http_transport()("GET", "/api/v3/available_books/", "", {})
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw, \
            pytest.raises(RuntimeError, match="no network"):
        raw.connect(("192.0.2.10", 443))                              # literal IP: blocked at connect
    assert network_attempts == ["resolve api.bitso.com", "connect 192.0.2.10"]
    network_attempts.clear()                                          # expected attempts, not a leak


# -- the live profile opts in explicitly and passes the script's own refusal ------------
def _unit_argv(unit: Path) -> list[str]:
    line = next(line for line in unit.read_text(encoding="utf-8").splitlines() if line.startswith("ExecStart="))
    argv = shlex.split(line.split("=", 1)[1])
    return argv[argv.index("scripts/run_autonomous.py") + 1:]


def test_the_live_unit_opts_in_explicitly_and_would_start():
    unit = ROOT / "deploy" / "treasuryforge-scalp.service"
    assert set(LIVE_UNITS) == {unit.name}
    assert "ARMED LIVE" in unit.read_text(encoding="utf-8").splitlines()[1]
    argv = _unit_argv(unit)
    args = build_parser().parse_args(argv)
    assert args.arm and risk_violations(args) == []            # a redeploy does not fail closed
    without = [a for a in argv if a != "--allow-high-limits"]
    assert risk_violations(build_parser().parse_args(without)) != []   # ... and the opt-in is load-bearing
    assert args.allow_new_markets                              # its top-50 scan is an explicit decision


@pytest.mark.parametrize("knob", sorted(SAFE_LIMITS))
def test_a_limit_that_is_not_a_number_needs_the_flag_too(knob):
    # argparse reads "nan" as a float, and NaN is never above nor below the safe value
    args = build_parser().parse_args(["--arm"])
    assert risk_violations(args) == []
    setattr(args, knob, float("nan"))
    assert [v.split()[0] for v in risk_violations(args)] == [f"--{knob.replace('_', '-')}"]
