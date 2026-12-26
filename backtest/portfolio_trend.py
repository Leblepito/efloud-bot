"""Portfolio-level time-series trend on daily bars (offline research, Dilim 2).

All frames are indexed by UTC day (rows) and symbol (columns). Row ``t`` of
``open_`` is the first price of day t; ``close`` its last. Weights decided on
the close of day t are held from the open of t+1, so nothing looks ahead.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

LOOKBACKS = (20, 60, 120)
VOL_DAYS = 60
TARGET_VOL = 0.20
MAX_GROSS = 2.0
UNIVERSE_SIZE = 30
MIN_SYMBOLS = 20
MIN_HISTORY = 121
COST_PER_LEG = 0.0012          # 0.07 % commission + 0.05 % slippage
UNKNOWN_FUNDING_PER_DAY = 0.0003     # 0.01 % per 8h, paid by longs and shorts
YEAR = 365


@dataclass(frozen=True)
class Result:
    net: pd.Series             # daily NET return on equity
    by_symbol: pd.DataFrame    # the same return split by symbol
    weights: pd.DataFrame      # weights held during each day


def universe(close: pd.DataFrame, quote_volume: pd.DataFrame) -> pd.DataFrame:
    """Boolean eligibility per day, fixed on the first day of each month from data
    up to the day before: top 30 by 30-day median volume with a full history."""
    ready = close.notna().rolling(MIN_HISTORY).sum().eq(MIN_HISTORY)
    volume = quote_volume.rolling(30).median().where(ready)
    top = (volume.rank(axis=1, ascending=False, method="first") <= UNIVERSE_SIZE).shift(1)
    first = ~close.index.to_period("M").duplicated()
    picked = top.astype(float).where(pd.Series(first, close.index), axis=0).ffill()
    return picked.fillna(0.0).astype(bool)


def target_weights(close: pd.DataFrame, eligible: pd.DataFrame) -> pd.DataFrame:
    """Weights decided on each Sunday close; other days repeat the last decision."""
    ret = close.pct_change(fill_method=None)
    signal = sum(np.sign(close / close.shift(n) - 1) for n in LOOKBACKS) / len(LOOKBACKS)
    out = pd.DataFrame(np.nan, close.index, close.columns)
    for day in close.index[close.index.dayofweek == 6]:
        past = ret.loc[:day].tail(VOL_DAYS)
        # membership of the NEXT day, already fixed from data up to `day`
        nxt = day + pd.Timedelta(days=1)
        row = eligible.loc[nxt] if nxt in eligible.index else eligible.loc[day]
        ok = row & signal.loc[day].notna() & past.notna().all() & (past.std() > 0)
        names = ok.index[ok]
        w = pd.Series(0.0, close.columns)
        if len(names) >= MIN_SYMBOLS:
            raw = signal.loc[day, names] / past[names].std()
            vol = float((past[names] @ raw).std()) * np.sqrt(YEAR)
            if vol > 0:
                raw = raw * TARGET_VOL / vol
                w[names] = raw * min(1.0, MAX_GROSS / raw.abs().sum())
        out.loc[day] = w
    return out.ffill().fillna(0.0)


def simulate(open_: pd.DataFrame, close: pd.DataFrame, quote_volume: pd.DataFrame,
             funding: pd.DataFrame, cost_per_leg: float = COST_PER_LEG) -> Result:
    """Daily NET returns. ``funding`` is the sum of the day's funding rates (a
    long pays a positive rate; NaN = unknown, a cost for both sides). Trades at the open; a symbol whose data ends is
    closed at its last close, with cost."""
    held = target_weights(close, universe(close, quote_volume)).shift(1).fillna(0.0)
    alive = open_.notna() & close.notna()
    held = held.where(alive, 0.0)
    prev = close.shift(1)
    gap = (open_ / prev - 1).fillna(0.0)
    intraday = (close / open_ - 1).fillna(0.0)
    # weights drift with prices during the day; going back to target is a trade too
    grown = held * (1 + intraday)
    equity = 1 + (held * intraday).sum(axis=1)
    before = grown.div(equity, axis=0).shift(1).fillna(0.0)
    cost = (held - before).abs() * cost_per_leg
    rate = funding.reindex_like(held)
    paid = (held * rate).where(rate.notna(), held.abs() * UNKNOWN_FUNDING_PER_DAY)
    by_symbol = before * gap + held * intraday - cost - paid
    return Result(by_symbol.sum(axis=1), by_symbol, held)


def sharpe(net: pd.Series) -> float:
    return float(net.mean() / net.std() * np.sqrt(YEAR))


def block_bootstrap_lb(net: pd.Series, level: float = 0.05, block: int = 28,
                       samples: int = 10_000, seed: int = 20261224) -> float:
    """Lower ``level`` quantile of the mean daily return, circular 28-day blocks."""
    x, n = net.to_numpy(), len(net)
    csum = np.concatenate([[0.0], np.cumsum(np.concatenate([x, x[:block]]))])
    starts = np.random.default_rng(seed).integers(0, n, size=(samples, n // block))
    return float(np.quantile((csum[starts + block] - csum[starts]).mean(axis=1) / block, level))
