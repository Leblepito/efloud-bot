"""Six classic algorithmic strategies and two syntheses, measured offline (2026-12-25).

Contract: docs/research/2026-12-25-six-classic-strategies-spec.md (section refs "§" are to
that file). Momentum, mean reversion, trend following, pairs, breakout, grid martingale,
an equal-weight blend and a regime switch, on 1h closes of the ten live symbols. No orders,
no live state, no strategy code for the engine.

    python tools/six_strategy_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --start 2022-01-01 --end 2025-06-01 --out out/six_is

``--out PREFIX`` writes PREFIX.json and PREFIX.md. ``--start`` / ``--end`` are UTC, ``--end``
exclusive (bars closing after it are never read); earlier bars are warm-up only.

Choices the spec leaves open (fixed before any run):
- a bar belongs to the window when its CLOSE is in (start, end]; its return is earned by
  the position decided at the previous close, its turnover is the trade made at its close;
- funding is charged on the gross position held INTO a bar that closes on 00/08/16 UTC;
- rolling statistics use the population standard deviation (ddof 0);
- S1 ties are broken by column order; S4 weights are fixed for the life of a trade;
- S6 cycle returns are on unit capital = the full ladder at the first fill price, and the
  cycle statistics include warm-up cycles;
- Sharpe = mean / std (ddof 1) of daily net returns times sqrt(365);
- "halves" split the window's days in two by count; quarters are calendar quarters.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.edge_gate import (  # noqa: E402
    BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED, FAMILY_ALPHA, day_bootstrap_lb,
)

FAMILY = "six-classic_1h_10sym_IS-2022-01-01_2025-06-01"            # §0
SPEC_PATH = "docs/research/2026-12-25-six-classic-strategies-spec.md"
HOLDOUT_START = "2026-06-08"
H_MS = 3_600_000
NAMES = {"S1": "Momentum", "S2": "Mean reversion", "S3": "Trend following", "S4": "Pairs",
         "S5": "Breakout", "S6": "Grid martingale", "K1": "Equal weight S1-S5",
         "K2": "Regime switch S3/S2"}                                # §2
VARIANTS = tuple(NAMES)
VARIANTS_K = len(VARIANTS)
BLEND = ("S1", "S2", "S3", "S4", "S5")   # §2 K1
SLIP_PCT = 0.05                  # §1.3 per side, on top of the config commission
MIN_ENTRIES = 100                # §3.4
MIN_SHARPE = 1.0                 # §3.5
MIN_POS_QUARTERS = 0.60          # §3.3
ER_THRESHOLD = 0.30              # §2 K2


@dataclass(frozen=True)
class Costs:
    side: float      # fraction of traded notional per side
    funding: float   # fraction of gross open notional per 8h stamp


# ---- position rules (§2) -----------------------------------------------------------

def _ema(c: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(c).ewm(span=n, adjust=False).mean().to_numpy()


def trend_pos(c: np.ndarray, fast: int = 50, slow: int = 200) -> np.ndarray:
    """S3: sign(EMA_fast - EMA_slow), flat for the first ``slow`` bars."""
    p = np.sign(_ema(c, fast) - _ema(c, slow))
    p[:slow] = 0
    return p


def meanrev_pos(c: np.ndarray, n: int = 20, z_in: float = 2.0, stop_sigma: float = 3.0,
                max_bars: int = 48) -> np.ndarray:
    """S2: fade |z| >= z_in; exit at z = 0, at a loss of stop_sigma entry sigmas, or by time."""
    s = pd.Series(c)
    sd = s.rolling(n).std(ddof=0).to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (c - s.rolling(n).mean().to_numpy()) / sd
    out = np.zeros(len(c))
    pos, entry, sig, age = 0, 0.0, 0.0, 0
    for t in range(len(c)):
        if pos:
            age += 1
            if pos * z[t] >= 0 or pos * (c[t] - entry) <= -stop_sigma * sig or age >= max_bars:
                pos = 0
        elif z[t] <= -z_in or z[t] >= z_in:
            pos, entry, sig, age = (1 if z[t] < 0 else -1), c[t], sd[t], 0
        out[t] = pos
    return out


def breakout_pos(c: np.ndarray, n: int = 96, m: int = 48) -> np.ndarray:
    """S5: close beyond the previous n closes enters; beyond the previous m, against, exits."""
    s = pd.Series(c).shift(1)
    hi_n, lo_n = s.rolling(n).max().to_numpy(), s.rolling(n).min().to_numpy()
    hi_m, lo_m = s.rolling(m).max().to_numpy(), s.rolling(m).min().to_numpy()
    out = np.zeros(len(c))
    pos = 0
    for t in range(len(c)):
        if c[t] > hi_n[t]:
            pos = 1
        elif c[t] < lo_n[t]:
            pos = -1
        elif (pos > 0 and c[t] < lo_m[t]) or (pos < 0 and c[t] > hi_m[t]):
            pos = 0
        out[t] = pos
    return out


def momentum_weights(c: np.ndarray, close_ms: np.ndarray, k: int = 168, top: int = 3) -> np.ndarray:
    """S1: at each 00:00 UTC close rank P_t / P_{t-k} - 1; long the top, short the bottom."""
    w = np.zeros_like(c, dtype=float)
    cur = np.zeros(c.shape[1])
    for t in range(len(c)):
        if t >= k and close_ms[t] % (24 * H_MS) == 0:
            order = np.argsort(c[t] / c[t - k] - 1, kind="stable")
            cur = np.zeros(c.shape[1])
            cur[order[-top:]] = 1 / (2 * top)
            cur[order[:top]] = -1 / (2 * top)
        w[t] = cur
    return w


def pair_weights(la: np.ndarray, lb: np.ndarray, win: int = 720, z_in: float = 2.0,
                 z_stop: float = 4.0, max_bars: int = 336) -> Tuple[np.ndarray, np.ndarray]:
    """S4: spread ln A - beta ln B with a rolling beta; trade against |z| >= z_in."""
    a, b = pd.Series(la), pd.Series(lb)
    beta = (a.rolling(win).cov(b, ddof=0) / b.rolling(win).var(ddof=0)).to_numpy()
    sp = pd.Series(la - beta * lb)
    z = ((sp - sp.rolling(win).mean()) / sp.rolling(win).std(ddof=0)).to_numpy()
    wa, wb = np.zeros(len(la)), np.zeros(len(la))
    side, age, xa, xb = 0, 0, 0.0, 0.0
    for t in range(len(la)):
        if side:
            age += 1
            if not side * z[t] > 0 or abs(z[t]) >= z_stop or age >= max_bars:
                side = 0
        elif z_in <= abs(z[t]) < z_stop and 0.2 <= beta[t] <= 5:
            side, age = (1 if z[t] > 0 else -1), 0
            xa, xb = -side / (1 + beta[t]), side * beta[t] / (1 + beta[t])
        if side:
            wa[t], wb[t] = xa, xb
    return wa, wb


def martingale_pos(c: np.ndarray, step: float = 0.015, mult: int = 2, levels: int = 5,
                   tp: float = 0.005) -> Tuple[np.ndarray, List[dict]]:
    """S6: long grid, lot i = mult**i; exit above break-even, stop one step past the last
    level. Returns the position as a fraction of the full ladder and the closed cycles."""
    total = sum(mult ** i for i in range(levels))
    out, cycles = np.zeros(len(c)), []
    lots, cost, first, last, lvl = 0, 0.0, 0.0, 0.0, 0
    for t in range(len(c)):
        if not lots:
            lots, cost, first, last, lvl = 1, c[t], c[t], c[t], 1
        else:
            hit_tp = c[t] >= cost / lots * (1 + tp)
            dip = c[t] <= last * (1 - step)
            if hit_tp or (dip and lvl == levels):
                cycles.append({"levels": lvl, "stopped": not hit_tp,
                               "ret": float((lots * c[t] - cost) / (total * first))})
                lots = 0
            elif dip:
                add = mult ** lvl
                lots, cost, last, lvl = lots + add, cost + add * c[t], c[t], lvl + 1
        out[t] = lots / total
    return out, cycles


def efficiency_ratio(c: np.ndarray, n: int = 96) -> np.ndarray:
    s = pd.Series(c)
    return ((s - s.shift(n)).abs() / s.diff().abs().rolling(n).sum()).to_numpy()


def regime_pos(er: np.ndarray, trend: np.ndarray, meanrev: np.ndarray,
               threshold: float = ER_THRESHOLD) -> np.ndarray:
    """K2: the trend position when ER >= threshold, the mean-reversion one otherwise."""
    return np.where(np.isnan(er), 0.0, np.where(er >= threshold, trend, meanrev))


# ---- pnl (§1) ----------------------------------------------------------------------

def _prev(pos: np.ndarray) -> np.ndarray:
    return np.vstack([np.zeros((1, pos.shape[1])), pos[:-1]])


def book_pnl(pos: np.ndarray, c: np.ndarray, close_ms: np.ndarray, side_cost: float,
             funding: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-bar (gross, net, turnover) of one book. ``pos[t]`` is decided at close t."""
    prev = _prev(pos)
    ret = np.vstack([np.zeros((1, c.shape[1])), c[1:] / c[:-1] - 1])
    gross = (prev * ret).sum(axis=1)
    turn = np.abs(pos - prev).sum(axis=1)
    stamp = close_ms % (8 * H_MS) == 0
    net = gross - turn * side_cost - np.abs(prev).sum(axis=1) * funding * stamp
    return gross, net, turn


