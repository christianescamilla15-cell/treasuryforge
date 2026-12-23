"""The research scripts' candle caches never serve stale or poisoned data.

Reasons (defects found 2026-11-24, a cache-key lesson learned in production):
  * _gate.py and _coinbase.py cache bars ALREADY re-ordered from each venue's field layout under
    a key with no fingerprint of that code: a fixed mapping bug kept coming back from disk;
  * the key had the window length but not when it ended: last week's window was today's;
  * a network blip was cached as an empty file ("no data") forever — in _klines.py too, where a
    month whose dump is published later stayed empty.
Each venue's row below is its documented field order (module docstrings), not invented data.
"""

from __future__ import annotations

import io
import sys
import urllib.error
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import _bar_cache
import _coinbase
import _gate
import _klines

NOW = 1_764_000_000.0                       # 2025-11-24 UTC
NEXT_DAY = NOW + 86_400

# (module, market, one raw candle in the venue's documented order, the (o, h, l, c) it means)
VENUES = [
    (_gate, "BTC", [NOW - 3600, "5000", "101", "105", "99", "100", "50", "true"], (100.0, 105.0, 99.0, 101.0)),
    (_coinbase, "BTC-USD", [NOW - 3600, 99, 105, 100, 101, 7], (100.0, 105.0, 99.0, 101.0)),
]
IDS = ["gate", "coinbase"]


class _Venue:
    """Fake public endpoint: answers once with the given candles, counts calls, can fail."""

    def __init__(self, candles, fail: bool = False) -> None:
        self.candles, self.fail, self.calls = candles, fail, 0

    def __call__(self, url):
        self.calls += 1
        if self.fail:
            raise urllib.error.URLError("network blip")
        return self.candles if self.calls == 1 else []


@pytest.fixture
def venue(monkeypatch, tmp_path):
    def install(module, candles, fail=False):
        fake = _Venue(candles, fail)
        monkeypatch.setattr(module, "_get", fake)
        monkeypatch.setattr(module, "CACHE", tmp_path)
        monkeypatch.setattr(module.time, "sleep", lambda s: None)
        return fake
    return install


@pytest.mark.parametrize("module, market, row, bar", VENUES, ids=IDS)
def test_each_venue_row_maps_to_open_high_low_close(module, market, row, bar):
    assert module.bars_from_candles([row, row]) == [bar]          # and a repeated ts counts once


@pytest.mark.parametrize("module, market, row, bar", VENUES, ids=IDS)
def test_same_code_same_day_is_served_from_disk(venue, module, market, row, bar):
    fake = venue(module, [row])
    assert module.klines_1h(market, 2, now=NOW) == [bar]
    fetched = fake.calls
    assert module.klines_1h(market, 2, now=NOW + 60) == [bar]
    assert fake.calls == fetched >= 1                            # the second read came from disk


@pytest.mark.parametrize("module, market, row, bar", VENUES, ids=IDS)
def test_bars_cached_by_an_older_transform_are_never_served(venue, tmp_path, module, market, row, bar):
    def old_mapping(spans):            # stands in for the code before a field-order fix
        return [(1.0, 1.0, 1.0, 1.0)]

    stale = _bar_cache.path_for(tmp_path, market if module is _coinbase else f"{market}_USDT", 2,
                                old_mapping, NOW)
    _bar_cache.write(stale, old_mapping([row]))
    venue(module, [row])
    assert module.klines_1h(market, 2, now=NOW) == [bar]         # refetched with today's code
    assert _bar_cache.fingerprint(old_mapping) != _bar_cache.fingerprint(module.bars_from_candles)


@pytest.mark.parametrize("module, market, row, bar", VENUES, ids=IDS)
def test_a_window_ending_on_another_day_is_refetched(venue, module, market, row, bar):
    fake = venue(module, [row])
    module.klines_1h(market, 2, now=NOW)
    fake.calls, fake.candles = 0, [row]
    module.klines_1h(market, 2, now=NEXT_DAY)
    assert fake.calls >= 1


@pytest.mark.parametrize("module, market, row, bar", VENUES, ids=IDS)
def test_a_network_blip_is_not_cached_as_no_data(venue, tmp_path, module, market, row, bar):
    venue(module, [row], fail=True)
    assert module.klines_1h(market, 2, now=NOW) == []
    assert list(tmp_path.iterdir()) == []                        # nothing written
    venue(module, [row])
    assert module.klines_1h(market, 2, now=NOW) == [bar]         # the next run gets the data


def test_the_key_names_market_window_day_and_code():
    def transform(x):
        return x

    p = _bar_cache.path_for(Path("c"), "BTC_USDT", 30, transform, NOW)
    assert p.name == f"BTC_USDT-1h-30d-20251124-{_bar_cache.fingerprint(transform)}.csv"


# -- _klines: raw monthly dumps ---------------------------------------------------------
def _zip(csv_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BTCUSDT-1m-2025-10.csv", csv_text)
    return buf.getvalue()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_month_that_failed_to_download_is_retried_next_run(monkeypatch, tmp_path):
    monkeypatch.setattr(_klines, "CACHE", tmp_path)
    answers = [urllib.error.HTTPError("u", 404, "not yet published", None, None),
               _Resp(_zip("open_time,open,high,low,close\n1,100,105,99,101\n"))]

    def urlopen(req, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(_klines.urllib.request, "urlopen", urlopen)
    assert _klines.download("BTC", "2025-10") == []
    assert list(tmp_path.iterdir()) == []                        # the 404 was not cached
    assert _klines.download("BTC", "2025-10") == [(100.0, 105.0, 99.0, 101.0)]
    assert _klines.download("BTC", "2025-10") == [(100.0, 105.0, 99.0, 101.0)]   # now from disk
    assert answers == []
