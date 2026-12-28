"""Pre-registered study of listings, order flow and open interest. Sends no orders.

    python tools/new_information_study.py fetch
    python tools/new_information_study.py run --out docs/research/outputs/2026-12-27-new-information/dev.json

Spec: docs/research/2026-12-27-new-information-spec.md. Development window only.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest import new_information as ni  # noqa: E402
from backtest import portfolio_trend as pt  # noqa: E402
from backtest import strategy_ladder as sl  # noqa: E402
from tools import binance_archive_panel as ap  # noqa: E402
from tools import strategy_ladder_study as ladder  # noqa: E402

FAMILY = "new-information_1d_DEV-2021-03-01_2023-08-30"
ALL_TRIALS = 33
LADDER = REPO / "docs/research/outputs/2026-12-27-strategy-ladder/dev.json"
PANEL = Path("cache/archive_panel/futures_2020-08_2023-08")
FLOW = Path("cache/archive_flow/futures_2021-02_2023-08")
METRICS = Path("cache/archive_flow/metrics_sundays.parquet")
NEW = REPO / "docs/research/outputs/2026-12-27-new-information/dev.json"
COMBINED = REPO / "docs/research/outputs/2026-12-27-combined-portfolio/dev.json"
SEALED = ("2023-09-01", "2026-05-31")
SEALED_PANELS = [Path("cache/archive_sealed") / f"futures_{a}_{b}" for a, b in
                 (("2023-03", "2024-03"), ("2024-04", "2025-04"), ("2025-05", "2026-05"))]
LOOK = ("2026-06-01", "2026-11-30")
NEW_CRYPTO = REPO / "docs/research/portfolio_shadow_new_crypto.txt"
LATE = ("2021-12-19", "2022-10-31")       # first scored day and split of N4 and N5


def reading(symbol: str, day: str, get=ap.fetch) -> tuple[float, float] | None:
    """Open interest in coins and long/short account ratio, last row of the day."""
    d = ap.read_zip(f"data/futures/um/daily/metrics/{symbol}/{symbol}-metrics-{day}.zip", get)
    if d is None or d.empty:
        return None
    last = d.sort_values("create_time").iloc[-1]
    return float(last["sum_open_interest"]), float(last["count_long_short_ratio"])


def fetch() -> None:
    close, volume = (pd.read_parquet(PANEL / f"{f}.parquet") for f in ("close", "quote_volume"))
    el = pt.universe(close, volume).loc[ladder.START:ladder.END]
    names = sorted(el.columns[el.any()])
    ap.main(["--market", "futures", "--start", "2021-02", "--end", "2023-08", "--only", ",".join(names),
             "--out", str(FLOW.parent)])
    sundays = pd.date_range("2021-12-05", ladder.END, freq="W-SUN")
    jobs = [(s, d) for s in names for d in sundays if not np.isnan(close.at[d, s])]
    with ThreadPoolExecutor(64) as pool:
        rows = list(pool.map(lambda j: reading(j[0], str(j[1].date())), jobs))
    got = [(d, s, *r) for (s, d), r in zip(jobs, rows) if r is not None]
    pd.DataFrame(got, columns=["day", "symbol", "oi", "ratio"]).to_parquet(METRICS)
    print(f"{len(got)} of {len(jobs)} Sunday readings")


def score_window(r: sl.Result, start: str, split: str, end: str = ladder.END) -> dict:
    net = r.net.loc[start:end]
    curve = (1 + net).cumprod()
    months = len(net) * 12 / pt.YEAR
    return {"days": len(net), "sharpe": ladder.sharpe(net), "h1": ladder.sharpe(net.loc[:split]),
            "h2": ladder.sharpe(net.loc[net.index > split]),
            "monthly": float(curve.iloc[-1] ** (1 / months) - 1) if (curve > 0).all() else None,
            "total": float(net.sum()), "max_drawdown": float((curve / curve.cummax() - 1).min()),
            "turnover_per_week": float(r.turnover.loc[start:end].mean() * 7),
            "without_best": ni.without_best(r.by_symbol.loc[start:end]),
            "by_year": {str(y): float(g.sum()) for y, g in net.groupby(net.index.year)}}


def verdict(d: dict, double_cost_total: float) -> dict:
    checks = {"sharpe_at_least_1": d["sharpe"] >= 1.0, "both_halves_positive": min(d["h1"], d["h2"]) > 0,
              "dsr_at_least_0.90": d["dsr"] >= 0.90, "positive_at_double_cost": double_cost_total > 0,
              "positive_without_best": d["without_best"] > 0}
    return {"checks": checks, "candidate": all(checks.values())}


def average(parts: list[sl.Result]) -> sl.Result:
    """Equal capital in each part."""
    mean = lambda xs: sum(xs) / len(parts)
    return sl.Result(mean([p.net for p in parts]), mean([p.by_symbol for p in parts]),
                     mean([p.turnover for p in parts]))


def size_curve(net: pd.Series, sizes=(1, 2, 3, 4, 5, 6, 8, 10)) -> dict:
    """Monthly return and drawdown when every position is ``x`` times larger."""
    out = {}
    for x in sizes:
        curve = (1 + x * net).cumprod()
        alive = bool((1 + x * net > 0).all())
        out[str(x)] = {"monthly": float(curve.iloc[-1] ** (pt.YEAR / 12 / len(net)) - 1) if alive else None,
                       "max_drawdown": float((curve / curve.cummax() - 1).min()) if alive else -1.0}
    return out


def taker_signal(m: dict, folder: Path = FLOW) -> pd.DataFrame:
    members = sl._members(m["eligible"])
    flow = {f: pd.read_parquet(folder / f"{f}.parquet").loc[:m["close"].index[-1]].reindex(columns=m["close"].columns)
            for f in ("taker_buy_quote", "quote_volume")}
    taker = ni.taker_score(flow["taker_buy_quote"], flow["quote_volume"],
                           members.reindex(flow["quote_volume"].index)).reindex(m["close"].index)
    return taker


def portfolio(m: dict, archive_start: str, folder: Path = FLOW, last_listing: str | None = None):
    """Runner for the parts of P1; its argument multiplies every cost."""
    listed = ni.listing_weights(m["close"], 30, archive_start=archive_start, last_listing=last_listing)
    plan = {"N1": (listed, {"band": 0.25}),
            "N3": (sl.weights(m["close"], m["eligible"], taker_signal(m, folder)), {}),
            "S4": (sl.weights(m["close"], m["eligible"], sl.scores("S4", m, m["eligible"])), {"stop": 2})}
    return lambda x: {n: sl.simulate(m, w, m["atr"], cost=pt.COST_PER_LEG * x, stop_slip=sl.STOP_SLIP * x, **k)
                      for n, (w, k) in plan.items()}


def sealed_verdict(d: dict, dev_sharpe: float) -> dict:
    checks = {"lower_bound_positive": d["lb95"] > 0, "sharpe_at_least_half_of_dev": d["sharpe"] >= dev_sharpe / 2,
              "positive_without_best": d["without_best"] > 0}
    return {"checks": checks, "verdict": "PASS" if all(checks.values()) else "FAIL"}


def open_sealed(out: Path) -> int:
    """The one read of the sealed window for P1 (spec appendix)."""
    if out.exists():
        print("refused: the sealed window is read once", file=sys.stderr)
        return 3
    first, last = SEALED
    raw = [{f: pd.read_parquet(d / f"{f}.parquet") for f in ap.FIELDS} for d in SEALED_PANELS]
    m = {f: pd.concat([x[f] for x in raw]).loc[:last] for f in ap.FIELDS}
    whole_dir = SEALED_PANELS[0].parent / "sealed_whole"
    whole_dir.mkdir(exist_ok=True)
    for f in ("taker_buy_quote", "quote_volume"):
        m[f].to_parquet(whole_dir / f"{f}.parquet")
    m |= {"eligible": pt.universe(m["close"], m["quote_volume"]), "atr": sl.atr(m)}
    run = portfolio(m, "2023-03-01", whole_dir, last_listing="2026-01-31")
    parts, twice = run(1), average(list(run(2).values()))
    whole = average(list(parts.values()))
    net, middle = whole.net.loc[first:last], "2025-01-15"
    d = score_window(whole, first, middle, last)
    d |= {"lb95": pt.block_bootstrap_lb(net), "double_cost_total": float(twice.net.loc[first:last].sum()),
          "size_curve": size_curve(net),
          "by_quarter": {str(q): float(g.sum()) for q, g in net.groupby(net.index.to_period("Q"))}}
    dev = json.loads(COMBINED.read_text(encoding="utf-8"))["P1"]["sharpe"]
    first_day = m["close"].apply(pd.Series.first_valid_index)
    report = {"window": SEALED, "P1": d, **sealed_verdict(d, dev),
              "symbols": int(m["close"].shape[1]),
              "listings": int(((first_day > first) & (first_day <= "2026-01-31")).sum()),
              "parts": {n: score_window(r, first, middle, last) for n, r in parts.items()}}
    text = json.dumps(report, indent=1)
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def look_verdict(d: dict) -> str:
    return "ELIMINATED" if d["compounded"] <= 0 or d["max_drawdown"] <= -0.35 else "STANDS"


def kept_columns(old, new, crypto: set[str]) -> list[str]:
    """Known contracts plus the new ones on the reviewed crypto list."""
    return sorted(set(old) | (set(new) & crypto))


def look(out: Path) -> int:
    """The one 180-day look on 2026-06..2026-11 (portfolio-shadow spec, appendix)."""
    if out.exists():
        print("refused: the window is read once", file=sys.stderr)
        return 3
    first, last = LOOK
    folders = [SEALED_PANELS[-1], SEALED_PANELS[-1].parent / "futures_2026-06_2026-11"]
    raw = [{f: pd.read_parquet(d / f"{f}.parquet") for f in ap.FIELDS} for d in folders]
    lines = NEW_CRYPTO.read_text(encoding="utf-8").splitlines()
    crypto = {x.strip() for x in lines if x.strip() and not x.startswith("#")}
    names = kept_columns(raw[0]["close"].columns, raw[1]["close"].columns, crypto)
    m = {f: pd.concat([x[f] for x in raw]).loc[:last].reindex(columns=names) for f in ap.FIELDS}
    whole_dir = SEALED_PANELS[0].parent / "look_whole"
    whole_dir.mkdir(exist_ok=True)
    for f in ("taker_buy_quote", "quote_volume"):
        m[f].to_parquet(whole_dir / f"{f}.parquet")
    m |= {"eligible": pt.universe(m["close"], m["quote_volume"]), "atr": sl.atr(m)}
    run = portfolio(m, "2025-05-01", whole_dir)
    results = run(1)
    results = {"P1": average(list(results.values())), **results}
    report = {"window": LOOK, "symbols": len(names)}
    for n, r in results.items():
        net = r.net.loc[first:last]
        report[n] = score_window(r, first, "2026-08-31", last) | {
            "compounded": float((1 + net).prod() - 1), "size_curve": size_curve(net),
            "by_month": {str(k): float((1 + g).prod() - 1) for k, g in net.groupby(net.index.to_period("M"))}}
    report["double_cost_total"] = float(average(list(run(2).values())).net.loc[first:last].sum())
    report["verdict"] = {n: look_verdict(report[n]) for n in ("P1", "N3")}
    text = json.dumps(report, indent=1)
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def combined(m: dict) -> dict:
    """P1 of docs/research/2026-12-27-combined-portfolio-spec.md."""
    run = portfolio(m, "2020-08-01")
    parts = run(1)
    whole = average(list(parts.values()))
    d = score_window(whole, ladder.START, ladder.SPLIT)
    old = json.loads(LADDER.read_text(encoding="utf-8"))
    new = json.loads(NEW.read_text(encoding="utf-8"))["variants"]
    trials = [v["sharpe"] for v in [*old["singles"].values(), *old["ladder"], *new.values(), d]]
    net = whole.net.loc[ladder.START:ladder.END]
    d["dsr"] = sl.deflated_sharpe(net, ALL_TRIALS + 1, float(np.std(trials, ddof=1)))
    twice = float(average(list(run(2).values())).net.loc[ladder.START:ladder.END].sum())
    d |= {"double_cost_total": twice, **verdict(d, twice), "lb95": pt.block_bootstrap_lb(net),
          "vol": float(net.std() * np.sqrt(pt.YEAR)), "size_curve": size_curve(net)}
    corr = pd.DataFrame({n: r.net.loc[ladder.START:ladder.END] for n, r in parts.items()}).corr()
    return {"family": "combined-portfolio_1d_DEV-2021-03-01_2023-08-30", "P1": d,
            "parts": {n: score_window(r, ladder.START, ladder.SPLIT) for n, r in parts.items()},
            "correlation": corr.round(2).to_dict()}


def run_all() -> dict:
    m = ladder.load(PANEL)
    members = sl._members(m["eligible"])
    taker = taker_signal(m)
    wide = pd.read_parquet(METRICS).pivot(index="day", columns="symbol")
    wide = wide.where(wide > 0)
    by_score = lambda s: sl.weights(m["close"], m["eligible"], s)
    listing = lambda hold: ni.listing_weights(m["close"], hold, archive_start="2020-08-01")
    early, late = (ladder.START, ladder.SPLIT), LATE
    plan = {"N1": (listing(30), early, 0.25), "N2": (listing(90), early, 0.25), "N3": (by_score(taker), early, 0.0),
            "N4": (by_score(ni.weekly_score(-ni.weekly_growth(wide["oi"]), members)), late, 0.0),
            "N5": (by_score(ni.weekly_score(-wide["ratio"], members)), late, 0.0)}
    sim = lambda name, x: sl.simulate(m, plan[name][0], None, band=plan[name][2], cost=pt.COST_PER_LEG * x)
    results = {n: sim(n, 1) for n in plan}
    out = {n: score_window(r, *plan[n][1]) for n, r in results.items()}
    old = json.loads(LADDER.read_text(encoding="utf-8"))
    trials = [v["sharpe"] for v in [*old["singles"].values(), *old["ladder"], *out.values()]]
    sd = float(np.std(trials, ddof=1))
    for n, d in out.items():
        net = results[n].net.loc[plan[n][1][0]:ladder.END]
        d["dsr"] = sl.deflated_sharpe(net, ALL_TRIALS, sd)
        twice = float(sim(n, 2).net.loc[plan[n][1][0]:ladder.END].sum())
        d |= {"double_cost_total": twice, **verdict(d, twice)}
    corr = pd.DataFrame({n: r.net.loc[LATE[0]:ladder.END] for n, r in results.items()}).corr()
    return {"family": FAMILY, "k": len(plan), "all_trials": ALL_TRIALS, "trial_sd": sd, "variants": out,
            "correlation": corr.round(2).to_dict()}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=("fetch", "run", "combine", "open", "look"))
    p.add_argument("--out")
    a = p.parse_args(argv)
    if a.stage == "fetch":
        fetch()
        return 0
    if a.stage == "look":
        return look(Path(a.out))
    if a.stage == "open":
        return open_sealed(Path(a.out))
    if a.stage == "combine":
        report = combined(ladder.load(PANEL))
        text = json.dumps(report, indent=1)
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0
    report = run_all()
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    for n, d in report["variants"].items():
        print(n, json.dumps({k: round(v, 3) if isinstance(v, float) else v for k, v in d.items()}))
    print(report["correlation"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
