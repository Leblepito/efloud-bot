"""Break-close market entry -> FVG target event study (offline, pre-registered, 2026-12-06).

Contract: docs/research/2026-12-06-break-close-entry-spec.md (section refs "§" below are to
that file). Shared event / trade rules (causal read-only detection, dedupe, displacement-valid
OB, SL = OB distal -/+ 0.2 %, FVG target rule, conservative intrabar, 192-bar TIMEOUT as an SL
leg, canonical costs, control geometry) are the closed 15m family's spec §1.1-§1.5, §1.7-§1.8,
§3, §4 (docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md) and are REUSED from
``tools/choch_ob_event_study.py`` and ``tools/htf_aligned_event_study.py`` (1h entry, 4h
alignment, per-variant control, pre-gate thresholds), not re-implemented here. No orders, no
live state, no strategy code; ``engine/smc_v2/luxalgo.py`` is read only.

    python tools/break_close_event_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --start 2021-03-01 --end 2023-08-31 \\
        --out out/break_close_is

``--out PREFIX`` writes PREFIX.json (meta + per-variant results + every trade row) and
PREFIX.md. ``--start`` / ``--end`` are UTC; a date-only value is THAT day's UTC midnight and
``--end`` is EXCLUSIVE: only bars whose close is <= --end are read. A break bar must open in
[start, end); bars before --start are warm-up only. Window guards (§0), exit code 3:
- an ``--end`` inside the unused (seen) period, i.e. in (2023-08-31, 2026-06-08], is refused
  always (``--open-holdout`` does not unlock it);
- an ``--end`` after the holdout start (2026-06-08) needs ``--open-holdout``.

What is new here (§1.2-§1.4, §2): market entry at the CLOSE of break bar t (E = close[t]); no
fill window, ``ran_away`` or ``expired``; exits from bar t+1 with SL first on every bar (no
fill-bar rule); risk d = E - SL (LONG) / SL - E (SHORT), d <= 0 -> ``invalid_geometry``; FVG
target measured from E (F1/F2); F3 fixed target E +/- 2.0 d; F1/F3 4h-aligned, F2 unfiltered.

Modelling choices this spec leaves open (fixed before any run):
- outcome order per event and variant: invalid_ob -> invalid_geometry -> not_aligned (F1/F3)
  -> no_target (F1/F2) -> filled; displacement and geometry are variant-independent, so the
  per-variant funnel reads events -> valid_ob -> valid_geometry -> aligned -> has_target ->
  filled and every valid event with a target is a trade;
- the "fill" fields of a trade row are the entry bar: ``fill_idx`` = t, ``fill_ms`` = t's
  close; funding / ``opened_at``, the session tag, the bootstrap entry day and the control
  anchor all use them (closed-tool ``finish_trade(fill_bar=False)``, the control-arm path);
- MFE / MAE count bars t+1..exit; TIMEOUT exits at the close of bar t+192;
- F3 target_r = |TP - E| / d (2.0 up to float rounding);
- one trigger set (CHoCH + BOS, internal + swing) for all three variants, deduped once on
  (direction, ob.idx, ob.top, ob.bot) over all breaks (first kept);
- 4h alignment = the htf tool's rule (last 4h SWING break with 4h close <= t's close; "none"
  and "counter" are both ``not_aligned`` for F1/F3, kept and tagged for F2);
- maker sensitivity is not reported (§1.5): rows carry no ``maker_r``, metrics no maker line;
  NET R at config commission (0.07 %) and at 0.05 %, taker entry + entry slippage;
- OB-distance tag (§6) = (E - ob.top) / d LONG, (ob.bot - E) / d SHORT; buckets ``<0`` (close
  inside the OB), ``0-0.5``, ``0.5-1``, ``1-2``, ``>=2`` (lower bound inclusive);
- control arm (§3): one per filled trade of EACH variant (controls may share rows), incl.
  trades UNRESOLVED at --end; 672 1h bars before the entry bar, market at that bar's close;
- all other choices (PF sentinel 999 so the JSON never holds Infinity, win rate = gross R > 0,
  cost bucket formula) are the closed tools', listed in their docstrings.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import choch_ob_event_study as es  # noqa: E402
from tools import htf_aligned_event_study as hs  # noqa: E402

FAMILY = "break-close-ob-fvg_1h-4h_10sym_IS-2021-03-01_2023-08-31"   # §0
SPEC_PATH = "docs/research/2026-12-06-break-close-entry-spec.md"
SHARED_SPEC_PATH = es.SPEC_PATH                                       # §1 shared rules
IS_START, IS_END = "2021-03-01", "2023-08-31"                         # §0 pre-gate window
SEEN_END = "2026-06-08"                       # §0 unused (seen) period [IS_END, SEEN_END)
HOLDOUT_START = es.HOLDOUT_START              # §0 sealed holdout [2026-06-08, 2026-12-05]
ENTRY_TF, BIAS_TF = hs.ENTRY_TF, hs.BIAS_TF   # §1.1 1h entry, 4h bias
ENTRY_TF_MS, BIAS_TF_MS = hs.ENTRY_TF_MS, hs.BIAS_TF_MS
TRIGGER_KINDS = ("CHoCH", "BOS")              # §2 all variants
VARIANTS = ("F1", "F2", "F3")                 # §2
ALIGNED_ONLY = ("F1", "F3")                   # §2 4h-aligned variants
FIXED_TARGET_R = {"F3": 2.0}                  # §2 F3 target E +/- 2.0 d, no FVG
VARIANTS_K = len(VARIANTS)                    # §4.5 alpha / k
BOOTSTRAP_LEVEL = es.FAMILY_ALPHA / VARIANTS_K
MIN_TRADES = hs.MIN_TRADES                    # §4.2 same as family 2 (100)
OB_DIST_BUCKETS = ((0.0, "<0"), (0.5, "0-0.5"), (1.0, "0.5-1"), (2.0, "1-2"))  # §6
OB_DIST_TOP = ">=2"
TAG_KEYS = hs.TAG_KEYS + ("ob_dist",)         # §6


class SeenPeriodError(ValueError):
    """--end inside the unused (already seen) period (§0)."""


# ---- events and rows (§1, §2) ------------------------------------------------------

def trigger_events(breaks, first_t: int) -> Tuple[List[es.Event], dict]:
    """CHoCH + BOS breaks with an OB, one dedupe for all variants (htf-tool counts)."""
    return hs.kind_events(breaks, first_t, TRIGGER_KINDS)


def signed_risk(direction: str, entry: float, sl: float) -> float:
    """§1.2 d: positive iff the stop is on the loss side of E."""
    return entry - sl if direction == "LONG" else sl - entry


def target(ev: es.Event, variant: str, entry: float, risk: float,
           fvgs: es.Fvgs) -> Optional[float]:
    """§1.3 nearest qualifying FVG near edge measured from E; §2 F3 fixed E +/- 2.0 d."""
    if variant in FIXED_TARGET_R:
        s = 1.0 if ev.direction == "LONG" else -1.0
        return entry + s * FIXED_TARGET_R[variant] * risk
    return es.fvg_targets(ev.direction, entry, risk, fvgs, ev.t)[0]


def ob_dist_r(ev: es.Event, entry: float, risk: float) -> float:
    """§6 distance from E to the OB proximal edge, in R (negative = close inside the OB)."""
    if ev.direction == "LONG":
        return (entry - ev.ob_top) / risk
    return (ev.ob_bot - entry) / risk


def ob_dist_bucket(x: float) -> str:
    for hi, name in OB_DIST_BUCKETS:
        if x < hi:
            return name
    return OB_DIST_TOP


def taker_only(row: dict) -> dict:
    """§1.5: no maker sensitivity line."""
    return {k: v for k, v in row.items() if k != "maker_r"}


def event_row(ev: es.Event, variant: str, ctx: es.Ctx) -> dict:
    """One outcome row: invalid_ob | invalid_geometry | not_aligned | no_target | filled."""
    base = es.event_base(ev, ctx)
    row = {**base, "variant": variant, "tags": {**base["tags"], "break_kind": ev.kind}}
    if not es.has_displacement(ev, ctx.bars, ctx.atr, ctx.fvgs):
        return {**row, "status": "invalid_ob"}
    entry, sl = float(ctx.bars.c[ev.t]), es.stop_price(ev)
    risk = signed_risk(ev.direction, entry, sl)
    if risk <= 0:
        return {**row, "status": "invalid_geometry", "entry": entry, "sl": sl}
    if variant in ALIGNED_ONLY and row["tags"]["htf"] != "aligned":
        return {**row, "status": "not_aligned"}
    tp = target(ev, variant, entry, risk, ctx.fvgs)
    if tp is None:
        return {**row, "status": "no_target"}
    dist = ob_dist_r(ev, entry, risk)
    row = {**row, "entry": entry, "sl": sl, "tp": tp, "tp2": None,
           "target_r": abs(tp - entry) / risk, "ob_dist_r": dist,
           "tags": {**row["tags"], "ob_dist": ob_dist_bucket(dist)}}
    ex = es.simulate_exit(ev.direction, entry, sl, tp, None, ctx.bars, ev.t, fill_bar=False)
    return taker_only(es.finish_trade(row, ex, ev.t, ctx.bars, ctx.models, fill_bar=False))


def variant_controls(rows: Sequence[dict], b: es.Bars,
                     models: dict) -> Tuple[Dict[str, list], Dict[str, int]]:
    """§3: each variant's control from its OWN trades, 672 bars before the entry bar."""
    ctrl, skipped = hs.variant_controls(rows, b, models, VARIANTS)
    return {v: [taker_only(c) for c in cs] for v, cs in ctrl.items()}, skipped


