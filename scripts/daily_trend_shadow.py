"""Forward shadow log for the daily EMA 10/50 trend rule: signals and paper PnL, NO orders.

Why: docs/research/2026-12-25-daily-trend-holdout-result.md — the rule stood in the holdout
but is not a live candidate; this script only records what it would have done from now on.
How to schedule and read it: docs/runbooks/daily-trend-shadow.md.

    python scripts/daily_trend_shadow.py run    --log logs/daily_trend_shadow.jsonl
    python scripts/daily_trend_shadow.py report --log logs/daily_trend_shadow.jsonl

``run`` fetches public Binance USD-M daily klines (no key), computes the same positions and
paper PnL as ``tools/daily_trend_study.py`` (D2, costs from the config's ``backtest:`` block)
and appends one JSON line per symbol for every closed day after the last logged one. The
first run logs the latest closed day only. It is idempotent: a second run on the same day
appends nothing. It does not import the engine or any exchange adapter and cannot trade.

Row: ``day`` (UTC day of the closed bar), ``symbol``, ``close``, ``signal`` (position decided
at that close, held through the next day), ``prev_signal`` (position held through ``day``),
``ret`` (the day's close-to-close return), ``gross`` and ``net`` (paper PnL of ``day`` on one
unit of that symbol; ``net`` = gross - turnover cost at the close - funding).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import daily_trend_study as ds  # noqa: E402
from tools import six_strategy_study as ss  # noqa: E402

FAST, SLOW = 10, 50              # D2 of docs/research/2026-12-25-daily-trend-spec.md
MIN_BARS = 200                   # EMA 50 warm-up; fewer closed bars -> the symbol is skipped
FETCH_DAYS = 400
MIN_REPORT_DAYS = 180            # earliest point at which the report is worth acting on
MIN_POS_SYMBOLS_SHARE = 0.6


def new_rows(closes: pd.DataFrame, last_logged: Optional[str], costs: ss.Costs) -> List[dict]:
    """Rows for the closed days after ``last_logged`` (the latest day only when None).
    ``closes``: daily closes, index = UTC day, one column per symbol; NaN = no bar."""
    rows: List[dict] = []
    for sym in closes.columns:
        c = closes[[sym]].dropna()
        if len(c) < MIN_BARS:
            continue
        px = c[sym].to_numpy(dtype=float)
        pos = ss.trend_pos(px, FAST, SLOW)
        pnl = ds.daily_net(pos[:, None], c, costs)
        days = c.index[-1:] if last_logged is None else c.index[c.index > pd.Timestamp(last_logged)]
        for day in days:
            t = c.index.get_loc(day)
            if t == 0:
                continue
            rows.append({"day": day.strftime("%Y-%m-%d"), "symbol": sym, "close": float(px[t]),
                         "signal": int(pos[t]), "prev_signal": int(pos[t - 1]),
                         "ret": float(px[t] / px[t - 1] - 1),
                         "gross": float(pos[t - 1] * (px[t] / px[t - 1] - 1)),
                         "net": float(pnl["per_symbol"].iloc[t, 0])})
    return sorted(rows, key=lambda r: (r["day"], r["symbol"]))


def load_rows(path: Path) -> List[dict]:
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()]


def last_logged_day(rows: Sequence[dict]) -> Optional[str]:
    return max((r["day"] for r in rows), default=None)


def append_rows(path: Path, rows: Sequence[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def run_once(log: Path, fetch: Callable[[], pd.DataFrame], costs: ss.Costs) -> int:
    """Append the rows not logged yet; returns how many were written."""
    rows = new_rows(fetch(), last_logged_day(load_rows(log)), costs)
    append_rows(log, rows)
    return len(rows)


def report(rows: Sequence[dict], costs: ss.Costs) -> dict:
    """Paper result of the logged period, each symbol 1/n of unit capital, next to an
    equal-weight buy and hold that pays funding only."""
    if not rows:
        return {"days": 0}
    df = pd.DataFrame(rows)
    df["day"] = pd.to_datetime(df["day"])
    n = df["symbol"].nunique()
    net = df.groupby("day")["net"].sum() / n
    hold = (df.groupby("day")["ret"].sum() / n) - costs.funding
    per = df.groupby("symbol")["net"].sum()
    sd = float(net.std(ddof=1)) if len(net) > 1 else 0.0
    eq = net.cumsum()
    return {"first_day": str(net.index[0].date()), "last_day": str(net.index[-1].date()),
            "days": int(len(net)), "symbols": int(n),
            "net_total": float(net.sum()), "gross_total": float(df["gross"].sum() / n),
            "sharpe": float(net.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0,
            "max_drawdown": float((eq - eq.cummax().clip(lower=0)).min()),
            "buy_and_hold_net": float(hold.sum()),
            "beats_buy_and_hold": bool(net.sum() > hold.sum()),
            "positive_symbols": int((per > 0).sum()),
            "enough_symbols_positive": bool((per > 0).sum() >= MIN_POS_SYMBOLS_SHARE * n),
            "flips": int((df["signal"] != df["prev_signal"]).sum()),
            "per_symbol_net": {s: float(v / n) for s, v in per.items()},
            "enough_days": bool(len(net) >= MIN_REPORT_DAYS)}


def _fetch(symbols: Sequence[str]) -> pd.DataFrame:
    from scripts.desk.plan_replay import fetch_klines

    cols: Dict[str, pd.Series] = {}
    for s in symbols:
        k = fetch_klines(s, "1d", FETCH_DAYS)["close"]
        k.index = k.index.tz_convert("UTC").tz_localize(None).normalize()
        cols[s] = k
    return pd.concat(cols, axis=1).sort_index()


def _costs_and_symbols(config_path: str):
    import yaml

    from backtest.costs import cost_model_from_config

    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    cm = cost_model_from_config(config)
    costs = ss.Costs((cm.commission_pct + ss.SLIP_PCT) / 100,
                     ds.STAMPS_PER_DAY * cm.funding_pct_per_8h / 100)
    return costs, list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["run", "report"])
    ap.add_argument("--log", default="logs/daily_trend_shadow.jsonl")
    ap.add_argument("--config", default="configs/config.phase2_1k.yaml")
    args = ap.parse_args(argv)
    costs, symbols = _costs_and_symbols(args.config)
    if args.cmd == "run":
        n = run_once(Path(args.log), lambda: _fetch(symbols), costs)
        print(f"[daily trend shadow] appended {n} rows to {args.log} (paper only, no orders)")
    else:
        print(json.dumps(report(load_rows(Path(args.log)), costs), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
