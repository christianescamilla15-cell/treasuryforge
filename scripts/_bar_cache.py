"""Disk cache of TRANSFORMED candle bars for the research scripts, keyed so it never serves stale data.

_gate.py and _coinbase.py cache the (open, high, low, close) bars they already re-ordered from
each venue's field layout. Until 2026-11-24 the file name was "<market>-1h-<days>d.csv":
  * no fingerprint of the code that re-orders the fields — fix a mapping bug and the old, wrong
    bars keep coming back from disk (the cache-key defect a production system hit);
  * no end of the window — "the last N days" fetched a week ago was served as today's;
  * a transient network error was written as an EMPTY file, i.e. "this market has no data", forever.
The key now carries the transform's source fingerprint and the UTC day the window ends, and a
failed fetch is never written. The fingerprint covers the transform function's own source.
"""

from __future__ import annotations

import csv
import hashlib
import inspect
import time
from collections.abc import Callable
from pathlib import Path

Bar = tuple[float, float, float, float]   # open, high, low, close


def fingerprint(transform: Callable) -> str:
    return hashlib.sha256(inspect.getsource(transform).encode("utf-8")).hexdigest()[:12]


def path_for(cache_dir: Path, market: str, days: int, transform: Callable, now: float) -> Path:
    day = time.strftime("%Y%m%d", time.gmtime(now))
    return cache_dir / f"{market}-1h-{days}d-{day}-{fingerprint(transform)}.csv"


def read(path: Path) -> list[Bar] | None:
    """The cached bars, or None on a miss (an empty file is a real 'no candles in that window')."""
    if not path.exists():
        return None
    with path.open(newline="") as f:
        return [(float(r[0]), float(r[1]), float(r[2]), float(r[3])) for r in csv.reader(f) if r]


def write(path: Path, bars: list[Bar]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        csv.writer(f).writerows(bars)
