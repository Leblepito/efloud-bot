#!/usr/bin/env python3
"""Does the entry beat a random entry? Compares recorded backtest trades with a matched control.

Control: same symbol, direction and SL/TP distances (in % of price), entered at K random 15m bars
1-10 days before or after the real entry. Exits: SL first, TP1 closes half and moves the stop to
break-even, TP2 closes the rest. Gross R has no cost at all; NET R is the recorded trade result.
Intervals are day-clustered bootstrap 95 %. Read-only research; nothing here is used by the bot.

  python -m tools.entry_vs_random_study --data <OHLCVCache dir> --trades <dir with SYM.json> [<dir> ...]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

NEVER = 10**9
HORIZONS = {"1h": 4, "4h": 16, "24h": 96, "72h": 288}


def _first(mask: np.ndarray) -> int:
    k = int(np.argmax(mask)) if mask.size else 0
    return k if mask.size and mask[k] else NEVER


def simulate(ohlc, i: int, long: bool, d_sl: float, d_tp1: float, d_tp2: float, bars: int = 6000):
    """Enter at the close of bar i-1. Returns (exit kind, gross R)."""
    o, h, l, c = ohlc
    entry, sign = c[i - 1], 1 if long else -1
    O, H, L = o[i:i + bars], h[i:i + bars], l[i:i + bars]
    fav = (H / entry - 1) if long else (1 - L / entry)
    adv = (1 - L / entry) if long else (H / entry - 1)
    opened = (O / entry - 1) * sign
    last = (c[min(i + bars, len(c)) - 1] / entry - 1) * sign
    a, b = _first(adv >= d_sl), _first(fav >= d_tp1)
    if a == b == NEVER:
        return "END", last / d_sl
    if a <= b:
        return "SL", min(opened[a], -d_sl) / d_sl
    first_leg = max(opened[b], d_tp1)
    if not d_tp2:
        return "TP1", first_leg / d_sl
    if fav[b] >= d_tp2:
        return "TP2", (first_leg + max(opened[b], d_tp2)) / 2 / d_sl
    adv, fav, opened = adv[b + 1:], fav[b + 1:], opened[b + 1:]
    x, y = _first(adv >= 0), _first(fav >= d_tp2)
    if x == y == NEVER:
        return "END", (first_leg + last) / 2 / d_sl
    if x <= y:
        return "BE", (first_leg + min(opened[x], 0)) / 2 / d_sl
    return "TP2", (first_leg + max(opened[y], d_tp2)) / 2 / d_sl


def load_trades(folder: Path, prices: dict) -> pd.DataFrame:
    rows = []
    for f in sorted(Path(folder).glob("*.json")):
        for t in json.loads(f.read_text())["trades"]:
            s = t["symbol"].split("/")[0]
            idx, ohlc = prices[s]
            i = int((pd.Timestamp(t["opened_at"]) - idx[0]) / pd.Timedelta("15min"))
            long, raw = t["direction"] == "LONG", ohlc[3][i - 1]
            sign = 1 if long else -1
            d_sl, d1 = (raw - t["sl"]) * sign / raw, (t["tp1"] - raw) * sign / raw
            d2 = (t["tp2"] - raw) * sign / raw if t.get("tp2") else 0
            rows.append(dict(s=s, i=i, long=long, day=pd.Timestamp(t["opened_at"]).date(), d_sl=d_sl, d1=d1, d2=d2,
                             gross=simulate(ohlc, i, long, d_sl, d1, d2)[1],
                             net=t["pnl"] / (abs(t["entry"] - t["sl"]) * t["size"])))
    return pd.DataFrame(rows)


def _random_bars(rng, i: int, k: int, lo: int, hi: int) -> np.ndarray:
    j = i + rng.integers(96, 960, k) * rng.choice([-1, 1], k)
    return j[(j > lo) & (j < hi)]


def add_control(d: pd.DataFrame, prices: dict, k: int = 100, seed: int = 7) -> pd.DataFrame:
    rng, out = np.random.default_rng(seed), []
    for x in d.itertuples():
        ohlc = prices[x.s][1]
        bars = _random_bars(rng, x.i, k, 1, len(ohlc[3]) - 50)
        out.append(np.mean([simulate(ohlc, j, x.long, x.d_sl, x.d1, x.d2, 3000)[1] for j in bars]))
    return d.assign(random=out, excess=d.gross - np.array(out))


def add_forward(d: pd.DataFrame, prices: dict, k: int = 100, seed: int = 11) -> pd.DataFrame:
    """Direction-signed return after each horizon minus the random-bar mean, in % of price."""
    rng, d = np.random.default_rng(seed), d.copy()
    for name, b in HORIZONS.items():
        v = []
        for x in d.itertuples():
            c, sign = prices[x.s][1][3], 1 if x.long else -1
            if x.i + b >= len(c):
                v.append(np.nan)
                continue
            j = _random_bars(rng, x.i, k, 1, len(c) - b)
            ret = lambda n: (c[n - 1 + b] / c[n - 1] - 1) * sign * 100
            v.append(ret(x.i) - ret(j).mean())
        d["fwd_" + name] = v
    return d


def interval(d: pd.DataFrame, col: str, n: int = 2000, seed: int = 1) -> list[float]:
    rng = np.random.default_rng(seed)
    g = d.dropna(subset=[col]).groupby("day")[col].agg(["sum", "count"]).values
    m = g[rng.integers(0, len(g), (n, len(g)))].sum(1)
    return np.percentile(m[:, 0] / m[:, 1], [2.5, 97.5]).round(2).tolist()


def report(d: pd.DataFrame, prices: dict) -> dict:
    d = add_forward(d, prices)
    out = {"n": len(d), "random": round(d.random.mean(), 3)}
    for c in ["gross", "excess", "net"] + ["fwd_" + h for h in HORIZONS]:
        out[c] = [round(d[c].mean(), 3), interval(d, c)]
    out["pf_net_R"] = round(d.net[d.net > 0].sum() / -d.net[d.net < 0].sum(), 3)
    out["net_by_symbol"] = d.groupby("s").net.mean().round(3).to_dict()
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--trades", required=True, type=Path, nargs="+")
    a = ap.parse_args()
    symbols = {f.stem for t in a.trades for f in t.glob("*.json")}
    prices = {}
    for s in symbols:
        p = pd.read_parquet(a.data / f"{s}_USDT" / "15m.parquet")
        if (p.index.to_series().diff().dropna() != pd.Timedelta("15min")).any():
            raise SystemExit(f"{s}: gap in 15m data")
        prices[s] = (p.index, tuple(p[c].values for c in ("open", "high", "low", "close")))
    parts = [add_control(load_trades(t, prices), prices) for t in a.trades]
    res = {t.name: report(d, prices) for t, d in zip(a.trades, parts)}
    if len(parts) > 1:
        res["pooled"] = report(pd.concat(parts, ignore_index=True), prices)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
