"""Coinbase Exchange spot fetcher for the moonshot test -- where Christian actually traded.

More curated and less survivorship-biased than Gate/MEXC (Coinbase delists slowly), so a
cleaner honest test, though 100x moves are rarer on a curated venue. Candle field order
(Coinbase): [time, low, high, open, close, volume]. Cached (key: _bar_cache.py). Read-only research.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

import _bar_cache
from _bar_cache import Bar

CACHE = Path("data/coinbase")
API = "https://api.exchange.coinbase.com"


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "tf/0.1"})
    with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310  # nosemgrep: dynamic-urllib-use-detected
        return json.loads(r.read().decode())


def usd_products() -> list[str]:
    """Online USD/USDT/USDC-quoted product ids (the tradeable universe)."""
    prods = _get(f"{API}/products")
    return [p["id"] for p in prods
            if p.get("quote_currency") in ("USD", "USDT", "USDC")
            and p.get("status") == "online" and not p.get("trading_disabled")]


def recent_1h(product: str, n: int = 8) -> list[Bar]:
    """The last n 1h candles (o,h,l,c), uncached -- for the live detector / resolver."""
    try:
        raw = _get(f"{API}/products/{product}/candles?granularity=3600")
    except Exception:
        return []
    out: list[Bar] = []
    for c in sorted(raw, key=lambda x: x[0])[-n:]:
        # [time, low, high, open, close, volume]
        out.append((float(c[3]), float(c[2]), float(c[1]), float(c[4])))
    return out


def path_since(product: str, since_ts: int) -> list[Bar]:
    """1h candles from `since_ts` to now (o,h,l,c), for resolving an ignition's outcome."""
    import time as _t
    raw: list[list] = []
    end = int(_t.time())
    try:
        while end > since_ts:
            start = max(since_ts, end - 300 * 3600)
            chunk = _get(f"{API}/products/{product}/candles?granularity=3600&start={start}&end={end}")
            if not chunk:
                break
            raw.extend(chunk)
            oldest = min(int(c[0]) for c in chunk)
            if oldest >= end:
                break
            end = oldest - 3600
            _t.sleep(0.18)
    except Exception:
        return []
    out: list[Bar] = []
    seen = set()
    for c in sorted(raw, key=lambda x: x[0]):
        if c[0] in seen or int(c[0]) < since_ts:
            continue
        seen.add(c[0])
        out.append((float(c[3]), float(c[2]), float(c[1]), float(c[4])))
    return out


def bars_from_candles(raw: list) -> list[Bar]:
    """Coinbase candles [time, low, high, open, close, volume] -> (o, h, l, c), by time, one per ts."""
    bars: list[Bar] = []
    seen = set()
    for c in sorted(raw, key=lambda x: x[0]):
        if c[0] in seen:
            continue
        seen.add(c[0])
        bars.append((float(c[3]), float(c[2]), float(c[1]), float(c[4])))
    return bars


def klines_1h(product: str, days: int, now: float | None = None) -> list[Bar]:
    """`days` of 1h candles (o,h,l,c) ending now, paged backward (max ~300/call) and cached."""
    now = time.time() if now is None else now
    path = _bar_cache.path_for(CACHE, product, days, bars_from_candles, now)
    cached = _bar_cache.read(path)
    if cached is not None:
        return cached
    floor = int(now) - days * 86400
    raw: list[list] = []
    end = int(now)
    try:
        while end > floor:
            start = max(floor, end - 300 * 3600)
            url = f"{API}/products/{product}/candles?granularity=3600&start={start}&end={end}"
            chunk = _get(url)
            if not chunk:
                break
            raw.extend(chunk)
            oldest = min(int(c[0]) for c in chunk)
            if oldest >= end:
                break
            end = oldest - 3600
            time.sleep(0.18)                             # polite to the public endpoint
    except Exception as e:
        print(f"  ! {product}: {type(e).__name__}", file=sys.stderr)
        return []                                        # never cached: a blip is not "no data"
    bars = bars_from_candles(raw)
    _bar_cache.write(path, bars)
    return bars

