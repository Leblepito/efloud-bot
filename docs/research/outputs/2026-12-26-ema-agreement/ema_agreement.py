"""Bot trades that agree with the daily EMA 10/50 sign (see prereg.md).

Usage: python -I ema_agreement.py <repo root> <folder with SYMBOL/*.zip USD-M 1d klines>
"""
import glob
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT, DAILY = Path(sys.argv[1]), Path(sys.argv[2])
SRC = ROOT / "docs/research/outputs/2026-12-26-entry-vs-random"


def closes(sym):
    parts = []
    for p in sorted(glob.glob(f"{DAILY}/{sym}/*.zip")):
        with zipfile.ZipFile(p) as z:
            x = pd.read_csv(z.open(z.namelist()[0]), header=None, dtype=str)
        x = x[pd.to_numeric(x[0], errors="coerce").notna()]
        parts.append(pd.Series(x[4].astype(float).values, index=pd.to_datetime(x[0].astype("int64"), unit="ms")))
    s = pd.concat(parts)
    assert len(s) == (s.index[-1] - s.index[0]).days + 1 and s.index.is_unique, sym
    return s


def load(arm):
    rows, sign = [], {}
    for p in sorted((SRC / arm).glob("*/*.json")):
        for t in json.loads(p.read_text())["trades"]:
            sym = t["symbol"].split("/")[0]
            if sym not in sign:
                c = closes(sym)
                sign[sym] = np.sign(c.ewm(span=10, adjust=False).mean() - c.ewm(span=50, adjust=False).mean())
            day = pd.Timestamp(t["opened_at"]).normalize()
            side = 1 if t["direction"] == "LONG" else -1
            risk = abs(t["entry"] - t["sl"]) * t["size"]
            rows.append((p.parent.name, sym, side, day, t["pnl"] / risk,
                         (t["pnl"] + t["commission"] + t["funding"]) / risk, sign[sym][day - pd.Timedelta(days=1)] == side))
    return pd.DataFrame(rows, columns="window sym side day net gross agree".split())


def interval(d, f, n=4000):
    rng = np.random.default_rng(7)
    groups = [g for _, g in d.groupby("day")]
    a = np.array([[g.net[g.agree].sum(), g.agree.sum(), g.net[~g.agree].sum(), (~g.agree).sum()] for g in groups])
    s = a[rng.integers(0, len(a), (n, len(a)))].sum(axis=1)
    return np.round(np.quantile(f(s), [.025, .975]), 2)


def pf(x):
    return x[x > 0].sum() / -x[x < 0].sum()


for arm in ("live", "L3"):
    d = load(arm)
    print(f"== {arm}: {len(d)} trades, agree {d.agree.mean():.0%}")
    for name, g in [("both windows", d), *d.groupby("window")]:
        for label, x in (("agree", g[g.agree]), ("disagree", g[~g.agree])):
            print(f"  {name:13s} {label:9s} n={len(x):4d} NET {x.net.mean():+.3f}R before fees {x.gross.mean():+.3f}R PF {pf(x.net):.2f}"
                  f" win {(x.net > 0).mean():.0%} total {x.net.sum():+.0f}R")
    print("  agree NET 95%", interval(d, lambda s: s[:, 0] / s[:, 1]),
          " agree - disagree %+.3f" % (d.net[d.agree].mean() - d.net[~d.agree].mean()),
          interval(d, lambda s: s[:, 0] / s[:, 1] - s[:, 2] / s[:, 3]))
    a = d[d.agree]
    print("  agree LONG/SHORT", a.groupby("side").net.agg(["size", "mean"]).round(3).to_dict("index"),
          " symbols NET > 0:", int((a.groupby("sym").net.mean() > 0).sum()), "/", a.sym.nunique())
