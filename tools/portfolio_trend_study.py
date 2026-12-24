"""Pre-registered portfolio trend study (Dilim 2). Research only, sends no orders.

    python tools/portfolio_trend_study.py is   --out docs/research/outputs/portfolio-trend/is.json
    python tools/portfolio_trend_study.py open --is-result <is.json> --out <open.json>

``open`` reads the two unread eras once. It refuses to run without a passing IS
result, and refuses to overwrite an existing output.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest import portfolio_trend as pt  # noqa: E402

FAMILY = "trend-portfolio-daily_top30_2026-12-24"
# era -> (panel directory, first day scored, last day scored); earlier days warm up
IS_ERA = {"futures_is": ("futures_2020-08_2023-08", "2021-03-01", "2023-08-30")}
OPEN_ERAS = {"spot": ("spot_2018-12_2021-02", "2019-07-01", "2021-02-28"),
             "futures": ("futures_2023-03_2026-05", "2023-09-01", "2026-05-31")}
SPOT_FUNDING_PER_DAY = 0.0003          # 0.01 % per 8h, always a cost


def score_era(panel: dict, start: str, end: str, spot: bool, cost: float) -> pt.Result:
    cut = {k: v.loc[:end] for k, v in panel.items()}
    r = pt.simulate(cut["open"], cut["close"], cut["quote_volume"], cut["funding"], cost)
    by_symbol = r.by_symbol
    if spot:                           # no real funding: charge both sides
        by_symbol = by_symbol - r.weights.abs() * SPOT_FUNDING_PER_DAY
    by_symbol = by_symbol.loc[start:end]
    return pt.Result(by_symbol.sum(axis=1), by_symbol, r.weights.loc[start:end])


def describe(r: pt.Result) -> dict:
    equity = (1 + r.net).cumprod()
    flat = r.net.std() == 0
    return {"days": len(r.net), "mean_daily": float(r.net.mean()),
            "sharpe": None if flat else pt.sharpe(r.net),
            "vol": float(r.net.std() * np.sqrt(pt.YEAR)),
            "max_drawdown": float((equity / equity.cummax() - 1).min()),
            "days_in_cash": int((r.weights.abs().sum(axis=1) == 0).sum()),
            "by_year": {str(y): float(g.sum()) for y, g in r.net.groupby(r.net.index.year)}}


def without_best(results: list[pt.Result]) -> float:
    """Total return left without the best 2 symbols and then the best month."""
    by_symbol = pd.concat([r.by_symbol for r in results]).fillna(0.0)
    rest = by_symbol.drop(columns=by_symbol.sum().nlargest(2).index).sum(axis=1)
    monthly = rest.groupby(rest.index.to_period("M")).sum()
    return float(monthly.sum() - monthly.max())


def verdict(results: dict[str, pt.Result]) -> dict:
    """GO only if every criterion passes (spec section 5)."""
    pooled = pd.concat([r.net for r in results.values()])
    lb = pt.block_bootstrap_lb(pooled)
    rest = without_best(list(results.values()))
    criteria = {"pooled_mean_lb95": {"value": lb, "passed": lb > 0},
                "without_best_2_symbols_and_month": {"value": rest, "passed": rest > 0}}
    for name, r in results.items():
        mean = float(r.net.mean())
        criteria[f"mean_{name}"] = {"value": mean, "passed": mean > 0}
    ok = all(c["passed"] for c in criteria.values())
    return {"criteria": criteria, "verdict": "PASS" if ok else "FAIL"}


def load(root: Path, name: str) -> dict:
    return {f: pd.read_parquet(root / name / f"{f}.parquet")
            for f in ("open", "close", "quote_volume", "funding")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stage", choices=("is", "open"))
    ap.add_argument("--panels", default="cache/archive_panel")
    ap.add_argument("--is-result")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    out = Path(a.out)
    if out.exists():
        print(f"refused: {out} exists, a stage is run once", file=sys.stderr)
        return 3
    if a.stage == "open":
        seen = json.loads(Path(a.is_result).read_text(encoding="utf-8")) if a.is_result else {}
        if seen.get("family") != FAMILY or seen.get("verdict") != "PASS":
            print("refused: open needs a PASS from the is stage", file=sys.stderr)
            return 3
    eras = IS_ERA if a.stage == "is" else OPEN_ERAS
    runs = {}
    for label, cost in (("base", pt.COST_PER_LEG), ("double_cost", 2 * pt.COST_PER_LEG)):
        runs[label] = {era: score_era(load(Path(a.panels), d), s, e, era == "spot", cost)
                       for era, (d, s, e) in eras.items()}
    base = runs["base"]
    if a.stage == "is":
        mean = float(base["futures_is"].net.mean())
        res = {"criteria": {"mean_futures_is": {"value": mean, "passed": mean > 0}},
               "verdict": "PASS" if mean > 0 else "FAIL"}
    else:
        res = verdict(base)
    report = {"family": FAMILY, "stage": a.stage, "k": 1, **res,
              "eras": {label: {era: describe(r) for era, r in rs.items()}
                       for label, rs in runs.items()}}
    text = json.dumps(report, indent=2, allow_nan=False)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if res["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