def study_symbol(symbol: str, df1h: pd.DataFrame, df4h: pd.DataFrame, config: dict,
                 start_ms: int, end_ms: int) -> dict:
    ctx, lux = es.build_ctx(symbol, df1h, df4h, config, end_ms, ENTRY_TF_MS)
    first_t = int(np.searchsorted(ctx.bars.open_ms, start_ms, side="left"))
    events, counts = trigger_events(lux.breaks, first_t)
    rows = [event_row(e, v, ctx) for e in events for v in VARIANTS]
    controls, skipped = variant_controls(rows, ctx.bars, ctx.models)
    return {"rows": rows, "controls": controls, "control_skipped": skipped, "counts": counts}


# ---- statistics (§4) -----------------------------------------------------------------

def summarize(rows: Sequence[dict]) -> dict:
    return es.summarize(rows, k=VARIANTS_K, maker=False)


def pregate(rows: Sequence[dict], control_rows: Sequence[dict], symbols: Sequence[str]) -> dict:
    """§4 on gross R of resolved trades; criterion 4 against THIS variant's control."""
    return es.pregate(rows, control_rows, symbols, min_trades=MIN_TRADES, k=VARIANTS_K)


def funnel(rows_v: Sequence[dict], counts: dict) -> dict:
    st = Counter(r["status"] for r in rows_v)
    filled = [r for r in rows_v if r["status"] == "filled"]
    exits = Counter(r["reason"] for r in filled)
    htf_out = Counter(r["tags"]["htf"] for r in rows_v if r["status"] == "not_aligned")
    valid_ob = counts["events"] - st["invalid_ob"]
    geom = valid_ob - st["invalid_geometry"]
    return {**{k: counts[k] for k in hs.COUNT_KEYS}, "invalid_ob": st["invalid_ob"],
            "valid_ob": valid_ob, "invalid_geometry": st["invalid_geometry"],
            "valid_geometry": geom, "not_aligned": st["not_aligned"],
            "not_aligned_counter": htf_out["counter"], "not_aligned_none": htf_out["none"],
            "aligned_or_unfiltered": geom - st["not_aligned"], "no_target": st["no_target"],
            "has_target": geom - st["not_aligned"] - st["no_target"], "filled": len(filled),
            "by_kind": counts["by_kind"],
            "fills_by_kind": dict(sorted(Counter(r["tags"]["break_kind"] for r in filled)
                                         .items())),
            "fills_by_htf": dict(sorted(Counter(r["tags"]["htf"] for r in filled).items())),
            "exits": dict(sorted(exits.items())), "unresolved": exits["UNRESOLVED"],
            "overlap_rate": es.overlap_rate(es.resolved(filled))}


