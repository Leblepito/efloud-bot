"""Delta-neutral funding carry: spot long + perpetual short (offline research).

Spec: docs/research/2026-12-27-funding-carry-spec.md. Frames are indexed by UTC day
and perpetual symbol. Decisions use a day's close and are traded at the next open.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from backtest.portfolio_trend import UNKNOWN_FUNDING_PER_DAY, YEAR

NOTIONAL = 2 / 3               # share of a pair's capital in spot; the rest is margin
MARGIN_BAND = (1 / 6, 1 / 2)   # rebalance when margin / pair value leaves this band
MAINTENANCE = 0.02
MAX_BASIS = 0.05
ENTER, LEAVE = 0.10, 0.03      # funding per year


@dataclass(frozen=True)
class Costs:
    spot: float = 0.0015       # per leg: commission + slippage
    perp: float = 0.0012


@dataclass
class Pair:
    spot: float                # value of the coins
    short: float               # notional of the short
    margin: float              # futures cash including unrealised PnL

    @property
    def value(self) -> float:
        return self.spot + self.margin


@dataclass(frozen=True)
class Result:
    net: pd.Series
    equity: pd.Series
    pairs: pd.Series           # open pairs at the end of each day
    turnover: float
    liquidations: int


def align_spot(spot: dict, perps) -> dict:
    """Spot panel under the perpetual names; 1000X contracts are 1000 coins."""
    def column(d, name):
        if name in d.columns:
            return d[name]
        if name.startswith("1000") and name[4:] in d.columns:
            return d[name[4:]] * 1000
        return pd.Series(np.nan, d.index)
    return {f: pd.DataFrame({n: column(d, n) for n in perps}) for f, d in spot.items()}


def annual_funding(funding: pd.DataFrame, days: int) -> pd.DataFrame:
    return funding.rolling(days).mean() * YEAR


def simulate(spot: dict, perp: dict, score: pd.DataFrame, members: pd.DataFrame, *, slots: int,
             costs: Costs = Costs(), enter: float = ENTER, leave: float = LEAVE) -> Result:
    index, names = perp["close"].index, list(perp["close"].columns)
    so, sc = (spot[k].reindex(index).to_numpy(float) for k in ("open", "close"))
    po, ph, pc, fund = (perp[k].to_numpy(float) for k in ("open", "high", "close", "funding"))
    want, inside = score.to_numpy(float), members.to_numpy(bool)
    cash, book = 1.0, {}
    exits, refill, entries = set(), set(), []
    equity, count, turnover, liquidations = [], [], 0.0, 0

    def fee(a: float, b: float) -> float:
        nonlocal turnover
        turnover += abs(a) + abs(b)
        return abs(a) * costs.spot + abs(b) * costs.perp

    for t in range(len(index)):
        live = ~np.isnan(so[t]) & ~np.isnan(sc[t]) & ~np.isnan(po[t]) & ~np.isnan(pc[t])
        for i in list(book):
            p = book[i]
            if not live[i]:                              # valued at the last close
                cash += p.value - fee(p.spot, p.short)
                del book[i]
                continue
            up = po[t, i] / pc[t - 1, i] - 1
            p.spot *= so[t, i] / sc[t - 1, i]
            p.margin -= p.short * up
            p.short *= 1 + up
            if i in exits:
                cash += p.value - fee(p.spot, p.short)
                del book[i]
            elif i in refill:
                goal = NOTIONAL * p.value
                paid = fee(goal - p.spot, goal - p.short)
                p.margin = p.value - goal - paid
                p.spot = p.short = goal
        total = cash + sum(p.value for p in book.values())
        for i in entries:
            size = min(total / slots, cash)
            if live[i] and size > 1e-9 and len(book) < slots:
                n = NOTIONAL * size
                book[i] = Pair(n, n, size - n - fee(n, n))
                cash -= size
        for i in list(book):
            p = book[i]
            p.spot *= sc[t, i] / so[t, i]
            spike = ph[t, i] / po[t, i]
            if p.margin - p.short * (spike - 1) < MAINTENANCE * p.short * spike:
                liquidations += 1
                cash += p.spot - fee(p.spot, 0.0)        # the margin is lost
                del book[i]
                continue
            rate = fund[t, i]
            p.margin += p.short * (-UNKNOWN_FUNDING_PER_DAY if np.isnan(rate) else rate)
            up = pc[t, i] / po[t, i] - 1
            p.margin -= p.short * up
            p.short *= 1 + up
        equity.append(cash + sum(p.value for p in book.values()))
        count.append(len(book))
        exits = {i for i in book if want[t, i] < leave or not inside[t, i]}
        refill = {i for i, p in book.items()
                  if not MARGIN_BAND[0] <= p.margin / p.value <= MARGIN_BAND[1]}
        with np.errstate(invalid="ignore"):
            ok = live & inside[t] & (want[t] > enter) & (np.abs(sc[t] / pc[t] - 1) < MAX_BASIS)
        new = sorted((i for i in np.flatnonzero(ok) if i not in book), key=lambda i: (-want[t, i], names[i]))
        entries = new[:slots - len(book) + len(exits)]
    curve = pd.Series(equity, index)
    net = curve / curve.shift(1).fillna(1.0) - 1
    return Result(net, curve, pd.Series(count, index), turnover, liquidations)
