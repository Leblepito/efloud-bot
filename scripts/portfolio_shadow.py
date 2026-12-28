"""Forward paper record of the combined portfolio P1. Public data only, NO orders.

    python scripts/portfolio_shadow.py run    --panel shadow_logs/portfolio_panel.parquet
    python scripts/portfolio_shadow.py report --panel shadow_logs/portfolio_panel.parquet

``run`` adds the closed days that are missing to one parquet file and prints the
paper result. The first run stores the history the signals need; scoring starts on
the next day. A stored day is never rewritten, and a hole in the data stops the run
without writing. The result is recomputed from the file with the research engine.
Rules: docs/research/2026-12-27-portfolio-shadow-spec.md. Setup:
docs/runbooks/portfolio-shadow.md.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest import new_information as ni  # noqa: E402
from backtest import portfolio_trend as pt  # noqa: E402
from backtest import strategy_ladder as sl  # noqa: E402

HISTORY = 200                    # days stored before the record starts
MIN_REPORT_DAYS = 180
PAUSE = 0.25                     # seconds between calls: the live bot shares this IP's limit
KLINE = {"open": 1, "high": 2, "low": 3, "close": 4, "quote_volume": 7, "taker_buy_quote": 10}
EXCLUDED = REPO / "docs/research/portfolio_trend_excluded.txt"


def public_get(path: str, **query):
    url = f"https://fapi.binance.com/fapi/v1/{path}?{urllib.parse.urlencode(query)}"
    for attempt in range(4):
        time.sleep(PAUSE * 8**attempt)
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (403, 418, 429) or attempt == 3:
                raise                # limit reached: leave the rest of it to the bot
        except OSError:
            if attempt == 3:
                raise


def symbols(get=public_get) -> list[str]:
    lines = EXCLUDED.read_text(encoding="utf-8").splitlines()
    excluded = {x.split("#")[0].strip() for x in lines}
    return sorted(s["symbol"] for s in get("exchangeInfo")["symbols"]
                  if s["contractType"] == "PERPETUAL" and s["quoteAsset"] == "USDT" and s["status"] == "TRADING"
                  and s.get("underlyingType") == "COIN" and s["symbol"] not in excluded)


def load(path: Path) -> dict[str, pd.DataFrame]:
    whole = pd.read_parquet(path)
    return {f: whole[f] for f in (*KLINE, "funding")}


def _ms(day: pd.Timestamp) -> int:
    return int(day.value // 10**6)


def _range(days: pd.DatetimeIndex) -> dict:
    return {"startTime": _ms(days[0]), "endTime": _ms(days[-1] + pd.Timedelta(days=1)) - 1}


def _day(ms) -> pd.Timestamp:
    return pd.Timestamp(int(ms), unit="ms").normalize()


def _klines(names: list[str], days: pd.DatetimeIndex, get) -> dict[str, pd.DataFrame]:
    rows = {s: get("klines", symbol=s, interval="1d", limit=len(days), **_range(days)) for s in names}
    return {f: pd.DataFrame({s: pd.Series({_day(k[0]): float(k[i]) for k in r}, dtype=float)
                             for s, r in rows.items()}).reindex(days) for f, i in KLINE.items()}


def _start(m: dict) -> pd.Timestamp:
    return m["close"].index[HISTORY - 1]


def _weights(m: dict) -> dict[str, pd.DataFrame]:
    close, start = m["close"], _start(m)
    first = close.apply(pd.Series.first_valid_index)
    old = list(first.index[first.isna() | (first <= start)])
    eligible = pt.universe(close, m["quote_volume"])
    taker = ni.taker_score(m["taker_buy_quote"], m["quote_volume"], sl._members(eligible))
    return {"N1": ni.listing_weights(close, 30, archive_start=str(close.index[0].date()), known=old),
            "N3": sl.weights(close, eligible, taker),
            "S4": sl.weights(close, eligible, sl.scores("S4", m, eligible))}


def update(path: Path, get=public_get, today: str | None = None) -> int:
    """Append the closed days not stored yet; returns how many."""
    path = Path(path)
    now = pd.Timestamp(today) if today else pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    old = load(path) if path.exists() else None
    first = old["close"].index[-1] + pd.Timedelta(days=1) if old else now - pd.Timedelta(days=HISTORY)
    days = pd.date_range(first, now - pd.Timedelta(days=1))
    if not len(days):
        return 0
    if len(days) > 1000:
        raise RuntimeError("the record is more than 1000 days old")
    new = _klines(symbols(get), days, get)
    c = new["close"]
    started = c.notna().cummax()
    if old:
        seen = old["close"].iloc[-1].reindex(c.columns).notna()
        started = started | seen
    missing = started & c.isna()
    # an old halt in the first history is real; a gap in the scored days is not acceptable
    holes = c.columns[missing.any() if old else missing.iloc[-1]]
    if len(holes) or "BTCUSDT" not in c:
        raise RuntimeError(f"missing days, nothing written: {list(holes)[:10]}")
    new["funding"] = pd.DataFrame(np.nan, c.index, c.columns)
    m = {f: pd.concat([old[f], new[f]]) if old else new[f] for f in new}
    if old:
        held = pd.concat([w.loc[days[0] - pd.Timedelta(days=8):].abs().max() for w in _weights(m).values()], axis=1)
        for s in held.index[held.max(axis=1) > 0]:
            if s not in c:
                continue
            paid = pd.Series(0.0, days)
            for a in range(0, len(days), 100):       # at most 1000 payments per call
                part = days[a:a + 100]
                for r in get("fundingRate", symbol=s, limit=1000, **_range(part)):
                    paid[_day(r["fundingTime"])] += float(r["fundingRate"])
            m["funding"].loc[days, s] = paid.where(c[s].notna())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    pd.concat(m, axis=1).to_parquet(tmp)
    os.replace(tmp, path)
    return len(days)


def parts(m: dict) -> dict[str, sl.Result]:
    """Paper result of each part since the record started."""
    start, size = _start(m), sl.atr(m)
    cut = {f: x.loc[start:] for f, x in m.items()}
    extra = {"N1": {"band": 0.25}, "N3": {}, "S4": {"stop": 2}}
    return {n: sl.simulate(cut, w.loc[start:], size.loc[start:], **extra[n]) for n, w in _weights(m).items()}


def report(m: dict) -> dict:
    results = parts(m)
    nets = {n: r.net.iloc[1:] for n, r in results.items()}
    nets = {"P1": sum(nets.values()) / len(nets), **nets}
    out = {"start": str(_start(m).date()), "last_day": str(m["close"].index[-1].date())}
    for n, net in nets.items():
        curve = pd.concat([pd.Series([1.0]), (1 + net).cumprod()])
        sd = net.std() if len(net) > 1 else 0.0
        out[n] = {"days": len(net), "total": float(curve.iloc[-1] - 1),
                  "sharpe": float(net.mean() / sd * np.sqrt(pt.YEAR)) if sd > 0 else 0.0,
                  "max_drawdown": float((curve / curve.cummax() - 1).min())}
    target = sum(w.loc[_start(m):].ffill().iloc[-1].fillna(0.0) for w in _weights(m).values()) / 3
    target = target[target.abs() > 1e-4].sort_values()
    return out | {"enough_days": len(nets["P1"]) >= MIN_REPORT_DAYS,
                  "last_target_before_stops": {s: round(float(w), 4) for s, w in target.items()}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("run", "report"))
    ap.add_argument("--panel", default="shadow_logs/portfolio_panel.parquet")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        print(f"[portfolio shadow] added {update(Path(a.panel))} days (paper only, no orders)")
    print(json.dumps(report(load(Path(a.panel)))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