def _variant_report(rows_v: Sequence[dict], ctrl: Sequence[dict], skipped: int,
                    counts: dict, symbols: Sequence[str]) -> dict:
    filled = [r for r in rows_v if r["status"] == "filled"]
    return {"funnel": funnel(rows_v, counts), "metrics": summarize(filled),
            "tags": es.tag_breakdown(filled, TAG_KEYS),
            "pregate": pregate(filled, ctrl, symbols),
            "control": {"metrics": summarize(ctrl), "skipped_before_data_start": skipped,
                        "unresolved": sum(1 for c in ctrl if c["reason"] == "UNRESOLVED")}}


def build_report(meta: dict, rows: Sequence[dict], controls: Dict[str, list],
                 control_skipped: Dict[str, int], counts: dict,
                 symbols: Sequence[str]) -> dict:
    variants = {v: _variant_report([r for r in rows if r["variant"] == v], controls[v],
                                   control_skipped[v], counts, symbols) for v in VARIANTS}
    trades = [r for r in rows if r["status"] == "filled"]
    trades += [c for v in VARIANTS for c in controls[v]]
    return {"meta": meta, "family_verdict": es.family_verdict(
        {v: x["pregate"] for v, x in variants.items()}), "variants": variants,
        "trades": trades}


# ---- report ------------------------------------------------------------------------

