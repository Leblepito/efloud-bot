"""Binance public OHLCV fetcher via CCXT — range fetch + gap detection."""
from unittest.mock import MagicMock
import pytest

from data.fetcher import OHLCVFetcher, FetchResult


@pytest.fixture
def fetcher():
    """Fetcher with mocked CCXT client to avoid real network."""
    f = OHLCVFetcher.__new__(OHLCVFetcher)
    f.client = MagicMock()
    f.client.exchange = MagicMock()
    f.tf_minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
    return f


def test_fetch_complete_range_no_gaps(fetcher):
    # Mock CCXT returning 100 contiguous bars
    bars = [[1700000000000 + i * 900_000, 100, 101, 99, 100.5, 1.0] for i in range(100)]
    fetcher.client.exchange.fetch_ohlcv.return_value = bars

    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m",
                                          start_ms=1700000000000,
                                          end_ms=1700000000000 + 100 * 900_000)
    assert isinstance(result, FetchResult)
    assert len(result.df) == 100
    assert result.gaps == []


def test_fetch_with_gap_returns_gap_list(fetcher):
    # 50 bars, then a 30min gap (2 bars), then 48 more = 98 actual of 100 expected
    bars_1 = [[1700000000000 + i * 900_000, 100, 101, 99, 100, 1.0] for i in range(50)]
    bars_2 = [[1700000000000 + (52 + i) * 900_000, 100, 101, 99, 100, 1.0] for i in range(48)]
    fetcher.client.exchange.fetch_ohlcv.return_value = bars_1 + bars_2

    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m",
                                          start_ms=1700000000000,
                                          end_ms=1700000000000 + 100 * 900_000,
                                          max_gap_pct=10.0)  # allow the deliberate 2% gap
    assert len(result.df) == 98
    assert len(result.gaps) >= 1
    gap_start, gap_end = result.gaps[0]
    assert gap_end - gap_start == 30 * 60 * 1000  # 30 min gap


def test_fetch_refuses_excessive_gaps(fetcher):
    # Mock: only 50 of 100 expected bars (50% gap)
    bars = [[1700000000000 + i * 900_000, 100, 101, 99, 100, 1.0] for i in range(50)]
    fetcher.client.exchange.fetch_ohlcv.return_value = bars
    with pytest.raises(ValueError, match="exceeds max"):
        fetcher.fetch_ohlcv_range("BTC/USDT", "15m",
                                     start_ms=1700000000000,
                                     end_ms=1700000000000 + 100 * 900_000,
                                     max_gap_pct=1.0)


# ── L8 / LA-8 (backtest correctness audit 2026-12-05) ────────────────────────
# Binance klines: open times sit on the TF grid (epoch multiples for <=1d);
# `since` returns bars with open >= since, INCLUDING the still-forming candle.
TF15 = 900_000
GRID0 = 1_735_689_600_000  # 2025-01-01 00:00 UTC, on the 15m grid


def _binance_like(bar_opens, now_ms, missing=()):
    """Fake fetch_ohlcv honouring `since`/`limit` like Binance (no network)."""
    def fetch_ohlcv(symbol, tf, since=None, limit=1500):
        return [[t, 100, 101, 99, 100.5, 1.0] for t in bar_opens
                if t >= since and t <= now_ms and t not in missing][:limit]
    return fetch_ohlcv


def test_forming_last_candle_is_dropped(fetcher):
    now_ms = GRID0 + 192 * TF15 + 7 * 60_000 + 123  # mid-candle
    start_ms = now_ms - 2 * 86_400_000              # prefetch style: unaligned
    opens = list(range((start_ms // TF15) * TF15, now_ms + 1, TF15))
    fetcher.client.exchange.fetch_ohlcv.side_effect = _binance_like(opens, now_ms)

    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m", start_ms, now_ms)

    last_open = int(result.df.index[-1].value // 1_000_000)
    assert last_open + TF15 <= now_ms, "still-forming candle must not be returned/cached"
    assert result.gaps == []


def test_single_missing_bar_unaligned_start_is_one_tf_gap(fetcher):
    now_ms = GRID0 + 192 * TF15 + 7 * 60_000 + 123
    start_ms = now_ms - 2 * 86_400_000
    opens = list(range((start_ms // TF15) * TF15, now_ms + 1, TF15))
    hole = opens[50]
    fetcher.client.exchange.fetch_ohlcv.side_effect = _binance_like(opens, now_ms, {hole})

    # one missing bar of ~192 is ~0.5% -> must NOT be refused as a 100% gap
    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m", start_ms, now_ms, max_gap_pct=5.0)

    assert result.gaps == [(hole, hole + TF15)]


def test_single_missing_bar_aligned_start_is_reported(fetcher):
    # The forming candle used to make the bar count up for the hole -> gaps == [].
    start_ms = GRID0
    now_ms = GRID0 + 100 * TF15 + 5 * 60_000  # bar 100 is forming
    opens = list(range(start_ms, now_ms + 1, TF15))
    hole = opens[40]
    fetcher.client.exchange.fetch_ohlcv.side_effect = _binance_like(opens, now_ms, {hole})

    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m", start_ms, now_ms, max_gap_pct=5.0)

    assert result.gaps == [(hole, hole + TF15)]
    assert len(result.df) == 99


def test_bars_past_end_ms_are_dropped(fetcher):
    # A historical window: the last batch overshoots end_ms; those bars are
    # outside the range and must not be returned/cached.
    start_ms = GRID0
    end_ms = GRID0 + 10 * TF15
    opens = list(range(start_ms, start_ms + 30 * TF15, TF15))
    fetcher.client.exchange.fetch_ohlcv.side_effect = _binance_like(opens, opens[-1])

    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m", start_ms, end_ms)

    assert len(result.df) == 10
    assert int(result.df.index[-1].value // 1_000_000) == end_ms - TF15
    assert result.gaps == []


def test_gap_is_refilled_when_exchange_returns_it_on_retry(fetcher):
    # First pass skips a bar (transient); the gap is re-requested once and,
    # when the exchange now returns it, no gap is reported.
    start_ms = GRID0
    end_ms = GRID0 + 20 * TF15
    opens = list(range(start_ms, end_ms, TF15))
    hole = opens[7]
    full = _binance_like(opens, end_ms)
    holed = _binance_like(opens, end_ms, {hole})
    calls = []

    def flaky(symbol, tf, since=None, limit=1500):
        calls.append(since)
        return holed(symbol, tf, since, limit) if len(calls) == 1 else full(symbol, tf, since, limit)

    fetcher.client.exchange.fetch_ohlcv.side_effect = flaky

    result = fetcher.fetch_ohlcv_range("BTC/USDT", "15m", start_ms, end_ms)

    assert hole in calls, "the gap window must be re-requested"
    assert result.gaps == []
    assert len(result.df) == 20
