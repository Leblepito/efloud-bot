"""1h entry / 4h bias aligned break -> OB retest -> FVG target event study (offline, 2026-12-06).

Contract: docs/research/2026-12-06-htf-aligned-ob-fvg-spec.md (section refs "§" below are to
that file). Shared event / trade rules (displacement, SL, FVG target, fill / cancel / timeout,
conservative intrabar, costs, control geometry) are the closed 15m family's spec §1.2-§1.8,
§3, §4 (docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md) and are REUSED from
``tools/choch_ob_event_study.py``, not re-implemented here. No orders, no live state, no
strategy code; ``engine/smc_v2/luxalgo.py`` is read only.

    python tools/htf_aligned_event_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --start 2023-09-01 --end 2025-05-14 \\
        --out out/htf_aligned_is

``--out PREFIX`` writes PREFIX.json (meta + per-variant results + every trade row) and
PREFIX.md. ``--start`` / ``--end`` are UTC; a date-only value is THAT day's UTC midnight and
``--end`` is EXCLUSIVE: only bars whose close is <= --end are read. An ``--end`` later than
the holdout start (2026-06-08) needs ``--open-holdout`` (§0). A break bar must open in
[start, end). Bars before --start are warm-up only.

Modelling choices this spec leaves open (fixed before any run):
- every bar count (ATR14, 48-bar fill window, 192-bar TIMEOUT, 672-bar control lookback) is
  in 1h bars (§1.1); the closed tool's constants already hold those numbers;
- 4h alignment (§1.2) = the closed tool's rule: direction of the last 4h SWING break
  (``internal == False``) whose 4h bar CLOSE <= the 1h break bar's close; LONG aligned <=>
  BULL. "none" (no such 4h break yet) and "counter" are both ``not_aligned`` (no trade);
- the trigger set is deduped per variant on (direction, ob.idx, ob.top, ob.bot) over all
  breaks of THAT variant's kinds (first kept): E1 over CHoCH only, E2/E3 over CHoCH + BOS,
  so a BOS that shares an OB with a later CHoCH is the E2 event while E1 keeps the CHoCH;
- E3 cost budget (§2) = closed-tool ``ex_ante_cost_r`` (§6 bucket formula: (2 x commission +
  entry slip + SL slip) / risk, config ``backtest:`` costs at 0.07 %), kept iff <= 0.15 R
  (boundary inclusive, no float tolerance); it is applied after the target exists, so the
  funnel reads ... -> has_target -> cost_filtered -> fills;
- control arm (§3): one per filled trade of EACH variant (E1/E2/E3 controls may share rows),
  incl. fills UNRESOLVED at --end (closed-tool behaviour);
- the IS window [2023-09-01, 2025-05-14) and the unused gap [2025-05-14, 2026-06-08) are not
  enforced by the tool beyond the holdout guard; the run's window is recorded in the meta;
- all other choices (funding stamps, MFE/MAE bars, win rate, pending_at_end, PF sentinel 999
  so the JSON never holds Infinity) are the closed tool's, listed in its docstring.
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

FAMILY = "htf-aligned-ob-fvg_1h-4h_10sym_IS-2023-09-01_2025-05-14"   # §0
SPEC_PATH = "docs/research/2026-12-06-htf-aligned-ob-fvg-spec.md"
SHARED_SPEC_PATH = es.SPEC_PATH                                       # §1 shared rules
IS_START, IS_END = "2023-09-01", "2025-05-14"                         # §0 pre-gate window
HOLDOUT_START = es.HOLDOUT_START                                      # §0 same sealed holdout
ENTRY_TF, BIAS_TF = "1h", "4h"                                        # §0, §1.1
ENTRY_TF_MS, BIAS_TF_MS = 3_600_000, es.H4_MS
VARIANT_KINDS = {"E1": ("CHoCH",), "E2": ("CHoCH", "BOS"), "E3": ("CHoCH", "BOS")}  # §2
VARIANTS = tuple(VARIANT_KINDS)
VARIANTS_K = len(VARIANTS)                    # §5.5 alpha / k
BOOTSTRAP_LEVEL = es.FAMILY_ALPHA / VARIANTS_K
MIN_TRADES = 100                              # §5.2 (ADR-0011 MIN_TRADES_PER_ARM)
MAX_COST_R = 0.15                             # §2 E3 est. round-trip cost / risk
COST_FILTERED = ("E3",)                       # §2 variants with the cost budget
# Closed-family variant C = 4h-aligned only, OB near-edge limit, single 100 % target: exactly
# this spec's §1.2-§1.3 trade, so its row builder is reused and relabelled.
ALIGNED_TRADE = "C"
TAG_KEYS = es.TAG_KEYS + ("break_kind",)       # §6
check_holdout = es.check_holdout


# ---- events (§2) -------------------------------------------------------------------

def trigger_events(breaks, first_t: int, variant: str) -> Tuple[List[es.Event], dict]:
    """The variant's trigger breaks with an OB (closed-tool selection and dedupe)."""
    return kind_events(breaks, first_t, VARIANT_KINDS[variant])


