"""Strategy ladder: signals, exits and a daily portfolio engine (offline research).

Spec: docs/research/2026-12-27-strategy-ladder-spec.md. Frames are indexed by UTC
day (rows) and symbol (columns). A weight row is a decision taken on that day's
close and traded at the next open; an all-NaN row means "no decision".
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import pandas as pd

from backtest import portfolio_trend as pt

STOP_SLIP = 0.0010             # extra slippage when a stop is hit
SHARPE_STEP = 0.10             # smallest improvement that counts
HORIZON = 7                    # days in the label of the learned signals
MIN_TRAINING_DAYS = 60
WINDOWS = (5, 10, 20, 30, 60)
CROSS_SECTIONAL = ("S1", "S2", "S3", "S4")
SIGNALS = ("S0", *CROSS_SECTIONAL, "S5", "M1", "M2")


@dataclass(frozen=True)
class Result:
    net: pd.Series             # daily NET return on equity
    by_symbol: pd.DataFrame    # the same return split by symbol
    turnover: pd.Series        # traded notional / equity


# --- signals -----------------------------------------------------------------

def _members(eligible: pd.DataFrame) -> pd.DataFrame:
    """Universe of the next day, which is already fixed on the decision day."""
    return eligible.shift(-1).where(lambda x: x.notna(), eligible).astype(bool)


def rank_score(x: pd.DataFrame, members: pd.DataFrame) -> pd.DataFrame:
    """Rank inside the universe, scaled to [-1, 1]."""
    x = x.where(members)
    n = x.notna().sum(axis=1)
    return (2 * (x.rank(axis=1) - 1)).div((n - 1).where(n > 1), axis=0) - 1


def donchian(close: pd.DataFrame, enter: int = 55, leave: int = 20) -> pd.DataFrame:
    prev = close.shift(1)
    up, down = close > prev.rolling(enter).max(), close < prev.rolling(enter).min()
    out_long, out_short = close < prev.rolling(leave).min(), close > prev.rolling(leave).max()
    state, rows = np.zeros(close.shape[1]), []
    for u, d, ol, os_ in zip(up.to_numpy(), down.to_numpy(), out_long.to_numpy(), out_short.to_numpy()):
        state = np.where((state > 0) & ol | (state < 0) & os_, 0.0, state)
        state = np.where(u, 1.0, np.where(d, -1.0, state))
        rows.append(state)
    ready = prev.rolling(enter).max().notna()
    return pd.DataFrame(rows, close.index, close.columns).where(ready)


def features(m: dict) -> dict[str, pd.DataFrame]:
    """Daily features in the style of qlib's Alpha158, plus funding."""
    o, h, lo, c, v = (m[k] for k in ("open", "high", "low", "close", "quote_volume"))
    ret = c.pct_change(fill_method=None)
    f = {"KMID": c / o - 1, "KLEN": (h - lo) / o,
         "KUP": (h - np.maximum(o, c)) / o, "KLOW": (np.minimum(o, c) - lo) / o}
    for d in WINDOWS:
        top, low, std = h.rolling(d).max(), lo.rolling(d).min(), ret.rolling(d).std()
        f |= {f"ROC{d}": c.shift(d) / c, f"MA{d}": c.rolling(d).mean() / c, f"STD{d}": std,
              f"MAX{d}": top / c, f"MIN{d}": low / c, f"RSV{d}": (c - low) / (top - low),
              f"CNTP{d}": (ret > 0).where(ret.notna()).astype(float).rolling(d).mean(),
              f"SUMP{d}": ret.clip(lower=0).rolling(d).sum() / ret.abs().rolling(d).sum(),
              f"VMA{d}": v.rolling(d).mean() / v, f"VSTD{d}": v.rolling(d).std() / v,
              f"CORR{d}": ret.rolling(d).corr(np.log(v))}
    funding = m["funding"].fillna(0.0)
    return f | {f"FUND{d}": funding.rolling(d).mean() for d in (7, 30)}


def training_days(days: pd.DatetimeIndex, first_prediction: pd.Timestamp) -> pd.DatetimeIndex:
    """Days whose label is already known on the first prediction day."""
    return days[days <= first_prediction - pd.Timedelta(days=HORIZON)]


def _fit(name: str, x: np.ndarray, y: np.ndarray):
    if name == "M1":
        beta = np.linalg.solve(x.T @ x + 0.1 * len(x) * np.eye(x.shape[1]), x.T @ y)
        return lambda z: z @ beta
    import lightgbm as lgb
    params = {"objective": "l2", "learning_rate": 0.05, "num_leaves": 15, "min_data_in_leaf": 200,
              "bagging_fraction": 0.8, "bagging_freq": 1, "feature_fraction": 0.8, "lambda_l2": 10,
              "seed": 20261227, "deterministic": True, "force_row_wise": True, "num_threads": 4,
              "verbose": -1}
    model = lgb.train(params, lgb.Dataset(x, y), num_boost_round=200)
    return model.predict


