"""Pre-registered strategy ladder, development window only. Sends no orders.

    python tools/binance_archive_panel.py --market futures --start 2020-08 --end 2023-08
    python tools/strategy_ladder_study.py --out docs/research/outputs/2026-12-27-strategy-ladder/dev.json

Spec: docs/research/2026-12-27-strategy-ladder-spec.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest import portfolio_trend as pt  # noqa: E402
from backtest import strategy_ladder as sl  # noqa: E402

FAMILY = "strategy-ladder_1d_top30_DEV-2021-03-01_2023-08-30"
START, SPLIT, END = "2021-03-01", "2022-05-31", "2023-08-30"
MAX_TRIALS, RANDOM_RUNS = 24, 200
FIELDS = ("open", "high", "low", "close", "quote_volume", "funding")
DATA: dict = {}


def check_window(m: dict) -> None:
    if m["close"].index[-1] > pd.Timestamp("2023-08-31"):
        raise SystemExit("refused: days after 2023-08 are sealed for this study")


def load(root: Path) -> dict:
    m = {f: pd.read_parquet(root / f"{f}.parquet") for f in FIELDS}
    check_window(m)
    m = {f: d.loc[:END] for f, d in m.items()}
    return m | {"eligible": pt.universe(m["close"], m["quote_volume"]), "atr": sl.atr(m)}


def sharpe(net: pd.Series) -> float:
    return pt.sharpe(net) if net.std() > 0 else 0.0


def describe(r: sl.Result) -> dict:
    net = r.net.loc[START:END]
    curve = (1 + net).cumprod()
    months = (1 + net).groupby(net.index.to_period("M")).prod() - 1
    return {"sharpe": sharpe(net), "h1": sharpe(net.loc[:SPLIT]), "h2": sharpe(net.loc[SPLIT:].iloc[1:]),
            "monthly": float(curve.iloc[-1] ** (1 / len(months)) - 1) if (curve > 0).all() else None,
            "worst_month": float(months.min()), "positive_months": float((months > 0).mean()),
            "max_drawdown": float((curve / curve.cummax() - 1).min()),
            "turnover_per_week": float(r.turnover.loc[START:END].mean() * 7),
            "by_year": {str(y): float((1 + g).prod() - 1) for y, g in net.groupby(net.index.year)}}


def simulate(m: dict, cfg: dict, size: float = 1.0, cost: float = 1.0) -> sl.Result:
    score = sl.combine([m["scores"][s] for s in cfg["signals"]])
    w = sl.weights(m["close"], m["eligible"], score) * size
    if cfg.get("btc200"):
        w = sl.btc_filter(w, m["close"]["BTCUSDT"])
    rules = {k: cfg[k] for k in ("stop", "target", "trail", "brake", "band") if k in cfg}
    return sl.simulate(m, w, m["atr"], cost=pt.COST_PER_LEG * cost, stop_slip=sl.STOP_SLIP * cost, **rules)


def pick_start(singles: dict) -> str:
    steady = {k: v for k, v in singles.items() if min(v["h1"], v["h2"]) > 0}
    if steady:
        return max(steady, key=lambda k: steady[k]["sharpe"])
    return max(singles, key=lambda k: min(singles[k]["h1"], singles[k]["h2"]))


def climb(current, steps, change, run, log: list):
    """Try each step on top of the current setup; keep it only if the rule says so."""
    best = run(current)
    for step in steps:
        setup = change(current, step)
        got = run(setup)
        ok = sl.accepted(best, got)
        log.append({"step": step if isinstance(step, str) else step[0], "setup": setup,
                    "accepted": ok, **got})
        if ok:
            current, best = setup, got
    return current, best


def _random_sharpe(seed: int) -> float:
    m = DATA
    rng = np.random.default_rng(seed)
    score = sl.rank_score(pd.DataFrame(rng.random(m["close"].shape), m["close"].index, m["close"].columns),
                          sl._members(m["eligible"]))
    r = sl.simulate(m, sl.weights(m["close"], m["eligible"], score), None)
    return sharpe(r.net.loc[START:END])


def sizes_for(m: dict, cfg: dict, goals=(0.07, 0.10)) -> dict:
    """Smallest size multiple that reaches each monthly goal, and what it costs."""
    rows = {x: describe(simulate(m, cfg, size=float(x))) for x in (1, 2, 3, 4, 6, 8, 10, 15, 20)}
    curve = {str(x): {k: r[k] for k in ("monthly", "max_drawdown", "worst_month")} for x, r in rows.items()}
    first = {str(g): next((x for x, r in rows.items() if r["monthly"] is not None and r["monthly"] >= g), None)
             for g in goals}
    return {"curve": curve, "first_size_reaching": first}


def study(m: dict) -> dict:
    m["scores"] = {s: sl.scores(s, m, m["eligible"]) for s in sl.SIGNALS}

    def run(cfg):
        return describe(simulate(m, cfg))

    singles = {s: run({"signals": [s]}) for s in sl.SIGNALS}
    start = pick_start(singles)
    rest = sorted((s for s in sl.SIGNALS if s != start), key=lambda s: -singles[s]["sharpe"])
    log: list = []
    cfg, _ = climb({"signals": [start]}, rest,
                   lambda c, s: c | {"signals": c["signals"] + [s]}, run, log)
    cfg, _ = climb(cfg, [(f"SL{k}", {"stop": k}) for k in (2, 3, 4)], lambda c, s: c | s[1], run, log)
    cfg, _ = climb(cfg, [("TP2", {"target": 2}), ("TP4", {"target": 4}), ("TRAIL", {"trail": True})],
                   lambda c, s: {"stop": 3} | c | s[1], run, log)
    cfg, final = climb(cfg, [("DD", {"brake": 0.10}), ("BTC200", {"btc200": True}), ("BAND", {"band": 0.25})],
                       lambda c, s: c | s[1], run, log)
    trials = [v["sharpe"] for v in singles.values()] + [x["sharpe"] for x in log]
    assert len(trials) == MAX_TRIALS
    DATA.update(m)
    with ProcessPoolExecutor(4) as pool:           # forked workers share DATA
        luck = np.array(list(pool.map(_random_sharpe, range(RANDOM_RUNS), chunksize=10)))
    draws = np.random.default_rng(1).choice(luck, size=(10_000, MAX_TRIALS)).max(axis=1)
    net = simulate(m, cfg).net.loc[START:END]
    sd = float(np.std(trials, ddof=1))
    return {"family": FAMILY, "k": len(trials), "singles": singles, "start": start, "ladder": log,
            "final": {"setup": cfg, **final},
            "final_double_cost": describe(simulate(m, cfg, cost=2.0)),
            "lb95_mean_daily": pt.block_bootstrap_lb(net),
            "deflated_sharpe_probability": sl.deflated_sharpe(net, len(trials), sd),
            "expected_best_of_worthless_trials": sl.expected_best_sharpe(len(trials), sd),
            "random_signals": {"runs": RANDOM_RUNS, "mean": float(luck.mean()), "sd": float(luck.std(ddof=1)),
                               "best_of_24_mean": float(draws.mean()),
                               "best_of_24_p95": float(np.quantile(draws, 0.95))},
            "goal": sizes_for(m, cfg)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--panel", default="cache/archive_panel/futures_2020-08_2023-08")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    report = study(load(Path(a.panel)))
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")

    def line(name, r, mark=""):
        month = "ruin" if r["monthly"] is None else f"{r['monthly']:+.2%}"
        print(f"{name:8} {mark:4} Sharpe {r['sharpe']:+.2f} ({r['h1']:+.2f}/{r['h2']:+.2f}) "
              f"month {month} DD {r['max_drawdown']:.0%} turn {r['turnover_per_week']:.2f}")

    for k, r in report["singles"].items():
        line(k, r)
    for r in report["ladder"]:
        line(r["step"], r, "OK" if r["accepted"] else "-")
    for k in ("final", "final_double_cost"):
        line(k[:8], report[k])
    print(json.dumps({k: v for k, v in report.items()
                      if k not in ("singles", "ladder", "final", "final_double_cost")}, indent=1))
    print(report["final"]["setup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
