"""Gate.io spot fetcher for the moonshot test -- the wild micro-cap universe (2000+ USDT
pairs) where 100x moves and rugs both live, unlike Binance's curated listings.

Candle field order (Gate v4 spot): [ts, quote_vol, close, high, low, open, base_vol, closed].
Cached locally (see _bar_cache.py for the key). SURVIVORSHIP: the API lists only LIVE pairs, so fully-delisted rugs are
absent -> any result here is OPTIMISTIC. Read-only research.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

import _bar_cache
from _bar_cache import Bar

CACHE = Path("data/gate")


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "tf/0.1"})
    with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310  # nosemgrep: dynamic-urllib-use-detected
        return json.loads(r.read().decode())


def universe_by_volume() -> list[tuple[str, float]]:
    """All live USDT spot pairs, (coin, approx 24h USD volume), one call. Sorted desc."""
    tickers = _get("https://api.gateio.ws/api/v4/spot/tickers")
    out = []
    for t in tickers:
        cp = t.get("currency_pair", "")
        if cp.endswith("_USDT"):
            try:
                vol = float(t.get("base_volume", 0.0)) * float(t.get("last", 0.0))
            except ValueError:
                continue
            out.append((cp[:-5], vol))
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def bars_from_candles(spans: list) -> list[Bar]:
    """Gate v4 candles [ts, quote_vol, close, high, low, open, ...] -> (o, h, l, c), one per ts."""
    bars: list[Bar] = []
    seen = set()
    for c in spans:
        if c[0] in seen:
            continue
        seen.add(c[0])
        bars.append((float(c[5]), float(c[3]), float(c[4]), float(c[2])))
    return bars


def klines_1h(coin: str, days: int, now: float | None = None) -> list[Bar]:
    """`days` of 1h candles (o,h,l,c) ending now, paginated and cached. Empty list on failure."""
    now = time.time() if now is None else now
    path = _bar_cache.path_for(CACHE, f"{coin}_USDT", days, bars_from_candles, now)
    cached = _bar_cache.read(path)
    if cached is not None:
        return cached
    spans, got = [], 0
    cursor = int(now) - days * 86400
    pair = f"{coin}_USDT"
    try:
        while cursor < int(now) and got < days * 24 + 50:
            url = (f"https://api.gateio.ws/api/v4/spot/candlesticks?currency_pair={pair}"
                   f"&interval=1h&from={cursor}&limit=1000")
            chunk = _get(url)
            if not chunk:
                break
            spans.extend(chunk)
            got += len(chunk)
            last_ts = int(chunk[-1][0])
            if last_ts <= cursor:
                break
            cursor = last_ts + 3600
            time.sleep(0.12)                              # polite to the public endpoint
    except Exception as e:
        print(f"  ! {coin}: {type(e).__name__}", file=sys.stderr)
        return []                                         # never cached: a blip is not "no data"
    bars = bars_from_candles(spans)
    _bar_cache.write(path, bars)
    return bars
