# Wax · `treasuryforge`

[![ci](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/ci.yml/badge.svg)](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/ci.yml)
[![seguridad](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/seguridad.yml/badge.svg)](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/seguridad.yml)

**English** · [Español](README.es.md)

**The strategy can only propose. Eight rules decide, and a restart never makes the breaker forget that it tripped.**

Wax simulates a crypto treasury to answer one question: what happens when whoever makes the decisions is wrong? The strategy
never touches the wallet. It proposes an order, a separate engine approves or denies it with fixed rules, and only what was
approved gets executed. Today the strategy is a plain algorithm; an LLM would go in the same place, with the same limits.

**[Release its brake](https://ch-demo-treasuryforge.vercel.app/?lang=en)**: the market crashes, two copies of the program buy
every dip, and their brake stops them. Restart them and see which one starts spending again.

<a href="https://ch-demo-treasuryforge.vercel.app/?lang=en"><img src="docs/capturas/demo-en.png" alt="The demo after four restarts. The copy that keeps its brake only in memory went from $5,030 in cash to $977. Wax, which keeps it on disk, still has $5,030."></a>

## What it does when something goes wrong

| What happens | What it does |
|---|---|
| The strategy asks for more than the limit per order | Denies it and names the rule |
| It asks for many small orders instead | The spending limit per time window stops it |
| The price is old | Denies the order |
| The amount or the price is negative, or isn’t even a number | Denies the order. A strategy with a figure like that in its record gets no money either |
| The portfolio falls below its floor | Trips the breaker and approves nothing else. Restarting doesn’t release it |
| The process is killed halfway through (`kill -9`) | On restart the breaker is still tripped, and no approved order is lost or placed twice |
| The exchange doesn’t say whether an order arrived | Asks first and only then retries, with the same identifier |
| Someone edits, reorders or removes an entry in the middle of the log | The check fails |

## How it is tested

| | |
|---|---|
| Rules | [Every business rule](docs/reglas.md) (in Spanish) is mapped to the tests that fail if it breaks |
| The eight limits | 45 decisions written by hand, with a yes and a no at the edge of each rule. An engine missing one rule fails exactly that one |
| Real crashes | The process is killed at every write to disk. In a batch of three orders, it dies at 42 different points |
| Random histories | 200 histories of up to 40 steps each, with nonsense orders mixed in: nothing approved ever breaks a limit, the breaker or the balance |
| The books | Every order and every run is added up again in decimals. If a cent is missing, the run says so |
| The demo | It runs a copy of the engine in JavaScript. Over 100 histories of restarts, both have to make the same decisions and end with the same cents and the same seal |
| The tests themselves | At least 85% of the bugs planted on purpose in each component have to be caught |

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt -r requirements-live.txt && pip install -e .
python run_demo.py --crash --steps 80    # the market crashes and the breaker trips
```

## What it is not

- **It has no LLM yet.** The strategy is deterministic, and that is what the tests exercise.
- **It is not an investment product.** I studied two strategies to earn money and rejected both: the evidence was not enough.
- **It simulates by default.** Trading with real money exists behind explicit flags, all of them off.
- **The limits live in the code.** With real funds, the wallet itself would have to enforce them.
- **The log doesn’t notice everything.** If someone cuts off the last entries, or deletes the whole file, the chain alone can’t tell.

The policy engine became a library of its own, [Tollgate](https://github.com/christianescamilla15-cell/agentguard). The rest is
detail for anyone who wants to read the code.

## How it fits together

```mermaid
flowchart TD
    S["Strategy<br/>can be wrong"] -->|proposes an order| P["Policy engine<br/>eight rules, trusts nobody"]
    P -->|approved| X["Executor<br/>simulated by default"]
    P -->|denied| A[("Decision log<br/>HMAC chain")]
    X --> W["Wallet<br/>never negative"]
    X -.-> A
    P -.-> J[("Write-ahead log + checkpoint<br/>survives kill -9")]
```

The eight rules, in order: kill switch, drawdown breaker, bad or stale data, allowed symbols, limit per order, orders per time
window, spending per time window, and solvency. The breaker stops new orders; it doesn’t undo a loss on a position already held.

C4 diagrams in [`docs/arquitectura/`](docs/arquitectura/README.md) and decisions in [`docs/adr/`](docs/adr/) (in Spanish).

| File | What it does |
|---|---|
| [`policy.py`](treasuryforge/policy.py) | The eight rules and the state of the breaker |
| [`agent.py`](treasuryforge/agent.py) | The strategy: a deterministic mean-reversion baseline |
| [`orders.py`](treasuryforge/orders.py) | Each order’s state machine, so a retry never places it twice |
| [`executor.py`](treasuryforge/executor.py) | Fills what was approved. The only piece to swap in order to leave the simulator |
| [`wallet.py`](treasuryforge/wallet.py) | Balances: never negative, never created out of nothing |
| [`journal.py`](treasuryforge/journal.py) · [`audit.py`](treasuryforge/audit.py) | The write-ahead log with its checkpoint, and the chained decision log |
| [`control_totals.py`](treasuryforge/control_totals.py) | Adds up every order and every run |
| [`backtest/`](treasuryforge/backtest) | Costs and the statistical gate that a strategy has to clear |
| [`demo/`](demo) | The page to try, with its copy of the engine. No dependencies and no build step |

## Run it

```bash
python run_demo.py --steps 120                   # normal market
python run_demo.py --crash --ledger              # prints every decision
make ci                                          # lint, types, security, tests with coverage
bash scripts/mutation.sh policy orders           # plants bugs in two components (Linux)
pip install -r api/requirements-dev.txt && python api/main.py   # the engine over HTTP, on http://127.0.0.1:8000/docs
```

Deployment, rollback and troubleshooting are in [`RUNBOOK.md`](RUNBOOK.md) (in Spanish).

## Strategies I rejected

A strategy has to survive trading costs and a correction for how many variants were tried (Deflated Sharpe Ratio, purged
cross-validation). Time-series momentum came out negative after the correction, and pairs arbitrage broke when the market
changed. The trail is in [`ROADMAP.md`](ROADMAP.md) and [`RESEARCH_strategies.md`](RESEARCH_strategies.md).

## Security and license

[`SECURITY.md`](SECURITY.md): CodeQL, Semgrep, bandit, Trivy, pip-audit and gitleaks on every change, plus an SBOM. No test can
reach the network. [MIT](LICENSE) license.
