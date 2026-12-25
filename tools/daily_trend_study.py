"""Daily trend following on the ten live symbols, measured offline (2026-12-25).

Contract: docs/research/2026-12-25-daily-trend-spec.md (section refs "§" are to that file).
Two rules on daily closes (30-day time-series momentum, EMA 10/50), gated on two windows
the hypothesis has not seen. Reuses position, cost and statistics helpers from
``tools/six_strategy_study.py``. No orders, no live state, no strategy code for the engine.

    python tools/daily_trend_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --out out/daily_trend

``--out PREFIX`` writes PREFIX.json and PREFIX.md. The windows are fixed by the spec; bars
that open on or after 2026-06-08 (the holdout) are dropped before anything is computed,
unless ``--open-holdout`` is given (docs/research/2026-12-25-daily-trend-holdout-spec.md).

Choices the spec leaves open (fixed before any run):
- a daily return is booked on the day it is earned (the bar's open day), so window A holds
  the days 2021-01-01..2021-12-31 and window B 2025-06-01..2026-06-07;
- the trade made at a day's close and its cost are booked on that day;
- funding is three stamps per day on the gross position held through the day;
- entries, per-symbol net and quarters are counted over A and B together;
- Sharpe = mean / std (ddof 1) of daily net returns times sqrt(365).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Optional, Sequence

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.edge_gate import (  # noqa: E402
    BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED, FAMILY_ALPHA, day_bootstrap_lb,
)
from tools import six_strategy_study as ss  # noqa: E402

FAMILY = "daily-trend_1d_10sym_OOS-2021_2025-06-01_2026-06-08"       # §0
SPEC_PATH = "docs/research/2026-12-25-daily-trend-spec.md"
WINDOWS = {"A": ("2021-01-01", "2022-01-01"),                         # §0 gate
           "B": ("2025-06-01", "2026-06-08"),                         # §0 gate
           "seen": ("2022-01-01", "2025-06-01")}                      # §0 descriptive only
GATE_END = WINDOWS["B"][1]
HOLDOUT = ("2026-06-08", "2026-12-06")   # holdout spec: days 2026-06-08..2026-12-05, read once
HOLDOUT_SPEC_PATH = "docs/research/2026-12-25-daily-trend-holdout-spec.md"
NAMES = {"D1": "Time-series momentum 30d", "D2": "EMA 10/50"}         # §2
VARIANTS_K = len(NAMES)
STAMPS_PER_DAY = 3               # §1.2
MIN_SHARPE = 1.0                 # §3.3
MIN_POS_QUARTERS = 0.60          # §3.4
MIN_ENTRIES = 50                 # §3.5
MIN_POS_SYMBOLS = 6              # §3.6


def tsmom_pos(c: np.ndarray, k: int = 30) -> np.ndarray:
    """D1: sign(P_t / P_{t-k} - 1), flat for the first k bars."""
    p = np.zeros(len(c))
    p[k:] = np.sign(c[k:] / c[:-k] - 1)
    return p


def daily_net(pos: np.ndarray, closes: pd.DataFrame, costs: ss.Costs) -> dict:
    """``pos[t, i]`` in {-1, 0, 1}: symbol i's position decided at the close of day t.
    Returns daily gross / net on unit capital (each symbol 1/n) and per-symbol net."""
    c = closes.to_numpy(dtype=float)
    n = c.shape[1]
    prev = np.vstack([np.zeros((1, n)), pos[:-1]])
    ret = np.vstack([np.zeros((1, n)), c[1:] / c[:-1] - 1])
    gross = prev * ret
    net = gross - np.abs(pos - prev) * costs.side - np.abs(prev) * costs.funding
    short = [s.split("/")[0] for s in closes.columns]
    return {"gross": pd.Series(gross.mean(axis=1), index=closes.index),
            "net": pd.Series(net.mean(axis=1), index=closes.index),
            "per_symbol": pd.DataFrame(net, index=closes.index, columns=short)}


def _between(s, lo: str, hi: str):
    return s[(s.index >= pd.Timestamp(lo)) & (s.index < pd.Timestamp(hi))]


def _window(s, name: str):
    return _between(s, *WINDOWS[name])


def _summary(net: pd.Series, gross: pd.Series) -> dict:
    sd = float(net.std(ddof=1))
    eq = net.cumsum()
    return {"days": int(len(net)), "gross_total": float(gross.sum()),
            "net_total": float(net.sum()),
            "sharpe": float(net.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0,
            "max_drawdown": float((eq - eq.cummax().clip(lower=0)).min())}


def pregate(net_a: pd.Series, net_b: pd.Series, entries: int, per_symbol: Dict[str, float]) -> dict:
    """§3 on the pooled A + B daily net series."""
    net = pd.concat([net_a, net_b])
    sd = float(net.std(ddof=1))
    sharpe = float(net.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0
    lb = day_bootstrap_lb(pd.DatetimeIndex(net.index), net.to_numpy(dtype=float),
                          FAMILY_ALPHA / VARIANTS_K, BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED)
    q = net.groupby(net.index.to_period("Q")).sum()
    share = float((q > 0).mean())
    pos_syms = sum(v > 0 for v in per_symbol.values())
    a, b = float(net_a.sum()), float(net_b.sum())
    crit = {
        "net_a_and_b": ss._crit([a, b], "net > 0 in window A and in window B", min(a, b) > 0),
        "bootstrap_lb": ss._crit(lb, f"> 0 (one-sided {FAMILY_ALPHA}/{VARIANTS_K}, days)",
                                 lb is not None and lb > 0),
        "sharpe": ss._crit(sharpe, f">= {MIN_SHARPE}", sharpe >= MIN_SHARPE),
        "positive_quarters": ss._crit(share, f">= {MIN_POS_QUARTERS} of {len(q)} quarters",
                                      share >= MIN_POS_QUARTERS),
        "entries": ss._crit(entries, f">= {MIN_ENTRIES}", entries >= MIN_ENTRIES),
        "positive_symbols": ss._crit(pos_syms, f">= {MIN_POS_SYMBOLS} of {len(per_symbol)}",
                                     pos_syms >= MIN_POS_SYMBOLS),
    }
    return {"days": int(len(net)), "net_total": a + b, "sharpe": sharpe,
            "quarterly_net": {str(k): float(v) for k, v in q.items()}, "criteria": crit,
            "verdict": "PASS" if all(c["passed"] for c in crit.values()) else "FAIL"}


def holdout_read(outs: Dict[str, dict], hold: dict) -> dict:
    """Holdout spec: a variant STANDS when it nets > 0, beats buy and hold, and is net
    positive on >= 6 symbols over the holdout days."""
    bh = _summary(_between(hold["net"], *HOLDOUT), _between(hold["gross"], *HOLDOUT))
    variants = {}
    for v, out in outs.items():
        k = _summary(_between(out["net"], *HOLDOUT), _between(out["gross"], *HOLDOUT))
        per = {s: float(_between(out["per_symbol"][s], *HOLDOUT).sum()) / out["per_symbol"].shape[1]
               for s in out["per_symbol"].columns}
        pos_syms = sum(x > 0 for x in per.values())
        crit = {"net_positive": ss._crit(k["net_total"], "> 0", k["net_total"] > 0),
                "beats_buy_and_hold": ss._crit([k["net_total"], bh["net_total"]],
                                               "variant net > buy-and-hold net",
                                               k["net_total"] > bh["net_total"]),
                "positive_symbols": ss._crit(pos_syms, f">= {MIN_POS_SYMBOLS} of {len(per)}",
                                             pos_syms >= MIN_POS_SYMBOLS)}
        variants[v] = {"summary": k, "per_symbol_net": per, "criteria": crit,
                       "verdict": "STANDS" if all(c["passed"] for c in crit.values()) else "FAILS"}
    stands = [v for v, x in variants.items() if x["verdict"] == "STANDS"]
    return {"window": list(HOLDOUT), "spec": HOLDOUT_SPEC_PATH, "buy_and_hold": bh,
            "variants": variants,
            "verdict": (f"STANDS ({', '.join(stands)}): shadow observation only, not a live "
                        f"candidate" if stands else "CLOSED (no variant stands in the holdout)")}


def run_study(closes: pd.DataFrame, costs: ss.Costs, open_holdout: bool = False) -> dict:
    """``closes``: daily closes, index = bar open day (UTC, naive), one column per symbol."""
    closes = closes[closes.index < pd.Timestamp(HOLDOUT[1] if open_holdout else GATE_END)]
    c = closes.to_numpy(dtype=float)
    cols = range(c.shape[1])
    rules = {"D1": np.column_stack([tsmom_pos(c[:, i]) for i in cols]),
             "D2": np.column_stack([ss.trend_pos(c[:, i], 10, 50) for i in cols])}
    in_gate = np.zeros(len(closes), dtype=bool)
    for w in ("A", "B"):
        lo, hi = (pd.Timestamp(x) for x in WINDOWS[w])
        in_gate |= (closes.index >= lo) & (closes.index < hi)
    variants, outs = {}, {}
    for v, pos in rules.items():
        out = outs[v] = daily_net(pos, closes, costs)
        prev = np.vstack([np.zeros((1, pos.shape[1])), pos[:-1]])
        new = (pos != 0) & (np.sign(pos) != np.sign(prev))
        per = {s: float(out["per_symbol"][s][in_gate].sum()) / pos.shape[1]
               for s in out["per_symbol"].columns}
        variants[v] = {
            "name": NAMES[v],
            "windows": {w: _summary(_window(out["net"], w), _window(out["gross"], w))
                        for w in WINDOWS},
            "per_symbol_net_gate": per,
            "gate": pregate(_window(out["net"], "A"), _window(out["net"], "B"),
                            int(new[in_gate].sum()), per)}
    hold = daily_net(np.ones_like(c), closes, ss.Costs(0.0, costs.funding))
    passed = any(x["gate"]["verdict"] == "PASS" for x in variants.values())
    rep = {"family_verdict": "PASS" if passed else
           "CLOSED (no variant passed the gate; spec §3)", "variants": variants,
           "buy_and_hold": {w: _summary(_window(hold["net"], w), _window(hold["gross"], w))
                            for w in WINDOWS}}
    if open_holdout:
        rep["holdout"] = holdout_read(outs, hold)
    return rep


def render_markdown(rep: dict) -> str:
    m, pct = rep["meta"], ss._pct
    out = [f"# Daily trend following: {rep['family_verdict']}", "",
           f"- family `{m['family']}`, spec `{m['spec']}`, git `{m['git_sha']}`",
           f"- symbols: {', '.join(m['symbols'])}; first bar {m['first_bar']}, last bar {m['last_bar']}",
           f"- cost: {m['cost']}", "",
           "| id | rule | window | days | gross | net | Sharpe | max DD |",
           "|---|---|---|---|---|---|---|---|"]
    rows = [(v, x["name"], x["windows"]) for v, x in rep["variants"].items()]
    rows.append(("-", "Equal-weight buy and hold (funding only)", rep["buy_and_hold"]))
    for v, name, wins in rows:
        for w, k in wins.items():
            out.append(f"| {v} | {name} | {w}{' (descriptive)' if w == 'seen' else ''} | {k['days']} | "
                       f"{pct(k['gross_total'])} | {pct(k['net_total'])} | {k['sharpe']:+.2f} | "
                       f"{pct(k['max_drawdown'])} |")
    for v, x in rep["variants"].items():
        g = x["gate"]
        out += ["", f"## {v} {x['name']}: {g['verdict']}", "",
                f"- pooled A + B: {g['days']} days, net {pct(g['net_total'])}, Sharpe {g['sharpe']:+.2f}"]
        out += [f"- {name}: {c['value']} ({c['rule']}) -> {'PASS' if c['passed'] else 'FAIL'}"
                for name, c in g["criteria"].items()]
        out.append("- quarterly net: " + ", ".join(f"{q} {pct(r)}"
                                                    for q, r in g["quarterly_net"].items()))
        out.append("- per symbol net (A + B): " + ", ".join(
            f"{s} {pct(r)}" for s, r in x["per_symbol_net_gate"].items()))
    if "holdout" in rep:
        h = rep["holdout"]
        out += ["", f"## Holdout {h['window'][0]} .. {h['window'][1]} (exclusive): {h['verdict']}", "",
                "| id | days | gross | net | Sharpe | max DD | verdict |", "|---|---|---|---|---|---|---|"]
        for v, x in list(h["variants"].items()) + [("buy and hold", {"summary": h["buy_and_hold"],
                                                                      "verdict": "-"})]:
            k = x["summary"]
            out.append(f"| {v} | {k['days']} | {pct(k['gross_total'])} | {pct(k['net_total'])} | "
                       f"{k['sharpe']:+.2f} | {pct(k['max_drawdown'])} | {x['verdict']} |")
        for v, x in h["variants"].items():
            out += ["", f"- {v}: " + "; ".join(
                f"{n} {c['value']} -> {'PASS' if c['passed'] else 'FAIL'}"
                for n, c in x["criteria"].items()),
                f"- {v} per symbol net: " + ", ".join(f"{s} {pct(r)}"
                                                       for s, r in x["per_symbol_net"].items())]
    return "\n".join(out) + "\n"


def cmd_run(args) -> int:
    import yaml

    from backtest.costs import cost_model_from_config
    from data.cache import OHLCVCache
    from tools.choch_ob_event_study import git_sha

    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    symbols = args.symbols or list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))
    cache = OHLCVCache(Path(args.cache_dir))
    cols = {}
    for s in symbols:
        df = cache.get(s, "1d")
        if df is None or df.empty:
            print(f"refused: no cached 1d data for {s}", file=sys.stderr)
            return 2
        cols[s] = df["close"]
    closes = pd.concat(cols, axis=1, join="inner").sort_index()
    if closes.index.tz is not None:
        closes.index = closes.index.tz_convert("UTC").tz_localize(None)
    end = pd.Timestamp(HOLDOUT[1] if args.open_holdout else GATE_END)
    closes = closes[closes.index < end]
    if closes.index[0] > pd.Timestamp("2020-10-15") or closes.index[-1] < end - pd.Timedelta("1D"):
        print(f"refused: 1d cache covers {closes.index[0]}..{closes.index[-1]}", file=sys.stderr)
        return 2
    cm = cost_model_from_config(config)
    costs = ss.Costs((cm.commission_pct + ss.SLIP_PCT) / 100,
                     STAMPS_PER_DAY * cm.funding_pct_per_8h / 100)
    meta = {"family": FAMILY, "spec": SPEC_PATH, "git_sha": git_sha(), "config": args.config,
            "symbols": sorted(symbols), "windows": WINDOWS, "first_bar": str(closes.index[0]),
            "last_bar": str(closes.index[-1]), "bars": int(len(closes)),
            "gaps": int((closes.index.to_series().diff() > pd.Timedelta("1D")).sum()),
            "cost": f"{costs.side * 100:.2f}% of traded notional per side, funding "
                    f"{costs.funding * 100:.2f}%/day on gross open notional",
            "variants_tried": VARIANTS_K, "holdout_opened": bool(args.open_holdout)}
    rep = {"meta": meta, **run_study(closes, costs, args.open_holdout)}
    prefix = Path(args.out)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    prefix.with_suffix(".md").write_text(render_markdown(rep), encoding="utf-8")
    print(f"family verdict: {rep['family_verdict']}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the pre-registered study over cached 1d history")
    r.add_argument("--config", default="configs/config.phase2_1k.yaml")
    r.add_argument("--cache-dir", default="cache/ohlcv", help="OHLCVCache root")
    r.add_argument("--symbols", nargs="*", help="default: config engine.smc_v2_symbols")
    r.add_argument("--out", required=True, help="output prefix (writes .json and .md)")
    r.add_argument("--open-holdout", action="store_true",
                   help=f"also read the holdout {HOLDOUT[0]}..{HOLDOUT[1]} (once; holdout spec)")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
