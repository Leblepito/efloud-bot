"""1h bias -> 15m zone -> 5m/3m CHoCH -> FVG retracement event study (offline, 2026-12-24).

Contract: docs/research/2026-12-24-mtf-choch-fvg-spec.md (section refs "§" are to that file).
Exit simulation, costs, R, statistics and the pre-gate criteria 1-5 are REUSED from
``tools/choch_ob_event_study.py``. No orders, no live state, no strategy code;
``engine/smc_v2/luxalgo.py`` is read only.

    python tools/mtf_choch_fvg_event_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --start 2024-06-01 --end 2025-06-01 --out out/mtf_is --jobs 4

``--out PREFIX`` writes PREFIX.json (meta, per-variant results, every filled trade) and
PREFIX.md. ``--start`` / ``--end`` are UTC, ``--end`` exclusive (bars closing after it are
never read). A CHoCH bar must open in [start, end); earlier bars are warm-up.

Choices the spec leaves open (fixed before any run):
- one causal ``analyze`` pass per timeframe over the whole truncated history;
- bar times: a bar is "closed by" a moment when open + timeframe <= that moment;
- the decision moment is the close of bar t + 1 (§1.5); a zone / pivot is live when its
  mitigation / taking bar closes AFTER that moment;
- §1.4 "known before the extreme bar opens" = known time <= that bar's open time;
- an event whose decision bar is past the end of data is ``pending``;
- the control arm (§3) uses the variant's fills incl. those UNRESOLVED at --end.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine.smc_v2 import luxalgo as lx  # noqa: E402
from tools import choch_ob_event_study as es  # noqa: E402

FAMILY = "mtf-choch-fvg_1h-15m-5m_10sym_IS-2024-06-01_2025-06-01"   # §0
SPEC_PATH = "docs/research/2026-12-24-mtf-choch-fvg-spec.md"
H1_MS, M15_MS = 3_600_000, 900_000
LTF_MS = {"5m": 300_000, "3m": 180_000}
VARIANT_LTF = {"A": "5m", "B": "5m", "C": "3m", "D": "5m"}          # §2
VARIANTS = tuple(VARIANT_LTF)
VARIANTS_K = len(VARIANTS)       # §5.5 alpha / k
SL_BUFFER = 0.002                # §1.7 extreme -/+ 0.2 %
FIXED_RR = 2.0                   # §2 A / C / D
MIN_RR = 1.8                     # §2 B
FILL_MS = 4 * H1_MS              # §1.9
TIMEOUT_MS = 16 * H1_MS          # §1.10
CONTROL_MS = 7 * 24 * H1_MS      # §3
MIN_TRADES = 200                 # §5.2
TAG_KEYS = ("internal", "zone", "session", "cost_bucket")           # §6
STATUSES = ("no_zone", "no_fvg", "no_target", "ran_away", "expired", "pending", "filled")
NEVER = int(np.iinfo(np.int64).max)


@dataclass(frozen=True)
class LtfEvent:
    direction: str      # LONG | SHORT
    t: int              # CHoCH bar
    ext_idx: int        # bar of the pre-break extreme (§1.3)
    ext: float
    internal: bool


@dataclass(frozen=True)
class Zones:
    """15m order blocks and FVGs (§1.4), times in ms."""
    top: np.ndarray
    bot: np.ndarray
    known_ms: np.ndarray
    mit_ms: np.ndarray
    bull: np.ndarray
    kind: np.ndarray    # "OB" | "FVG"

    @classmethod
    def from_lux(cls, lux, b: es.Bars) -> "Zones":
        close = lambda i: int(b.open_ms[i]) + b.tf_ms if 0 <= i < len(b.c) else NEVER  # noqa: E731
        rows = [(ob.top, ob.bot, close(ob.created_idx), close(ob.mitigated_idx),
                 ob.bias == lx.BULL, "OB") for ob in lux.swing_obs + lux.internal_obs]
        rows += [(f.top, f.bot, close(f.idx + 1), close(f.mitigated_idx), f.bias == lx.BULL,
                  "FVG") for f in lux.fvgs]
        cols = list(zip(*rows)) if rows else [[]] * 6
        return cls(*(np.array(c, dtype=t) for c, t in
                     zip(cols, (float, float, np.int64, np.int64, bool, object))))


@dataclass(frozen=True)
class Pivots:
    """15m swing pivots of one side (§2 B), times in ms."""
    price: np.ndarray
    known_ms: np.ndarray
    taken_ms: np.ndarray


@dataclass(frozen=True)
class Ctx:
    symbol: str
    bars: es.Bars
    fvgs: es.Fvgs
    zones: Zones
    high_pivots: Pivots
    low_pivots: Pivots
    models: dict
    fill_bars: int
    timeout_bars: int
    control_bars: int


# ---- detection (§1.1-§1.5, §2 B) ------------------------------------------------

def ltf_events(breaks: Sequence[lx.LuxBreak], b: es.Bars, h1_close_ms: np.ndarray,
               h1_dirs: list, first_t: int = 0) -> Tuple[List[LtfEvent], dict]:
    """CHoCH breaks in the 1h direction with their pre-break extreme, deduped on
    (direction, ext_idx) over all breaks; only breaks at bar >= first_t are returned."""
    counts = {"choch": 0, "not_aligned": 0, "duplicate": 0, "events": 0}
    seen, events = set(), []
    for br in breaks:
        if br.kind != "CHoCH":
            continue
        inside = br.idx >= first_t
        counts["choch"] += inside
        bias = es.htf_bias(h1_close_ms, h1_dirs, int(b.open_ms[br.idx]) + b.tf_ms)
        if bias != br.direction:
            counts["not_aligned"] += inside
            continue
        long = br.direction == lx.BULL
        seg = (b.l if long else b.h)[br.pivot_idx: br.idx + 1]
        k = int(np.argmin(seg) if long else np.argmax(seg))
        key = ("LONG" if long else "SHORT", br.pivot_idx + k)
        if key in seen:
            counts["duplicate"] += inside
            continue
        seen.add(key)
        if inside:
            events.append(LtfEvent(key[0], br.idx, key[1], float(seg[k]), br.internal))
    counts["events"] = len(events)
    return events, counts


def zone_kind(direction: str, ext: float, ext_open_ms: int, decision_ms: int,
              z: Zones) -> Optional[str]:
    """§1.4: kinds of the live same-direction 15m zones that hold ``ext`` (None = none)."""
    m = ((z.bull == (direction == "LONG")) & (z.known_ms <= ext_open_ms)
         & (z.mit_ms > decision_ms) & (z.bot <= ext) & (ext <= z.top))
    kinds = set(z.kind[m])
    return "+".join(k for k in ("OB", "FVG") if k in kinds) or None


def entry_fvg(direction: str, ext_idx: int, t: int, f: es.Fvgs) -> Optional[Tuple[float, float]]:
    """§1.5: (top, bot) of the newest same-direction FVG with ext_idx < idx <= t that is
    not mitigated by the decision bar t + 1."""
    m = ((f.bull == (direction == "LONG")) & (f.idx > ext_idx) & (f.idx <= t)
         & ((f.mit < 0) | (f.mit > t + 1)))
    if not m.any():
        return None
    k = int(np.flatnonzero(m)[np.argmax(f.idx[m])])
    return float(f.top[k]), float(f.bot[k])


def plan(direction: str, ext: float, fvg: Tuple[float, float]) -> Tuple[float, float, float]:
    """§1.6-§1.8: (limit, stop, fixed 2R target)."""
    s = 1.0 if direction == "LONG" else -1.0
    entry = fvg[0] if direction == "LONG" else fvg[1]
    sl = ext * (1 - s * SL_BUFFER)
    return entry, sl, entry + s * FIXED_RR * abs(entry - sl)


def pivot_table(pivots: Sequence[tuple], b: es.Bars, swing_length: int, high: bool) -> Pivots:
    """Known = close of bar idx + swing_length; taken = close of the first later bar past it."""
    px = b.h if high else b.l
    known, taken = [], []
    for idx, price in pivots:
        k = idx + swing_length
        known.append(int(b.open_ms[k]) + b.tf_ms if k < len(b.c) else NEVER)
        hit = np.flatnonzero(px[idx + 1:] > price if high else px[idx + 1:] < price)
        taken.append(int(b.open_ms[idx + 1 + hit[0]]) + b.tf_ms if len(hit) else NEVER)
    return Pivots(np.array([p for _, p in pivots], dtype=float),
                  np.array(known, dtype=np.int64), np.array(taken, dtype=np.int64))


def liquidity_target(direction: str, entry: float, risk: float, piv: Pivots,
                     decision_ms: int) -> Optional[float]:
    """§2 B: nearest known, untaken pivot at least 1.8R beyond the entry."""
    s = 1.0 if direction == "LONG" else -1.0
    m = ((piv.known_ms <= decision_ms) & (piv.taken_ms > decision_ms)
         & (s * (piv.price - entry) >= MIN_RR * risk))
    if not m.any():
        return None
    return float(piv.price[m].min() if direction == "LONG" else piv.price[m].max())


def simulate_fill(direction: str, entry: float, tp: float, b: es.Bars, t1: int,
                  window: int) -> Tuple[str, int]:
    """§1.9: limit active on bars t1+1..t1+window; a target touch first (same bar incl.) cancels."""
    adv, fav = es._touches(direction, b)
    for j in range(t1 + 1, t1 + window + 1):
        if j >= len(b.c):
            return "pending", -1
        if fav(j, tp):
            return "ran_away", j
        if adv(j, entry):
            return "filled", j
    return "expired", -1


# ---- rows ------------------------------------------------------------------------

def variant_row(ev: LtfEvent, v: str, ctx: Ctx) -> dict:
    b, t1 = ctx.bars, ev.t + 1
    row = {"symbol": ctx.symbol, "variant": v, "direction": ev.direction, "t": ev.t,
           "ext_idx": ev.ext_idx, "ext": ev.ext, "tags": {"internal": ev.internal}}
    if t1 >= len(b.c):
        return {**row, "status": "pending"}
    decision_ms = int(b.open_ms[t1]) + b.tf_ms
    zone = zone_kind(ev.direction, ev.ext, int(b.open_ms[ev.ext_idx]), decision_ms, ctx.zones)
    row["tags"]["zone"] = zone or "none"
    if v != "D" and zone is None:
        return {**row, "status": "no_zone"}
    fvg = entry_fvg(ev.direction, ev.ext_idx, ev.t, ctx.fvgs)
    if fvg is None:
        return {**row, "status": "no_fvg"}
    entry, sl, tp = plan(ev.direction, ev.ext, fvg)
    risk = abs(entry - sl)
    if v == "B":
        piv = ctx.high_pivots if ev.direction == "LONG" else ctx.low_pivots
        tp = liquidity_target(ev.direction, entry, risk, piv, decision_ms)
        if tp is None:
            return {**row, "status": "no_target"}
    row = {**row, "entry": entry, "sl": sl, "tp": tp, "target_r": abs(tp - entry) / risk}
    status, j = simulate_fill(ev.direction, entry, tp, b, t1, ctx.fill_bars)
    if status != "filled":
        return {**row, "status": status}
    ex = es.simulate_exit(ev.direction, entry, sl, tp, None, b, j, fill_bar=True,
                          timeout_bars=ctx.timeout_bars)
    return es.finish_trade(row, ex, j, b, ctx.models)


def control_trade(a: dict, b: es.Bars, models: dict, lookback: int,
                  timeout: int) -> Optional[dict]:
    """§3: market at the close of the bar ``lookback`` before the fill, same % risk and R."""
    c_idx = a["fill_idx"] - lookback
    if c_idx < 0:
        return None
    s = 1.0 if a["direction"] == "LONG" else -1.0
    risk_frac = abs(a["entry"] - a["sl"]) / a["entry"]
    m = abs(a["tp"] - a["entry"]) / abs(a["entry"] - a["sl"])
    px = float(b.c[c_idx])
    sl, tp = px - s * px * risk_frac, px + s * m * px * risk_frac
    row = {"symbol": a["symbol"], "variant": f"CONTROL_{a['variant']}",
           "direction": a["direction"], "entry": px, "sl": sl, "tp": tp, "target_r": m,
           "tags": {}}
    ex = es.simulate_exit(a["direction"], px, sl, tp, None, b, c_idx, fill_bar=False,
                          timeout_bars=timeout)
    return es.finish_trade(row, ex, c_idx, b, models, fill_bar=False)


def build_ctx(symbol: str, dfs: Dict[str, pd.DataFrame], ltf: str, config: dict,
              end_ms: int) -> Tuple[Ctx, "lx.LuxResult", np.ndarray, list]:
    conf = lx.LuxConfig.from_dict((config.get("smc_v2", {}) or {}).get("luxalgo", {}))
    tf_ms = LTF_MS[ltf]
    cut = {tf: es.truncate(dfs[tf], end_ms, ms) for tf, ms in
           (("1h", H1_MS), ("15m", M15_MS), (ltf, tf_ms))}
    lux1, lux15, lux = (lx.analyze(cut[tf], conf) for tf in ("1h", "15m", ltf))
    b1, b15, b = (es.bars_from_df(cut[tf], ms) for tf, ms in
                  (("1h", H1_MS), ("15m", M15_MS), (ltf, tf_ms)))
    h1_close, h1_dirs = es.htf_swing_breaks(lux1, b1)
    ctx = Ctx(symbol, b, es.Fvgs.from_lux(lux.fvgs), Zones.from_lux(lux15, b15),
              pivot_table(lux15.swing_high_pivots, b15, conf.swing_length, high=True),
              pivot_table(lux15.swing_low_pivots, b15, conf.swing_length, high=False),
              es.cost_models(config), FILL_MS // tf_ms, TIMEOUT_MS // tf_ms,
              CONTROL_MS // tf_ms)
    return ctx, lux, h1_close, h1_dirs


def study_symbol(symbol: str, dfs: Dict[str, pd.DataFrame], config: dict, start_ms: int,
                 end_ms: int, variants: Sequence[str] = VARIANTS) -> dict:
    rows, controls, counts = [], [], {}
    for ltf in sorted({VARIANT_LTF[v] for v in variants}):
        ctx, lux, h1_close, h1_dirs = build_ctx(symbol, dfs, ltf, config, end_ms)
        first_t = int(np.searchsorted(ctx.bars.open_ms, start_ms, side="left"))
        events, c = ltf_events(lux.breaks, ctx.bars, h1_close, h1_dirs, first_t)
        counts[ltf] = c
        for v in variants:
            if VARIANT_LTF[v] != ltf:
                continue
            vr = [variant_row(e, v, ctx) for e in events]
            rows += vr
            controls += [c for c in (control_trade(r, ctx.bars, ctx.models, ctx.control_bars,
                                                   ctx.timeout_bars)
                                     for r in vr if r["status"] == "filled") if c is not None]
    return {"rows": rows, "controls": controls, "counts": counts}


# ---- statistics and report (§5, §6) ------------------------------------------------

def pregate(rows: Sequence[dict], control_rows: Sequence[dict], symbols: Sequence[str]) -> dict:
    """§5: closed-tool criteria 1-5 (gross R) plus 6, mean NET R > 0."""
    g = es.pregate(rows, control_rows, symbols, min_trades=MIN_TRADES, k=VARIANTS_K)
    net = es._mean(es.resolved(rows), "net_r")
    g["criteria"]["mean_net_r"] = es._crit(net, "> 0 (config costs)", net is not None and net > 0)
    g["verdict"] = "PASS" if all(c["passed"] for c in g["criteria"].values()) else "FAIL"
    return g


def build_report(meta: dict, rows: Sequence[dict], controls: Sequence[dict], counts: dict,
                 symbols: Sequence[str]) -> dict:
    variants = {}
    for v in VARIANTS:
        vr = [r for r in rows if r["variant"] == v]
        if not vr:
            continue
        filled = [r for r in vr if r["status"] == "filled"]
        ctrl = [c for c in controls if c["variant"] == f"CONTROL_{v}"]
        st = Counter(r["status"] for r in vr)
        variants[v] = {
            "funnel": {**counts[VARIANT_LTF[v]], **{s: st[s] for s in STATUSES},
                       "exits": dict(sorted(Counter(r["reason"] for r in filled).items())),
                       "overlap_rate": es.overlap_rate(es.resolved(filled))},
            "metrics": es.summarize(filled, k=VARIANTS_K),
            "target_r_median": float(np.median([r["target_r"] for r in filled])) if filled else None,
            "risk_pct_median": float(np.median([abs(r["entry"] - r["sl"]) / r["entry"] * 100
                                                for r in filled])) if filled else None,
            "tags": es.tag_breakdown(filled, TAG_KEYS),
            "control": es.summarize(ctrl, k=VARIANTS_K),
            "pregate": pregate(filled, ctrl, symbols)}
    return {"meta": meta, "family_verdict": es.family_verdict(
        {v: x["pregate"] for v, x in variants.items()}), "variants": variants,
        "trades": [r for r in rows if r["status"] == "filled"] + list(controls)}


def render_markdown(rep: dict) -> str:
    m, f = rep["meta"], es._f
    out = [f"# MTF CHoCH -> FVG event study: {rep['family_verdict']}", "",
           f"- family `{m['family']}`, spec `{m['spec']}`, git `{m['git_sha']}`",
           f"- window: {m['window']}; symbols: {', '.join(m['symbols'])}",
           f"- cost: {m['cost']}", "",
           "| variant | n | win | gross R | NET R | NET 0.05 | maker NET | boot LB | + symbols "
           "| control gross R | risk % | verdict |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for v, x in rep["variants"].items():
        k, c, g = x["metrics"], x["control"], x["pregate"]
        if not k.get("n"):
            out.append(f"| {v} | 0 | | | | | | | | | | {g['verdict']} |")
            continue
        pos = g["criteria"]["positive_symbols"]["value"]
        out.append(f"| {v} | {k['n']} | {k['win_rate']:.0%} | {f(k['mean_gross_r'])} | "
                   f"{f(k['mean_net_r'])} | {f(k['mean_net05_r'])} | {f(k['mean_maker_net_r'])} | "
                   f"{f(k['bootstrap_lb_gross'])} | {pos}/{len(m['symbols'])} | "
                   f"{f(c.get('mean_gross_r'))} | {f(x['risk_pct_median'], '.2f')} | {g['verdict']} |")
    for v, x in rep["variants"].items():
        out += ["", f"## {v}", "", f"funnel: `{json.dumps(x['funnel'])}`", ""]
        out += [f"- {name}: {c['value']} ({c['rule']}) -> {'PASS' if c['passed'] else 'FAIL'}"
                for name, c in x["pregate"]["criteria"].items()]
        for key, groups in x["tags"].items():
            out.append(f"- by {key}: " + "; ".join(
                f"{g} n={d['n']} gross {f(d['mean_gross_r'])} net {f(d['mean_net_r'])}"
                for g, d in groups.items()))
    return "\n".join(out) + "\n"


# ---- CLI ---------------------------------------------------------------------------

def _symbol_job(job) -> dict:
    from data.cache import OHLCVCache
    sym, cache_dir, config, start_ms, end_ms, variants = job
    cache = OHLCVCache(Path(cache_dir))
    tfs = {"1h": H1_MS, "15m": M15_MS, **{VARIANT_LTF[v]: LTF_MS[VARIANT_LTF[v]] for v in variants}}
    dfs = {tf: es._load(cache, sym, tf, start_ms, end_ms, ms) for tf, ms in tfs.items()}
    return study_symbol(sym, dfs, config, start_ms, end_ms, variants)


def cmd_run(args) -> int:
    import yaml

    start_ms, end_ms = es.parse_date_ms(args.start), es.parse_date_ms(args.end)
    try:
        es.check_holdout(end_ms, args.open_holdout)
    except es.HoldoutError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    symbols = args.symbols or list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))
    jobs = [(s, args.cache_dir, config, start_ms, end_ms, tuple(args.variants)) for s in symbols]
    rows, controls, counts = [], [], {}
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for sym, out in zip(symbols, pool.map(_symbol_job, jobs)):
            rows += out["rows"]
            controls += out["controls"]
            for ltf, c in out["counts"].items():
                counts[ltf] = dict(Counter(counts.get(ltf, {})) + Counter(c))
            print(f"{sym}: fills " + ", ".join(
                f"{v} {sum(1 for r in out['rows'] if r['variant'] == v and r['status'] == 'filled')}"
                for v in args.variants), flush=True)
    meta = {"family": FAMILY, "spec": SPEC_PATH, "git_sha": es.git_sha(), "config": args.config,
            "cost": es._cost_line(config), "start_ms": start_ms, "end_ms": end_ms,
            "window": f"CHoCH bar in [{es._iso(start_ms)}, {es._iso(end_ms)}) UTC",
            "symbols": sorted(symbols), "variants": list(args.variants),
            "variants_tried": VARIANTS_K, "holdout_opened": bool(args.open_holdout),
            "luxalgo": (config.get("smc_v2", {}) or {}).get("luxalgo", {})}
    rep = build_report(meta, rows, controls, counts, sorted(symbols))
    prefix = Path(args.out)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    prefix.with_suffix(".md").write_text(render_markdown(rep), encoding="utf-8")
    print(f"family verdict: {rep['family_verdict']}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the pre-registered event study over cached history")
    r.add_argument("--config", default="configs/config.phase2_1k.yaml")
    r.add_argument("--cache-dir", default="cache/ohlcv", help="OHLCVCache root")
    r.add_argument("--symbols", nargs="*", help="default: config engine.smc_v2_symbols")
    r.add_argument("--variants", nargs="*", default=list(VARIANTS), choices=VARIANTS)
    r.add_argument("--start", required=True, help="UTC; date-only = that midnight")
    r.add_argument("--end", required=True, help="UTC, exclusive")
    r.add_argument("--out", required=True, help="output prefix (writes .json and .md)")
    r.add_argument("--jobs", type=int, default=1, help="symbols analysed in parallel")
    r.add_argument("--open-holdout", action="store_true",
                   help=f"required for --end after {es.HOLDOUT_START}")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
