"""Pre-registered funding carry study, development window only. Sends no orders.

    python tools/funding_carry_study.py --out docs/research/outputs/2026-12-27-funding-carry/dev.json

Needs the futures_2020-08_2023-08 and spot_2021-03_2023-08 panels from
tools/binance_archive_panel.py. Spec: docs/research/2026-12-27-funding-carry-spec.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest import funding_carry as fc  # noqa: E402
from backtest import portfolio_trend as pt  # noqa: E402

FAMILY = "funding-carry_1d_DEV-2021-03-01_2023-08-30"
START, SPLIT, END = "2021-03-01", "2022-05-31", "2023-08-30"
K = 4
MAJORS = ("BTCUSDT", "ETHUSDT")


def load(root: Path) -> dict:
    fut = {f: pd.read_parquet(root / "futures_2020-08_2023-08" / f"{f}.parquet").loc[:END]
           for f in ("open", "high", "close", "quote_volume", "funding")}
    spot = {f: pd.read_parquet(root / "spot_2021-03_2023-08" / f"{f}.parquet").loc[START:END]
            for f in ("open", "close")}
    el = pt.universe(fut["close"], fut["quote_volume"])
    score = {d: fc.annual_funding(fut["funding"], d).loc[START:] for d in (7, 30)}
    window = {f: d.loc[START:] for f, d in fut.items()}
    return {"perp": window, "spot": fc.align_spot(spot, window["close"].columns),
            "members": el.shift(-1).where(lambda x: x.notna(), el).astype(bool).loc[START:], "score": score}


def variants(m: dict) -> dict:
    top = m["members"]
    majors = pd.DataFrame(False, top.index, top.columns)
    majors[list(MAJORS)] = True
    always = majors.astype(float)
    return {"F1": (always, majors, 2), "F2": (m["score"][7], majors, 2),
            "F3": (m["score"][7], top, 10), "F4": (m["score"][30], top, 10)}


def describe(r: fc.Result) -> dict:
    net, days = r.net, len(r.net)
    total = float(r.equity.iloc[-1])
    grow = lambda x: float((1 + x).prod() - 1)
    quarters = net.groupby(net.index.to_period("Q")).apply(grow)
    return {"total": total - 1, "annual": total ** (pt.YEAR / days) - 1, "monthly": total ** (pt.YEAR / 12 / days) - 1,
            "sharpe": pt.sharpe(net), "h1_total": grow(net.loc[:SPLIT]), "h2_total": grow(net.loc[SPLIT:].iloc[1:]),
            "lb": pt.block_bootstrap_lb(net, level=0.05 / K),
            "max_drawdown": float((r.equity / r.equity.cummax().clip(lower=1) - 1).min()),
            "mean_pairs": float(r.pairs.mean()), "days_with_a_pair": float((r.pairs > 0).mean()),
            "turnover": r.turnover, "liquidations": r.liquidations,
            "by_quarter": {str(q): float(v) for q, v in quarters.items()}}


def verdict(d: dict, double_cost_total: float) -> dict:
    checks = {"annual_at_least_5pct": d["annual"] >= 0.05,
              "both_halves_positive": min(d["h1_total"], d["h2_total"]) > 0,
              "lower_bound_positive": d["lb"] > 0, "drawdown_within_10pct": d["max_drawdown"] >= -0.10,
              "positive_at_double_cost": double_cost_total > 0}
    return {"checks": checks, "candidate": all(checks.values())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--panels", default="cache/archive_panel")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    m = load(Path(a.panels))
    base = fc.Costs()
    double = fc.Costs(2 * base.spot, 2 * base.perp)
    out = {}
    for name, (score, members, slots) in variants(m).items():
        run = lambda c: fc.simulate(m["spot"], m["perp"], score, members, slots=slots, costs=c)
        d, twice = describe(run(base)), describe(run(double))
        out[name] = d | {"double_cost_total": twice["total"], "double_cost_annual": twice["annual"],
                         **verdict(d, twice["total"])}
        print(name, json.dumps({k: round(v, 5) if isinstance(v, float) else v for k, v in out[name].items()}))
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"family": FAMILY, "k": K, "variants": out}, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
