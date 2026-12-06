"""Binance public OHLCV fetcher via CCXT — range fetch + gap detection."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Tuple
import logging

import pandas as pd

from exchange import BinanceClient
from data.timeframes import tf_to_minutes  # re-export: keep `from data.fetcher import tf_to_minutes` working

log = logging.getLogger("efloud.data.fetcher")


@dataclass
class FetchResult:
    df: pd.DataFrame
    gaps: List[Tuple[int, int]] = field(default_factory=list)  # (start_ms, end_ms) of missing windows


class OHLCVFetcher:
    """Public Binance OHLCV via CCXT (no auth)."""

    # Every TF the profiles use (data/timeframes.PROFILES) + 1d; 8h/12h are the long/mid HTF/MTF.
    tf_minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "8h": 480, "12h": 720, "1d": 1440}

    def __init__(self):
        # Public klines need no auth. CCXT only validates creds on private endpoints.
        self.client = BinanceClient(api_key="", api_secret="", testnet=False, market_type="futures")

    def fetch_ohlcv_range(self, symbol: str, tf: str, start_ms: int, end_ms: int,
                            limit: int = 1500, max_gap_pct: float = 1.0) -> FetchResult:
        """Fetch the CLOSED bars with start_ms <= open and open + tf <= end_ms.

        Returns df + gap list; raises ValueError if total gap exceeds max_gap_pct.
        The still-forming candle (open + tf > end_ms, e.g. end_ms = now) and any
        overshoot past end_ms are dropped, so they can never reach the cache
        (audit 2026-12-05 L8/LA-8). Each detected gap is re-requested once
        before it is reported.
        """
        if tf not in self.tf_minutes:
            raise ValueError(f"Unsupported tf: {tf!r}")
        tf_ms = self.tf_minutes[tf] * 60 * 1000
        bars = self._fetch_closed(symbol, tf, tf_ms, start_ms, end_ms, limit)
        expected, gaps = self._find_gaps(bars, tf_ms, start_ms, end_ms)
        if gaps:  # one refill pass: a transient short page must not become a gap
            for gap_start, gap_end in gaps:
                bars.update(self._fetch_closed(symbol, tf, tf_ms, gap_start, gap_end, limit))
            expected, gaps = self._find_gaps(bars, tf_ms, start_ms, end_ms)
            if gaps:
                log.info("ohlcv gaps %s %s: %d windows %s", symbol, tf, len(gaps), gaps[:5])

        # Build df (dict keyed by open ts = dedupe; sorted)
        sorted_bars = [bars[t] for t in sorted(bars)]
        df = pd.DataFrame(sorted_bars, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df.set_index("timestamp", inplace=True)
        for c in ["open", "high", "low", "close", "volume"]:
            df[c] = df[c].astype(float)

        # max_gap_pct refusal (per spec §6.6), relative to the expected closed bars
        total_gap_ms = sum(end - start for start, end in gaps)
        period_ms = expected * tf_ms
        gap_pct = (total_gap_ms / period_ms * 100) if period_ms else 0
        if gap_pct > max_gap_pct:
            raise ValueError(
                f"Fetch incomplete: {gap_pct:.2f}% gap exceeds max {max_gap_pct}% "
                f"({len(gaps)} gap windows)"
            )

        return FetchResult(df=df, gaps=gaps)

    def _fetch_closed(self, symbol: str, tf: str, tf_ms: int, start_ms: int, end_ms: int,
                      limit: int) -> dict:
        """Paginate klines from start_ms; keep only closed bars inside [start_ms, end_ms)."""
        out: dict = {}
        cursor = start_ms
        while cursor < end_ms:
            batch = self.client.exchange.fetch_ohlcv(symbol, tf, since=cursor, limit=limit)
            if not batch:
                break
            for bar in batch:
                if bar[0] >= start_ms and bar[0] + tf_ms <= end_ms:
                    out[bar[0]] = bar
            last_ts = batch[-1][0]
            if last_ts <= cursor:
                break  # safety: no progress
            cursor = last_ts + tf_ms
        return out

    @staticmethod
    def _find_gaps(bars: dict, tf_ms: int, start_ms: int, end_ms: int) -> Tuple[int, List[Tuple[int, int]]]:
        """(expected closed-bar count, missing windows [(first_missing_open, next_expected_open))).

        Expected opens lie on the exchange's bar grid: the phase is taken from the
        returned bars (Binance opens are epoch-aligned for <=1d), so an unaligned
        start_ms (prefetch uses now - N days) no longer makes every bar "missing".
        """
        phase = (min(bars) if bars else start_ms) % tf_ms
        first = start_ms + (phase - start_ms) % tf_ms  # first grid open >= start_ms
        expected = range(first, end_ms - tf_ms + 1, tf_ms)
        gaps: list = []
        gap_start = None
        for ts in expected:
            if ts not in bars:
                if gap_start is None:
                    gap_start = ts
            elif gap_start is not None:
                gaps.append((gap_start, ts))
                gap_start = None
        if gap_start is not None:
            gaps.append((gap_start, expected[-1] + tf_ms))
        return len(expected), gaps

    # TODO(Phase 3): Add unit test for fetch_funding_rates once engine consumes funding data.
    def fetch_funding_rates(self, symbol: str, start_ms: int, end_ms: int) -> pd.DataFrame:
        """Fetch funding rate history (8h cadence)."""
        all_rows: list = []
        cursor = start_ms
        while cursor < end_ms:
            batch = self.client.exchange.fetch_funding_rate_history(symbol, since=cursor, limit=1000)
            if not batch:
                break
            all_rows.extend(batch)
            last_ts = batch[-1].get("timestamp", cursor)
            if last_ts <= cursor:
                break
            cursor = last_ts + 1
        rows = [{"ts": r["timestamp"], "funding_rate": r["fundingRate"]} for r in all_rows]
        df = pd.DataFrame(rows)
        if not df.empty:
            df["ts"] = pd.to_datetime(df["ts"], unit="ms")
            df.set_index("ts", inplace=True)
            df = df[~df.index.duplicated()].sort_index()
        return df