def learned(name: str, m: dict, members: pd.DataFrame) -> pd.DataFrame:
    """Walk-forward model of the next week's cross-sectional rank, refit monthly."""
    close = m["close"]
    x = np.stack([rank_score(f, members).fillna(0.0).to_numpy() for f in features(m).values()], axis=2)
    label = rank_score(close.shift(-HORIZON) / close - 1, members).to_numpy()
    inside, days = members.to_numpy(), close.index
    out = np.full(close.shape, np.nan)
    for _, month in pd.Series(days, days).groupby(days.to_period("M")):
        fit = np.zeros(len(days), bool)
        fit[:len(training_days(days, month.iloc[0]))] = True
        use = fit[:, None] & inside & ~np.isnan(label)
        if use.any(axis=1).sum() < MIN_TRAINING_DAYS:
            continue
        predict = _fit(name, x[use], label[use])
        now = np.asarray(days.isin(month))[:, None] & inside
        if now.any():
            out[now] = predict(x[now])
    return rank_score(pd.DataFrame(out, days, close.columns), members)


def scores(name: str, m: dict, eligible: pd.DataFrame) -> pd.DataFrame:
    close, members = m["close"], _members(eligible)
    if name == "S0":
        return sum(np.sign(close / close.shift(n) - 1) for n in pt.LOOKBACKS) / len(pt.LOOKBACKS)
    if name == "S5":
        return donchian(close)
    if name in ("M1", "M2"):
        return learned(name, m, members)
    raw = {"S1": lambda: close / close.shift(30) - 1,
           "S2": lambda: -m["funding"].fillna(0.0).rolling(7).mean(),
           "S3": lambda: -(close / close.shift(7) - 1),
           "S4": lambda: -close.pct_change(fill_method=None).rolling(pt.VOL_DAYS).std()}[name]()
    return rank_score(raw, members)


def combine(parts: list[pd.DataFrame]) -> pd.DataFrame:
    known = sum(p.notna().astype(int) for p in parts) > 0
    return (sum(p.fillna(0.0) for p in parts) / len(parts)).where(known)


def weights(close: pd.DataFrame, eligible: pd.DataFrame, score: pd.DataFrame) -> pd.DataFrame:
    """Sunday decisions: score / volatility, scaled to the portfolio vol target."""
    ret, members = close.pct_change(fill_method=None), _members(eligible)
    out = pd.DataFrame(np.nan, close.index, close.columns)
    for day in close.index[close.index.dayofweek == 6]:
        past = ret.loc[:day].tail(pt.VOL_DAYS)
        ok = members.loc[day] & score.loc[day].notna() & past.notna().all() & (past.std() > 0)
        names = ok.index[ok]
        w = pd.Series(0.0, close.columns)
        if len(names) >= pt.MIN_SYMBOLS:
            raw = score.loc[day, names] / past[names].std()
            vol = float((past[names] @ raw).std()) * np.sqrt(pt.YEAR)
            if vol > 0:
                raw = raw * pt.TARGET_VOL / vol
                w[names] = raw * min(1.0, pt.MAX_GROSS / raw.abs().sum())
        out.loc[day] = w
    return out


def btc_filter(w: pd.DataFrame, btc: pd.Series, days: int = 200) -> pd.DataFrame:
    """Only longs above the BTC average, only shorts below it."""
    mean = btc.rolling(days).mean()
    up, down = (btc > mean).to_numpy()[:, None], (btc < mean).to_numpy()[:, None]
    return w.mask((w > 0) & ~up | (w < 0) & ~down, 0.0)


# --- engine ------------------------------------------------------------------

def atr(m: dict, days: int = 20) -> pd.DataFrame:
    prev = m["close"].shift(1)
    tr = np.maximum(m["high"], prev) - np.minimum(m["low"], prev)
    return tr.rolling(days).mean()