def kind_events(breaks, first_t: int, kinds: Tuple[str, ...]) -> Tuple[List[es.Event], dict]:
    """Breaks of ``kinds`` with an OB (closed-tool selection and dedupe) + funnel counts."""
    events, c = es.choch_events(breaks, first_t, kinds)
    counts = {"breaks": c["choch"], "no_ob": c["no_ob"], "duplicate": c["duplicate"],
              "events": c["events"], "by_kind": dict(sorted(Counter(e.kind for e in events)
                                                            .items()))}
    return events, counts


def within_cost_budget(cost_r: float) -> bool:
    return cost_r <= MAX_COST_R


def event_row(ev: es.Event, variant: str, ctx: es.Ctx) -> dict:
    """One outcome row: invalid_ob | not_aligned | no_target | cost_filtered (E3) |
    ran_away | expired | pending | filled."""
    base = es.event_base(ev, ctx)
    base = {**base, "tags": {**base["tags"], "break_kind": ev.kind}}
    if not es.has_displacement(ev, ctx.bars, ctx.atr, ctx.fvgs):
        return {**base, "variant": variant, "status": "invalid_ob"}
    row = {**es.variant_row(ev, ALIGNED_TRADE, base, ctx), "variant": variant}
    if variant not in COST_FILTERED or "entry" not in row:
        return row
    cost = es.ex_ante_cost_r(row["entry"], abs(row["entry"] - row["sl"]), ctx.models["net"])
    if within_cost_budget(cost):
        return row
    return {**base, "variant": variant, "status": "cost_filtered", "est_cost_r": cost,
            **{k: row[k] for k in ("entry", "sl", "tp", "tp2", "target_r")}}


def variant_controls(rows: Sequence[dict], b: es.Bars, models: dict,
                     variants: Sequence[str] = VARIANTS) -> Tuple[Dict[str, list],
                                                                  Dict[str, int]]:
    """§3: each variant's control arm from its OWN fills (672 1h bars before the fill)."""
    ctrl: Dict[str, list] = {v: [] for v in variants}
    skipped = {v: 0 for v in variants}
    for r in rows:
        if r["status"] != "filled":
            continue
        c = es.control_trade(r, b, models)
        if c is None:
            skipped[r["variant"]] += 1
        else:
            ctrl[r["variant"]].append({**c, "variant": f"CONTROL_{r['variant']}"})
    return ctrl, skipped


def build_ctx(symbol: str, df1h: pd.DataFrame, df4h: pd.DataFrame, config: dict,
              end_ms: int) -> es.Ctx:
    return es.build_ctx(symbol, df1h, df4h, config, end_ms, ENTRY_TF_MS)[0]


