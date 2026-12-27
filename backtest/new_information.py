"""Signals from listings, order flow and open interest (offline research).

Spec: docs/research/2026-12-27-new-information-spec.md. Weights and scores follow
the conventions of backtest/strategy_ladder.py: decided on a day's close, traded
at the next open.
"""
from __future__ import annotations

import pandas as pd

from backtest import portfolio_trend as pt
from backtest.strategy_ladder import rank_score

SLOT = 1 / 20


def listing_weights(close: pd.DataFrame, hold: int, archive_start: str, known=(),
                    hedge: str = "BTCUSDT", last_listing: str | None = None) -> pd.DataFrame:
    """Short each new contract for ``hold`` days from its third daily open."""
    first = close.apply(pd.Series.first_valid_index)
    month_end = pd.Timestamp(archive_start) + pd.offsets.MonthEnd(1)
    w = pd.DataFrame(0.0, close.index, close.columns)
    for name, day in first.dropna().items():
        if name == hedge or name in known or day <= month_end:
            continue
        if last_listing is not None and day > pd.Timestamp(last_listing):
            continue
        decide = day + pd.Timedelta(days=1)
        w.loc[decide:decide + pd.Timedelta(days=hold - 1), name] = -SLOT
    w = w.where(close.notna(), 0.0)
    w[hedge] = -w.drop(columns=hedge).sum(axis=1)
    gross = w.abs().sum(axis=1)
    return w.mul((pt.MAX_GROSS / gross.where(gross > pt.MAX_GROSS)).fillna(1.0), axis=0)


def taker_score(taker_buy: pd.DataFrame, volume: pd.DataFrame, members: pd.DataFrame) -> pd.DataFrame:
    return rank_score(taker_buy.rolling(7).sum() / volume.rolling(7).sum(), members)


def weekly_growth(x: pd.DataFrame) -> pd.DataFrame:
    """Change against the reading exactly seven days earlier."""
    before = x.reindex(x.index - pd.Timedelta(days=7)).set_axis(x.index)
    return x / before - 1


def weekly_score(x: pd.DataFrame, members: pd.DataFrame) -> pd.DataFrame:
    return rank_score(x.reindex(index=members.index, columns=members.columns), members)


def without_best(by_symbol: pd.DataFrame) -> float:
    """Total return left without the best 2 coins and then the best month."""
    rest = by_symbol.drop(columns=by_symbol.sum().nlargest(2).index).sum(axis=1)
    monthly = rest.groupby(rest.index.to_period("M")).sum()
    return float(monthly.sum() - monthly.max())