def count_entries(pos: np.ndarray, first: int = 0) -> int:
    """Openings and direction flips at rows >= ``first``."""
    new = (pos != 0) & (np.sign(pos) != np.sign(_prev(pos)))
    return int(new[first:].sum())


# ---- statistics and gate (§3) ------------------------------------------------------

def metrics(net: pd.Series, gross: pd.Series, entries: int, turnover: float) -> dict:
    """``net`` / ``gross``: daily returns on unit capital, indexed by UTC day."""
    half = len(net) // 2
    q = net.groupby(net.index.to_period("Q")).sum()
    eq = net.cumsum()
    sd = float(net.std(ddof=1))
    lb = day_bootstrap_lb(pd.DatetimeIndex(net.index), net.to_numpy(dtype=float),
                          FAMILY_ALPHA / VARIANTS_K, BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED)
    return {"days": int(len(net)), "gross_total": float(gross.sum()),
            "net_total": float(net.sum()),
            "net_first_half": float(net.iloc[:half].sum()),
            "net_second_half": float(net.iloc[half:].sum()),
            "sharpe": float(net.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0,
            "max_drawdown": float((eq - eq.cummax().clip(lower=0)).min()),
            "bootstrap_lb_daily": lb, "quarters": int(len(q)),
            "positive_quarters": int((q > 0).sum()),
            "entries": int(entries), "turnover": float(turnover),
            "net_per_entry_bps": float(net.sum() / entries * 1e4) if entries else None}


def _crit(value, rule: str, passed: bool) -> dict:
    return {"value": value, "rule": rule, "passed": bool(passed)}


def pregate(m: dict) -> dict:
    share = m["positive_quarters"] / m["quarters"] if m["quarters"] else 0.0
    lb = m["bootstrap_lb_daily"]
    parts = [m["net_total"], m["net_first_half"], m["net_second_half"]]
    crit = {
        "net_total_and_halves": _crit(parts, "total, first half, second half all > 0",
                                      min(parts) > 0),
        "bootstrap_lb": _crit(lb, f"> 0 (one-sided {FAMILY_ALPHA}/{VARIANTS_K}, days)",
                              lb is not None and lb > 0),
        "positive_quarters": _crit(share, f">= {MIN_POS_QUARTERS}", share >= MIN_POS_QUARTERS),
        "entries": _crit(m["entries"], f">= {MIN_ENTRIES}", m["entries"] >= MIN_ENTRIES),
        "sharpe": _crit(m["sharpe"], f">= {MIN_SHARPE}", m["sharpe"] >= MIN_SHARPE),
    }
    return {"criteria": crit,
            "verdict": "PASS" if all(c["passed"] for c in crit.values()) else "FAIL"}


# ---- study -------------------------------------------------------------------------

def parse_ms(s: str) -> int:
    ts = pd.Timestamp(s)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return int(ts.value // 1_000_000)


def run_study(closes: pd.DataFrame, start_ms: int, end_ms: int, costs: Costs,
              pair_win: int = 720) -> dict:
    """``closes``: 1h closes, index = bar OPEN time (UTC, naive), one column per symbol."""
    open_ms = closes.index.as_unit("ms").asi8.astype("int64")
    closes = closes[open_ms + H_MS <= end_ms]
    close_ms = closes.index.as_unit("ms").asi8.astype("int64") + H_MS
    c = closes.to_numpy(dtype=float)
    short = [s.split("/")[0] for s in closes.columns]
    n = len(short)
    inside = close_ms > start_ms
    first = int(np.argmax(inside))
    days = pd.DatetimeIndex(pd.to_datetime(close_ms[inside] - 1, unit="ms")).normalize()

    def book(pos: np.ndarray, cols: Sequence[int]) -> dict:
        g, net, turn = book_pnl(pos, c[:, cols], close_ms, costs.side, costs.funding)
        return {"gross": g[inside], "net": net[inside], "turn": float(turn[inside].sum()),
                "entries": count_entries(pos, first)}

    def daily(x: np.ndarray) -> pd.Series:
        return pd.Series(x, index=days).groupby(level=0).sum()

    tr = [trend_pos(c[:, i]) for i in range(n)]
    mr = [meanrev_pos(c[:, i]) for i in range(n)]
    mart = [martingale_pos(c[:, i]) for i in range(n)]
    lc = np.log(c)
    pairs = list(combinations(range(n), 2))
    books = {
        "S1": [book(momentum_weights(c, close_ms), list(range(n)))],
        "S2": [book(p[:, None], [i]) for i, p in enumerate(mr)],
        "S3": [book(p[:, None], [i]) for i, p in enumerate(tr)],
        "S4": [book(np.column_stack(pair_weights(lc[:, i], lc[:, j], win=pair_win)), [i, j])
               for i, j in pairs],
        "S5": [book(breakout_pos(c[:, i])[:, None], [i]) for i in range(n)],
        "S6": [book(p[:, None], [i]) for i, (p, _) in enumerate(mart)],
        "K2": [book(regime_pos(efficiency_ratio(c[:, i]), tr[i], mr[i])[:, None], [i])
               for i in range(n)],
    }
    book_names = {v: short for v in books}
    book_names["S4"] = [f"{short[i]}-{short[j]}" for i, j in pairs]
    streams: Dict[str, dict] = {
        v: {"net": daily(np.mean([b["net"] for b in bs], axis=0)),
            "gross": daily(np.mean([b["gross"] for b in bs], axis=0)),
            "entries": sum(b["entries"] for b in bs),
            "turn": sum(b["turn"] for b in bs) / len(bs)} for v, bs in books.items()}
    streams["K1"] = {k: sum(streams[p][k] for p in BLEND) / (1 if k == "entries" else len(BLEND))
                     for k in ("net", "gross", "entries", "turn")}
    variants = {}
    for v in VARIANTS:
        s = streams[v]
        m = metrics(s["net"], s["gross"], s["entries"], s["turn"])
        q = s["net"].groupby(s["net"].index.to_period("Q")).sum()
        variants[v] = {"name": NAMES[v], "metrics": m, "pregate": pregate(m),
                       "live_candidate": v != "S6",
                       "quarterly_net": {str(k): float(x) for k, x in q.items()}}
        if len(books.get(v, [])) > 1:
            variants[v]["per_book_net"] = {name: float(b["net"].sum())
                                           for name, b in zip(book_names[v], books[v])}
    cyc = [x for _, cs in mart for x in cs]
    variants["S6"]["cycles"] = {
        "n_incl_warm_up": len(cyc), "stopped": sum(x["stopped"] for x in cyc),
        "worst_cycle": min((x["ret"] for x in cyc), default=None),
        "median_cycle": float(np.median([x["ret"] for x in cyc])) if cyc else None}
    corr = pd.DataFrame({v: streams[v]["net"] for v in VARIANTS}).corr()
    passed = any(x["pregate"]["verdict"] == "PASS" and x["live_candidate"]
                 for x in variants.values())
    return {"family_verdict": "PASS" if passed else
            "CLOSED (no live-candidate variant passed the pre-gate; spec §3)",
            "variants": variants,
            "correlation": {a: {b: float(corr.loc[a, b]) for b in VARIANTS} for a in VARIANTS}}


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def render_markdown(rep: dict) -> str:
    m = rep["meta"]
    out = [f"# Six classic strategies: {rep['family_verdict']}", "",
           f"- family `{m['family']}`, spec `{m['spec']}`, git `{m['git_sha']}`",
           f"- window: {m['window']}; symbols: {', '.join(m['symbols'])}",
           f"- cost: {m['cost']}", "",
           "| id | strategy | gross | net | 1st half | 2nd half | Sharpe | max DD | + quarters "
           "| entries | net/entry bps | boot LB daily bps | verdict |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for v, x in rep["variants"].items():
        k = x["metrics"]
        bps = "n/a" if k["net_per_entry_bps"] is None else f"{k['net_per_entry_bps']:+.1f}"
        out.append(f"| {v} | {x['name']} | {_pct(k['gross_total'])} | {_pct(k['net_total'])} | "
                   f"{_pct(k['net_first_half'])} | {_pct(k['net_second_half'])} | "
                   f"{k['sharpe']:+.2f} | {_pct(k['max_drawdown'])} | "
                   f"{k['positive_quarters']}/{k['quarters']} | {k['entries']} | {bps} | "
                   f"{k['bootstrap_lb_daily'] * 1e4:+.2f} | {x['pregate']['verdict']}"
                   f"{'' if x['live_candidate'] else ' (not a live candidate)'} |")
    out += ["", "Returns are sums of daily returns on unit capital (gross exposure <= 1).", ""]
    for v, x in rep["variants"].items():
        out += [f"## {v} {x['name']}", ""]
        out += [f"- {name}: {c['value']} ({c['rule']}) -> {'PASS' if c['passed'] else 'FAIL'}"
                for name, c in x["pregate"]["criteria"].items()]
        out.append("- quarterly net: " + ", ".join(f"{q} {_pct(r)}"
                                                    for q, r in x["quarterly_net"].items()))
        per = x.get("per_book_net", {})
        if per and len(per) <= 10:
            out.append("- per symbol net: " + ", ".join(f"{s} {_pct(r)}" for s, r in per.items()))
        elif per:
            out.append(f"- pairs net positive: {sum(r > 0 for r in per.values())}/{len(per)}")
        if "cycles" in x:
            out.append(f"- cycles: `{json.dumps(x['cycles'])}`")
        out.append("")
    out += ["## Daily net return correlation", "", "| | " + " | ".join(rep["variants"]) + " |",
            "|---|" + "---|" * len(rep["variants"])]
    out += [f"| {a} | " + " | ".join(f"{rep['correlation'][a][b]:+.2f}" for b in rep["variants"])
            + " |" for a in rep["variants"]]
    return "\n".join(out) + "\n"


# ---- CLI ---------------------------------------------------------------------------

def cmd_run(args) -> int:
    import yaml

    from backtest.costs import cost_model_from_config
    from data.cache import OHLCVCache
    from tools.choch_ob_event_study import git_sha

    start_ms, end_ms = parse_ms(args.start), parse_ms(args.end)
    if end_ms > parse_ms(HOLDOUT_START) and not args.open_holdout:
        print(f"refused: --end is after the holdout start {HOLDOUT_START}", file=sys.stderr)
        return 3
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    symbols = args.symbols or list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))
    cache = OHLCVCache(Path(args.cache_dir))
    cols = {}
    for s in symbols:
        df = cache.get(s, "1h")
        if df is None or df.empty:
            print(f"refused: no cached 1h data for {s}", file=sys.stderr)
            return 2
        cols[s] = df["close"]
    closes = pd.concat(cols, axis=1, join="inner").sort_index()
    if closes.index.tz is not None:
        closes.index = closes.index.tz_convert("UTC").tz_localize(None)
    cm = cost_model_from_config(config)
    costs = Costs((cm.commission_pct + SLIP_PCT) / 100, cm.funding_pct_per_8h / 100)
    meta = {"family": FAMILY, "spec": SPEC_PATH, "git_sha": git_sha(), "config": args.config,
            "symbols": sorted(symbols), "window": f"bar close in ({args.start}, {args.end}] UTC",
            "first_bar": str(closes.index[0]), "bars": int(len(closes)),
            "gaps": int((closes.index.to_series().diff() > pd.Timedelta("1h")).sum()),
            "cost": f"{costs.side * 100:.2f}% of traded notional per side (commission "
                    f"{cm.commission_pct}% + slippage {SLIP_PCT}%), funding "
                    f"{cm.funding_pct_per_8h}%/8h on gross open notional",
            "variants_tried": VARIANTS_K, "holdout_opened": bool(args.open_holdout)}
    rep = {"meta": meta, **run_study(closes, start_ms, end_ms, costs)}
    prefix = Path(args.out)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    prefix.with_suffix(".md").write_text(render_markdown(rep), encoding="utf-8")
    print(f"family verdict: {rep['family_verdict']}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the pre-registered study over cached 1h history")
    r.add_argument("--config", default="configs/config.phase2_1k.yaml")
    r.add_argument("--cache-dir", default="cache/ohlcv", help="OHLCVCache root")
    r.add_argument("--symbols", nargs="*", help="default: config engine.smc_v2_symbols")
    r.add_argument("--start", required=True, help="UTC; date-only = that midnight")
    r.add_argument("--end", required=True, help="UTC, exclusive")
    r.add_argument("--out", required=True, help="output prefix (writes .json and .md)")
    r.add_argument("--open-holdout", action="store_true",
                   help=f"required for --end after {HOLDOUT_START}")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