FUNNEL_PATH = ("breaks", "events", "valid_ob", "valid_geometry", "aligned_or_unfiltered",
               "has_target", "filled")
VARIANT_TITLE = {"F1": "4h-aligned, FVG target >= 1.8R", "F2": "no bias filter, FVG target "
                 ">= 1.8R", "F3": "4h-aligned, fixed 2.0R target"}


def _md_funnel(f: dict) -> str:
    return ("funnel: " + " -> ".join(f"{k} {f[k]}" for k in FUNNEL_PATH) +
            f" | no_ob {f['no_ob']}, duplicate {f['duplicate']}, invalid_ob {f['invalid_ob']},"
            f" invalid_geometry {f['invalid_geometry']}, not_aligned {f['not_aligned']} "
            f"(counter {f['not_aligned_counter']}, none {f['not_aligned_none']}), no_target "
            f"{f['no_target']} | events by kind {f['by_kind']}, fills by kind "
            f"{f['fills_by_kind']}, fills by htf {f['fills_by_htf']} | exits {f['exits']} | "
            f"overlap {f['overlap_rate']:.0%}")


def _md_variant(v: str, x: dict) -> List[str]:
    out = [f"## Variant {v} ({VARIANT_TITLE[v]}): pre-gate {x['pregate']['verdict']}", ""]
    out += [f"- {k}: {c['value']} (rule {c['rule']}) -> {'ok' if c['passed'] else 'FAIL'}"
            for k, c in x["pregate"]["criteria"].items()]
    out += ["", _md_funnel(x["funnel"]), ""]
    out += es._md_metrics(x["metrics"]) + ["", "| tag | value | n | mean gross R | "
                                           "mean NET R |", "|---|---|---|---|---|"]
    for key, groups in x["tags"].items():
        out += [f"| {key} | {k} | {g['n']} | {es._f(g['mean_gross_r'])} | "
                f"{es._f(g['mean_net_r'])} |" for k, g in groups.items()]
    c = x["control"]
    out += ["", f"### Control {v} (spec §3)", "",
            f"- skipped (before data start): {c['skipped_before_data_start']}, "
            f"unresolved: {c['unresolved']}", ""] + es._md_metrics(c["metrics"])
    return out + [""]


def render_markdown(rep: dict) -> str:
    m = rep["meta"]
    out = ["# Break-close entry -> FVG target event study (pre-gate, spec §4)", ""]
    out += [f"- {k}: {m[k]}" for k in ("family", "spec", "shared_spec", "git_sha", "config",
                                       "cost", "window", "symbols", "end_semantics",
                                       "holdout_opened") if k in m]
    out += ["", f"**Family verdict: {rep['family_verdict']}**", ""]
    for v, x in rep["variants"].items():
        out += _md_variant(v, x)
    return "\n".join(out) + "\n"


def write_report(rep: dict, prefix: Path) -> None:
    """JSON is strict (allow_nan=False): no Infinity / NaN can reach the file."""
    text = json.dumps(rep, indent=1, default=str, allow_nan=False)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(text, encoding="utf-8")
    prefix.with_suffix(".md").write_text(render_markdown(rep), encoding="utf-8")


# ---- window guards (§0) ----------------------------------------------------------------

def check_window(end_ms: int, open_holdout: bool) -> None:
    """Refuse an --end inside the seen period; the holdout needs --open-holdout."""
    if es.parse_date_ms(IS_END) < end_ms <= es.parse_date_ms(SEEN_END):
        raise SeenPeriodError(f"--end {es._iso(end_ms)} UTC is inside the unused (seen) period "
                              f"({IS_END}, {SEEN_END}]; this family reads only the IS window "
                              f"(--end <= {IS_END}) or, once, the holdout")
    es.check_holdout(end_ms, open_holdout)