def study_symbol(symbol: str, df1h: pd.DataFrame, df4h: pd.DataFrame, config: dict,
                 start_ms: int, end_ms: int) -> dict:
    ctx, lux = es.build_ctx(symbol, df1h, df4h, config, end_ms, ENTRY_TF_MS)
    first_t = int(np.searchsorted(ctx.bars.open_ms, start_ms, side="left"))
    rows, counts = [], {}
    for v in VARIANTS:
        events, counts[v] = trigger_events(lux.breaks, first_t, v)
        rows += [event_row(e, v, ctx) for e in events]
    controls, skipped = variant_controls(rows, ctx.bars, ctx.models)
    return {"rows": rows, "controls": controls, "control_skipped": skipped, "counts": counts}


# ---- statistics (§5) -----------------------------------------------------------------

def summarize(rows: Sequence[dict]) -> dict:
    return es.summarize(rows, k=VARIANTS_K)


def pregate(rows: Sequence[dict], control_rows: Sequence[dict], symbols: Sequence[str]) -> dict:
    """§5 on gross R of resolved fills; criterion 4 against THIS variant's control."""
    return es.pregate(rows, control_rows, symbols, min_trades=MIN_TRADES, k=VARIANTS_K)


def funnel(rows_v: Sequence[dict], counts_v: dict) -> dict:
    f = es.funnel(rows_v, {**counts_v, "choch": counts_v["breaks"]})
    st = Counter(r["status"] for r in rows_v)
    htf = Counter(r["tags"]["htf"] for r in rows_v if r["status"] == "not_aligned")
    fills = Counter(r["tags"]["break_kind"] for r in rows_v if r["status"] == "filled")
    f.pop("choch")
    return {"breaks": counts_v["breaks"], **f, "by_kind": counts_v["by_kind"],
            "not_aligned_counter": htf["counter"], "not_aligned_none": htf["none"],
            "cost_filtered": st["cost_filtered"],
            "fills_by_kind": dict(sorted(fills.items()))}


def _variant_report(rows_v: Sequence[dict], ctrl: Sequence[dict], skipped: int,
                    counts_v: dict, symbols: Sequence[str]) -> dict:
    filled = [r for r in rows_v if r["status"] == "filled"]
    return {"funnel": funnel(rows_v, counts_v), "metrics": summarize(filled),
            "tags": es.tag_breakdown(filled, TAG_KEYS),
            "pregate": pregate(filled, ctrl, symbols),
            "control": {"metrics": summarize(ctrl), "skipped_before_data_start": skipped,
                        "unresolved": sum(1 for c in ctrl if c["reason"] == "UNRESOLVED")}}


def build_report(meta: dict, rows: Sequence[dict], controls: Dict[str, list],
                 control_skipped: Dict[str, int], counts: Dict[str, dict],
                 symbols: Sequence[str]) -> dict:
    variants = {v: _variant_report([r for r in rows if r["variant"] == v], controls[v],
                                   control_skipped[v], counts[v], symbols) for v in VARIANTS}
    trades = [r for r in rows if r["status"] == "filled"]
    trades += [c for v in VARIANTS for c in controls[v]]
    return {"meta": meta, "family_verdict": es.family_verdict(
        {v: x["pregate"] for v, x in variants.items()}), "variants": variants,
        "trades": trades}


# ---- report ------------------------------------------------------------------------

FUNNEL_PATH = ("breaks", "events", "valid_ob", "has_target", "filled")


def _md_variant(v: str, x: dict) -> List[str]:
    out = [f"## Variant {v} ({' + '.join(VARIANT_KINDS[v])}): pre-gate "
           f"{x['pregate']['verdict']}", ""]
    out += [f"- {k}: {c['value']} (rule {c['rule']}) -> {'ok' if c['passed'] else 'FAIL'}"
            for k, c in x["pregate"]["criteria"].items()]
    f = x["funnel"]
    out += ["", "funnel: " + " -> ".join(f"{k} {f[k]}" for k in FUNNEL_PATH) +
            f" | invalid_ob {f['invalid_ob']}, not_aligned {f['not_aligned']} (counter "
            f"{f['not_aligned_counter']}, none {f['not_aligned_none']}), no_target "
            f"{f['no_target']}, cost_filtered {f['cost_filtered']}, ran_away {f['ran_away']}, "
            f"expired {f['expired']}, pending_at_end {f['pending_at_end']} | events by kind "
            f"{f['by_kind']}, fills by kind {f['fills_by_kind']} | exits {f['exits']} | "
            f"overlap {f['overlap_rate']:.0%}", ""]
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
    out = ["# 1h/4h aligned break -> OB -> FVG event study (pre-gate, spec §5)", ""]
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


