"""Child process for the WAL crash matrix: runs a scripted scenario (fills, rate-limit
denials, then a crash that trips the breaker) and SIGKILLs ITSELF at its k-th durable write
— WAL append, checkpoint or audit record. Mode "before" dies before the write; "halfway"
leaves what a kill mid-write leaves (a torn WAL/audit line, a checkpoint .tmp never renamed).
k = 0 never dies and prints the number of durable writes of a clean run.

    python _crash_wal_child.py <dir> <k> <before|halfway>
"""

import os
import signal
import sys
import tempfile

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
)

SYMBOL = "TOKEN"
PRICES = [100.0] * 5 + [97, 103, 96, 104, 95, 105, 94, 106] + [100 * 0.9 ** i for i in range(1, 9)]
CONFIG = PolicyConfig(allowed_symbols=frozenset({SYMBOL}), max_notional_per_tx=500.0,
                      max_tx_per_window=3, window_steps=4, max_drawdown_pct=0.15, fee_rate=0.001,
                      max_notional_per_window=900.0)
AUDIT_KEY = b"crash-matrix-key"


class _Steps:
    def __init__(self, kill_at: int, halfway: bool) -> None:
        self.kill_at, self.halfway, self.n = kill_at, halfway, 0

    def step(self, leave_partial) -> None:
        self.n += 1
        if self.n == self.kill_at:
            if self.halfway:
                leave_partial()
            os.kill(os.getpid(), signal.SIGKILL)


def _torn(path: str):
    def write() -> None:
        with open(path, "a", encoding="utf-8") as f:
            f.write('{"kind":"fill","torn')
            f.flush()
            os.fsync(f.fileno())
    return write


class KillingJournal(Journal):
    def __init__(self, directory: str, steps: _Steps) -> None:
        self.steps = steps
        super().__init__(directory)

    def append_event(self, event: dict) -> int:
        self.steps.step(_torn(self.ledger_path))
        return super().append_event(event)

    def checkpoint(self, state: dict) -> None:
        def tmp_never_renamed() -> None:
            fd, _ = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write('{"policy": {"tripp')
        self.steps.step(tmp_never_renamed)
        super().checkpoint(state)


class KillingAudit(AuditLog):
    def __init__(self, path: str, steps: _Steps) -> None:
        self.steps = steps
        super().__init__(path, AUDIT_KEY)

    def record(self, entry: dict) -> str:
        self.steps.step(_torn(self.path))
        return super().record(entry)


def main() -> None:
    directory, kill_at, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    steps = _Steps(kill_at, mode == "halfway")
    runner = Runner(
        market=MarketSimulator(symbol=SYMBOL, prices=PRICES),
        agent=MeanReversionAgent(symbol=SYMBOL, window=5, threshold=0.02, trade_base=1.0),
        policy=PolicyEngine(CONFIG), executor=SimExecutor(),
        wallet=SimWallet(quote=1000.0, positions={SYMBOL: 5.0}),
        journal=KillingJournal(os.path.join(directory, "wal"), steps),
        audit=KillingAudit(os.path.join(directory, "audit.jsonl"), steps),
    )
    report = runner.run(len(PRICES))
    print(steps.n, len(report.fills), report.breaker_tripped, len(report.discrepancies))


if __name__ == "__main__":
    main()