# ---- CLI ---------------------------------------------------------------------------

def _meta(args, config: dict, symbols: Sequence[str], live: Sequence[str], start_ms: int,
          end_ms: int) -> dict:
    return {"family": FAMILY, "spec": SPEC_PATH, "shared_spec": SHARED_SPEC_PATH,
            "git_sha": es.git_sha(), "config": args.config,
            "cost": es._cost_line(config) + "; taker entry, no maker line",
            "start_ms": start_ms, "end_ms": end_ms,
            "window": f"break bar in [{es._iso(start_ms)}, {es._iso(end_ms)}) UTC",
            "end_semantics": "date-only --end = that UTC midnight, exclusive; bars closing "
                             "after it are never read",
            "symbols": sorted(symbols), "live_symbols": sorted(live),
            "holdout_opened": bool(args.open_holdout), "variants_tried": VARIANTS_K,
            "trigger_kinds": TRIGGER_KINDS, "aligned_only": ALIGNED_ONLY,
            "fixed_target_r": FIXED_TARGET_R, "min_trades": MIN_TRADES,
            "bootstrap_level": BOOTSTRAP_LEVEL, "ob_dist_buckets": OB_DIST_BUCKETS,
            "cache_dir": str(args.cache_dir), "timeframes": [ENTRY_TF, BIAS_TF],
            "luxalgo": (config.get("smc_v2", {}) or {}).get("luxalgo", {})}


def _run_symbols(cache, symbols: Sequence[str], config: dict, start_ms: int,
                 end_ms: int) -> Tuple[list, dict, dict, dict]:
    rows: list = []
    controls: Dict[str, list] = {v: [] for v in VARIANTS}
    skipped = {v: 0 for v in VARIANTS}
    counts: dict = {}
    for sym in symbols:
        out = study_symbol(sym, es._load(cache, sym, ENTRY_TF, start_ms, end_ms, ENTRY_TF_MS),
                           es._load(cache, sym, BIAS_TF, start_ms, end_ms, BIAS_TF_MS),
                           config, start_ms, end_ms)
        rows += out["rows"]
        for v in VARIANTS:
            controls[v] += out["controls"][v]
            skipped[v] += out["control_skipped"][v]
        counts = hs.merge_counts(counts, out["counts"])
        n = Counter(r["variant"] for r in out["rows"] if r["status"] == "filled")
        print(f"{sym}: events {out['counts']['events']}, trades " +
              ", ".join(f"{v} {n[v]}" for v in VARIANTS), flush=True)
    return rows, controls, skipped, counts


def cmd_run(args) -> int:
    import yaml

    from data.cache import OHLCVCache

    start_ms, end_ms = es.parse_date_ms(args.start), es.parse_date_ms(args.end)
    try:
        check_window(end_ms, args.open_holdout)
    except (SeenPeriodError, es.HoldoutError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    live = list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))
    symbols = args.symbols or live
    rows, controls, skipped, counts = _run_symbols(OHLCVCache(Path(args.cache_dir)), symbols,
                                                   config, start_ms, end_ms)
    rep = build_report(_meta(args, config, symbols, live, start_ms, end_ms), rows, controls,
                       skipped, counts, sorted(symbols))
    write_report(rep, Path(args.out))
    print(f"family verdict: {rep['family_verdict']}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the pre-registered event study over cached history")
    r.add_argument("--config", default="configs/config.phase2_1k.yaml")
    r.add_argument("--cache-dir", default="cache/ohlcv", help="OHLCVCache root")
    r.add_argument("--symbols", nargs="*", help="default: config engine.smc_v2_symbols")
    r.add_argument("--start", required=True, help="UTC; date-only = that midnight")
    r.add_argument("--end", required=True,
                   help=f"UTC, exclusive; date-only = that midnight; must be <= {IS_END} "
                        f"or (with --open-holdout) after {SEEN_END}")
    r.add_argument("--out", required=True, help="output prefix (writes .json and .md)")
    r.add_argument("--open-holdout", action="store_true",
                   help=f"required for --end after {HOLDOUT_START} (spec §0; once, gated)")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