# ---- CLI ---------------------------------------------------------------------------

def _meta(args, config: dict, symbols: Sequence[str], live: Sequence[str], start_ms: int,
          end_ms: int) -> dict:
    return {"family": FAMILY, "spec": SPEC_PATH, "shared_spec": SHARED_SPEC_PATH,
            "git_sha": es.git_sha(), "config": args.config, "cost": es._cost_line(config),
            "start_ms": start_ms, "end_ms": end_ms,
            "window": f"break bar in [{es._iso(start_ms)}, {es._iso(end_ms)}) UTC",
            "end_semantics": "date-only --end = that UTC midnight, exclusive; bars closing "
                             "after it are never read",
            "symbols": sorted(symbols), "live_symbols": sorted(live),
            "holdout_opened": bool(args.open_holdout), "variants_tried": VARIANTS_K,
            "variant_kinds": VARIANT_KINDS, "min_trades": MIN_TRADES,
            "bootstrap_level": BOOTSTRAP_LEVEL, "max_cost_r": MAX_COST_R,
            "cache_dir": str(args.cache_dir), "timeframes": [ENTRY_TF, BIAS_TF],
            "luxalgo": (config.get("smc_v2", {}) or {}).get("luxalgo", {})}


COUNT_KEYS = ("breaks", "no_ob", "duplicate", "events")


def merge_counts(a: dict, b: dict) -> dict:
    """Sum two per-variant funnel count dicts (symbols -> run)."""
    kinds = Counter(a.get("by_kind", {})) + Counter(b["by_kind"])
    return {**{k: a.get(k, 0) + b[k] for k in COUNT_KEYS}, "by_kind": dict(sorted(kinds.items()))}


def _fills_line(sym: str, rows: Sequence[dict]) -> str:
    n = Counter(r["variant"] for r in rows if r["status"] == "filled")
    return f"{sym}: fills " + ", ".join(f"{v} {n[v]}" for v in VARIANTS)


def _run_symbols(cache, symbols: Sequence[str], config: dict, start_ms: int,
                 end_ms: int) -> Tuple[list, dict, dict, dict]:
    rows: list = []
    controls: Dict[str, list] = {v: [] for v in VARIANTS}
    skipped = {v: 0 for v in VARIANTS}
    counts: Dict[str, dict] = {v: {} for v in VARIANTS}
    for sym in symbols:
        out = study_symbol(sym, es._load(cache, sym, ENTRY_TF, start_ms, end_ms, ENTRY_TF_MS),
                           es._load(cache, sym, BIAS_TF, start_ms, end_ms, BIAS_TF_MS),
                           config, start_ms, end_ms)
        rows += out["rows"]
        for v in VARIANTS:
            controls[v] += out["controls"][v]
            skipped[v] += out["control_skipped"][v]
            counts[v] = merge_counts(counts[v], out["counts"][v])
        print(_fills_line(sym, out["rows"]), flush=True)
    return rows, controls, skipped, counts


def cmd_run(args) -> int:
    import yaml

    from data.cache import OHLCVCache

    start_ms, end_ms = es.parse_date_ms(args.start), es.parse_date_ms(args.end)
    try:
        check_holdout(end_ms, args.open_holdout)
    except es.HoldoutError as e:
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
                   help="UTC, exclusive; date-only = that midnight (nothing from it on is read)")
    r.add_argument("--out", required=True, help="output prefix (writes .json and .md)")
    r.add_argument("--open-holdout", action="store_true",
                   help=f"required for --end after {HOLDOUT_START} (spec §0; once, gated)")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