def simulate(m: dict, w: pd.DataFrame, atr: pd.DataFrame | None, *, stop: float | None = None,
             target: float | None = None, trail: bool = False, brake: float | None = None,
             band: float = 0.0, cost: float = pt.COST_PER_LEG, stop_slip: float = STOP_SLIP) -> Result:
    """``stop`` is in ATRs, ``target`` in multiples of the stop distance."""
    o, h, lo, c, fund = (m[k].to_numpy(float) for k in ("open", "high", "low", "close", "funding"))
    want, size = w.to_numpy(float), None if atr is None else atr.to_numpy(float)
    days, n = o.shape
    held, last = np.zeros(n), np.full(n, np.nan)        # position value; last known close
    entry, dist, best = np.zeros(n), np.full(n, np.nan), np.zeros(n)
    equity = peak = 1.0
    pnl_rows, turn = np.zeros((days, n)), np.zeros(days)
    for t in range(days):
        start, pnl, traded = equity, np.zeros(n), np.zeros(n)
        alive = ~np.isnan(o[t]) & ~np.isnan(c[t])
        gone = ~alive & (held != 0)
        pnl[gone] -= np.abs(held[gone]) * cost
        traded[gone] = np.abs(held[gone])
        held[gone] = 0.0
        move = np.where(alive & (held != 0), held * (o[t] / last - 1), 0.0)
        pnl += move
        held = held + move
        if t and not np.isnan(want[t - 1]).all():
            now = start + pnl.sum()
            scale = 0.5 if brake is not None and start / peak - 1 < -brake else 1.0
            goal = np.where(alive, np.nan_to_num(want[t - 1]) * scale * now, 0.0)
            same = (np.sign(goal) == np.sign(held)) & (goal != 0)
            goal = np.where(same & (np.abs(goal - held) < band * np.abs(goal)), held, goal)
            size_change = np.abs(goal - held)
            pnl -= size_change * cost
            traded += size_change
            new = (goal != 0) & ~same
            entry[new], best[new] = o[t][new], o[t][new]
            if size is not None:
                dist[new] = size[t - 1][new]
            held = goal
        opening, px = held.copy(), np.where(alive, c[t], np.nan)
        stopped = np.zeros(n, bool)
        done = np.zeros(n, bool)
        if stop is not None:
            side = np.sign(held)
            risk = stop * dist
            level = (best if trail else entry) - side * risk
            on = (held != 0) & (risk > 0)
            adverse, favourable = np.where(side > 0, lo[t], h[t]), np.where(side > 0, h[t], lo[t])
            stopped = on & (side * (adverse - level) <= 0)
            px = np.where(stopped, np.where(side * (o[t] - level) <= 0, o[t], level), px)
            if target is not None:
                goal_px = entry + side * target * risk
                done = on & ~stopped & (side * (favourable - goal_px) >= 0)
                px = np.where(done, np.where(side * (o[t] - goal_px) >= 0, o[t], goal_px), px)
            best = np.where(side > 0, np.maximum(best, h[t]), np.where(side < 0, np.minimum(best, lo[t]), best))
        move = np.where(alive & (held != 0), held * (px / o[t] - 1), 0.0)
        rate = np.where(np.isnan(fund[t]), np.sign(opening) * pt.UNKNOWN_FUNDING_PER_DAY, fund[t])
        pnl += move - opening * rate
        held = held + move
        left = stopped | done
        pnl -= np.abs(held) * left * (cost + stopped * stop_slip)
        traded += np.abs(held) * left
        held = np.where(left, 0.0, held)
        last = np.where(alive, c[t], last)
        equity = start + pnl.sum()
        peak = max(peak, equity)
        pnl_rows[t], turn[t] = pnl / start, traded.sum() / start
    by_symbol = pd.DataFrame(pnl_rows, w.index, w.columns)
    return Result(by_symbol.sum(axis=1), by_symbol, pd.Series(turn, w.index))


# --- judging -----------------------------------------------------------------

def accepted(current: dict, new: dict) -> bool:
    return (new["sharpe"] - current["sharpe"] >= SHARPE_STEP
            and new["h1"] > current["h1"] and new["h2"] > current["h2"])


def expected_best_sharpe(k: int, trial_sd: float) -> float:
    """Annual Sharpe that the best of ``k`` worthless trials reaches on average."""
    if k < 2:
        return 0.0
    z, g = NormalDist().inv_cdf, 0.5772156649
    return trial_sd * ((1 - g) * z(1 - 1 / k) + g * z(1 - 1 / (k * np.e)))


def deflated_sharpe(net: pd.Series, k: int, trial_sd: float) -> float:
    """Probability that the true Sharpe is above what ``k`` trials reach by luck."""
    sr = net.mean() / net.std()
    luck = expected_best_sharpe(k, trial_sd) / np.sqrt(pt.YEAR)
    spread = np.sqrt((1 - net.skew() * sr + (net.kurt() + 2) / 4 * sr**2) / (len(net) - 1))
    return NormalDist().cdf(float((sr - luck) / spread))
