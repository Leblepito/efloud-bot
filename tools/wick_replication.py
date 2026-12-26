"""One-shot replication of the frozen 15m wick recipe on 2021-2022. Research only, sends no orders.

    python tools/wick_replication.py fetch  --cache DIR
    python tools/wick_replication.py parity --cache DIR --u2algo DIR
    python tools/wick_replication.py run    --cache DIR --u2algo DIR --out FILE

Rule: docs/research/2026-12-24-wick-4h-replication-spec.md. The engine and the recipe come from a
u2Algo-Trade checkout; ``run`` refuses any other recipe hash and an existing output file.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import binance_archive_panel as archive  # noqa: E402

RECIPE, HASH = "e3-i10-e2-trade-mgmt-1", "c8fafc7ec889"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "XRPUSDT", "DOGEUSDT", "SOLUSDT", "BNBUSDT", "TRXUSDT", "LINKUSDT",
           "BCHUSDT", "ADAUSDT")
INTERVALS = ("15m", "4h", "1d")
# configs/config.phase2_1k.yaml backtest block; the resting-limit entry has no slippage
COMMISSION, STOP_SLIP, EXIT_SLIP, FUNDING = 0.0007, 0.0010, 0.0005, 0.0001
MIN_TRADES = 50


def ms(day: str) -> int:
    return int(pd.Timestamp(day, tz="UTC").timestamp() * 1000)


WINDOW = (ms("2021-01-01"), ms("2023-01-01"))
PARITY = (ms("2023-01-01"), ms("2023-12-25"))   # trades already known from u2Algo-Trade's search split


def cost_r(t) -> float:
    paid = 2 * COMMISSION
    for weight, kind in t.legs:
        paid += weight * (STOP_SLIP if kind == "taker" and t.why != "MAX_HOLD" else EXIT_SLIP)
    paid += FUNDING * (t.close_t // 28_800_000 - t.open_t // 28_800_000)
    return paid * t.entry / abs(t.entry - t.sl)


def in_window(trades, window):
    return [t for t in trades if window[0] <= t.open_t < window[1]]


def lower_bound(net: np.ndarray, weeks: np.ndarray, n: int = 10_000, seed: int = 7) -> float:
    """One-sided 95 % bound of the mean trade, resampling whole weeks."""
    _, i = np.unique(weeks, return_inverse=True)
    total, count = np.bincount(i, net), np.bincount(i)
    pick = np.random.default_rng(seed).integers(0, len(total), (n, len(total)))
    return float(np.quantile(total[pick].sum(1) / count[pick].sum(1), 0.05))


def verdict(trades) -> dict:
    if not trades:
        return {"verdict": "FAIL", "n": 0}
    net = pd.Series([t.r - cost_r(t) for t in trades])
    symbol = pd.Series([t.symbol for t in trades])
    best = net.groupby(symbol).sum().nlargest(2).index
    rest = net[~symbol.isin(best)]
    out = {"n": len(net), "mean_gross_r": float(np.mean([t.r for t in trades])), "mean_net_r": float(net.mean()),
           "lb95": lower_bound(net.to_numpy(), np.array([t.open_t // 604_800_000 for t in trades])),
           "mean_net_r_without_best_2_symbols": float(rest.mean()) if len(rest) else None}
    if out["mean_net_r"] <= 0:
        out["verdict"] = "FAIL"
    else:
        ok = out["n"] >= MIN_TRADES and out["lb95"] > 0 and len(rest) and rest.mean() > 0
        out["verdict"] = "PASS" if ok else "WEAK"
    return out


def fetch_month(symbol: str, interval: str, month: str) -> pd.DataFrame | None:
    name = f"{symbol}/{interval}/{symbol}-{interval}-"
    k = archive.read_zip(f"{archive.KLINES['futures']}{name}{month}.zip")
    if k is None:
        return None
    have = {str(d.date()) for d in archive.utc_day(k.iloc[:, 0])}
    days = pd.period_range(month, periods=pd.Period(month).days_in_month, freq="D")
    daily = archive.KLINES["futures"].replace("/monthly/", "/daily/")
    more = [archive.read_zip(f"{daily}{name}{d}.zip") for d in days if str(d) not in have]
    k = pd.concat([f.iloc[:, :6].set_axis(["t", "open", "high", "low", "close", "volume"], axis=1)
                   for f in [k, *more] if f is not None])
    return k.astype({"t": "int64"}).set_index("t").astype("float64").sort_index()


def fetch_series(symbol: str, interval: str, months: list[str], cache: Path) -> None:
    """Months before the listing are cached empty, so the engine does not ask the exchange for them."""
    root = cache / symbol / interval
    root.mkdir(parents=True, exist_ok=True)
    listed = False
    for month in months:
        path = root / f"{month}.parquet"
        k = pd.read_parquet(path) if path.exists() else fetch_month(symbol, interval, month)
        if k is None:
            if listed:
                raise ValueError(f"{symbol} {interval} {month}: missing from the archive after its listing")
            k = pd.DataFrame(columns=["open", "high", "low", "close", "volume"], dtype="float64",
                             index=pd.Index([], dtype="int64", name="t"))
        listed = listed or len(k) > 0
        k.to_parquet(path)


def fetch(cache: Path) -> None:
    months = [str(m) for m in pd.period_range("2020-07", "2023-12", freq="M")]
    with ThreadPoolExecutor(24) as pool:
        list(pool.map(lambda j: fetch_series(*j, months, cache), [(s, i) for s in SYMBOLS for i in INTERVALS]))


def replay(u2algo: Path, cache: Path, start: str, end: str) -> list:
    """All trades of the frozen recipe, after its cross-symbol cap, in open order."""
    os.environ.update(U2ALGO_CACHE=str(cache), U2ALGO_FEATURES=str(cache / "features"),
                      PYTHONPATH=str(u2algo))
    sys.path.insert(0, str(u2algo))
    from u2algo.__main__ import _run_symbols
    from u2algo.recipe import load_recipe, recipe_hash

    path = u2algo / "recipes" / "gen" / f"{RECIPE}.yaml"
    if recipe_hash(load_recipe(path)) != HASH:
        raise SystemExit(f"refused: {path} is not {HASH}")
    results, failed = _run_symbols(path, "15m", list(SYMBOLS), "through", ms(start), ms(end))
    if failed:
        raise SystemExit(f"workers failed: {failed}")
    return sorted((t for r in results.values() for t in r.trades), key=lambda t: (t.open_t, t.symbol))


def parity(u2algo: Path, cache: Path) -> int:
    """The archive data must give the trades u2Algo-Trade recorded for 2023."""
    run = json.loads((u2algo / f"research/runs/{RECIPE}__{HASH}__15m.json").read_text())
    key = ("symbol", "dir", "open_t", "close_t", "entry", "sl", "why")
    want = [tuple(t[k] for k in key) + (round(t["r"], 9),) for t in run["search_trades"]
            if PARITY[0] <= t["open_t"] < PARITY[1]]
    got = [tuple(getattr(t, k) for k in key) + (round(t.r, 9),)
           for t in in_window(replay(u2algo, cache, "2022-10-01", "2024-01-01"), PARITY)]
    same = len(set(want) & set(got))
    print(f"recorded {len(want)}, replayed {len(got)}, identical {same}")
    return 0 if want and set(want) == set(got) else 1


def by(trades, label) -> dict:
    net = pd.Series([t.r - cost_r(t) for t in trades])
    g = net.groupby([label(t) for t in trades])
    return {str(k): {"n": int(len(v)), "mean_net_r": float(v.mean())} for k, v in g}


def report(trades) -> dict:
    when = lambda t: pd.Timestamp(t.open_t, unit="ms")  # noqa: E731
    return {"by_quarter": by(trades, lambda t: f"Q{when(t).quarter}"),
            "by_year": by(trades, lambda t: when(t).year),
            "by_session": by(trades, lambda t: ("asia", "london", "ny", "late")[
                np.searchsorted([8, 13, 21], when(t).hour, side="right")]),
            "by_direction": by(trades, lambda t: "long" if t.dir > 0 else "short"),
            "by_symbol": by(trades, lambda t: t.symbol)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stage", choices=["fetch", "parity", "run"])
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--u2algo", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    cache = a.cache.resolve()
    if a.stage == "fetch":
        fetch(cache)
        return 0
    if a.u2algo is None:
        ap.error("--u2algo is required")
    if a.stage == "parity":
        return parity(a.u2algo.resolve(), cache)
    if a.out is None or a.out.exists():
        print("refused: --out is missing or already exists (the window is read once)", file=sys.stderr)
        return 3
    trades = in_window(replay(a.u2algo.resolve(), cache, "2020-11-01", "2023-01-05"), WINDOW)
    out = {"recipe": RECIPE, "hash": HASH, "window": ["2021-01-01", "2022-12-31"], "k": 1,
           **verdict(trades), "info": report(trades) if trades else {}}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))
    return {"PASS": 0, "FAIL": 1, "WEAK": 2}[out["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
