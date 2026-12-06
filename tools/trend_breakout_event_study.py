"""Donchian trend breakout + ATR stop event study (offline, pre-registered, non-SMC, 2026-12-06).

Contract: docs/research/2026-12-06-trend-breakout-spec.md (section refs "§" below are to that
file). No SMC / LuxAlgo detection is used. Bar loading + truncation at --end, the Wilder ATR
helper, the exit simulator (SL first on every bar, TIMEOUT at a bar close as an SL leg), the
canonical costs (``backtest/costs.py``, gross = zero cost model), the day-clustered bootstrap
(``scripts/edge_gate.py``), metrics and the five-criterion pre-gate are REUSED from
``tools/choch_ob_event_study.py``, not re-implemented. No orders, no live state, no strategy
code.

    python tools/trend_breakout_event_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --start 2021-03-01 --end 2023-08-31 \\
        --out out/trend_breakout_is

``--out PREFIX`` writes PREFIX.json (meta + per-variant results + every trade row) and
PREFIX.md. ``--start`` / ``--end`` are UTC; a date-only value is THAT day's UTC midnight and
``--end`` is EXCLUSIVE: only bars whose close is <= --end are read. A signal bar must open in
[start, end); bars before --start are warm-up only (channel, ATR). Window guards (§0), exit
code 3, checked before anything is read:
- ``--start`` < ``--end``; with ``--end`` <= 2023-08-31, ``--start`` >= 2021-03-01 (IS);
- an ``--end`` in the unused (seen) period (2023-08-31, 2026-06-08] is refused always;
- an ``--end`` after 2026-06-08 needs ``--open-holdout`` and then ``--start`` >= 2026-06-08;
- the config ``backtest.commission_pct`` must be the spec's 0.07 (§4, §5 NET criterion).

Modelling choices this spec leaves open (fixed before any run):
- a signal also needs ATR14[t] finite and > 0 (else d = 0); "no_history" counts window bars
  without a full N-bar channel or ATR; LONG and SHORT cannot fire on one bar (max >= min);
- the "fill" fields of a row are the signal / entry bar t: ``fill_idx`` = t, ``fill_ms`` =
  t's close; funding (``opened_at``), the 4h session tag and the bootstrap entry day use it
  (closed-tool ``finish_trade(fill_bar=False)``); on 1d the bootstrap day is the UTC day after
  the signal bar (its close is midnight), a one-to-one relabelling of the clusters;
- ``signal_ms`` = t's open; the year tag and the window test use it;
- MFE / MAE count bars t+1..exit; ``holding_bars`` = exit bar - t (TIMEOUT = the timeout);
- ``skipped_open`` counts signals on bars t+1..exit bar of an open trade (the exit bar is
  still "open"); an UNRESOLVED trade blocks every later signal of that symbol / variant;
- control (§3): one per trade of EACH variant, incl. trades UNRESOLVED at --end; controls do
  not block / are not blocked; ``entry_ts_ms`` = the entry bar's OPEN time in ms (integer),
  ``symbol`` = the CLI symbol string (e.g. ``BTC/USDT``), hash text
  ``f"{FAMILY}|{symbol}|{entry_ts_ms}"`` UTF-8; same E, d, 3R target, timeout;
- control_match tag = control direction == signal direction (then the two rows coincide);
- 1d rows carry no session tag; the closed tool's cost_bucket tag is dropped (not in §7);
- pre-gate (§5): criteria 1-3, 5 are the closed tool's (zero-trade symbol = not positive,
  strict LB > 0); criterion 4 = gross mean > control gross mean + 0.10 (strict); extra
  criterion ``net_mean_r`` = mean NET R at the config commission (0.07 %) > 0 (strict);
- NET R at 0.07 % and 0.05 % commission, taker entry + entry slippage; no maker line;
- target_r = |TP - E| / d (3.0 up to float rounding); PF sentinel 999, win rate = gross R > 0,
  JSON written with allow_nan=False (closed-tool choices).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import choch_ob_event_study as es  # noqa: E402

FAMILY = "trend-donchian-atr_10sym_IS-2021-03-01_2023-08-31"   # §0
SPEC_PATH = "docs/research/2026-12-06-trend-breakout-spec.md"
IS_START, IS_END = "2021-03-01", "2023-08-31"                   # §0 pre-gate window
SEEN_END = "2026-06-08"                      # §0 unused (seen) period [IS_END, SEEN_END)
HOLDOUT_START = es.HOLDOUT_START             # §0 sealed holdout [2026-06-08, 2026-12-05]
D1_MS = 86_400_000


@dataclass(frozen=True)
class Variant:
    tf: str
    tf_ms: int
    channel: int     # §1.1 N bars, t-N..t-1
    timeout: int     # §1.5 bars after the entry bar


VARIANTS = {"T1": Variant("1d", D1_MS, 20, 40),        # §2 (main)
            "T2": Variant("1d", D1_MS, 55, 60),        # §2
            "T3": Variant("4h", es.H4_MS, 120, 240)}   # §2
VARIANT_IDS = tuple(VARIANTS)
VARIANTS_K = len(VARIANTS)                   # §5.5 alpha / k
BOOTSTRAP_LEVEL = es.FAMILY_ALPHA / VARIANTS_K
ATR_LEN = es.ATR_LEN                         # §1.3 ATR14, Wilder / RMA
SL_ATR_MULT = 2.0                            # §1.3 SL = E -/+ 2.0 x ATR14[t]
TARGET_R = 3.0                               # §1.4 TP = E +/- 3.0 x d
MIN_TRADES = 100                             # §5.2
CONTROL_MARGIN_R = 0.10                      # §5.4 gross > control gross + 0.10 R
MIN_NET_MEAN_R = 0.0                         # §5 extra: NET mean R (0.07 %) > 0
SPEC_COMMISSION_PCT = 0.07                   # §4 config commission the NET gate assumes
TAG_KEYS_1D = ("direction", "control_match", "year", "exit_reason")   # §7
TAG_KEYS_4H = TAG_KEYS_1D + ("session",)                              # §7 session: 4h only


class WindowError(ValueError):
    """--start / --end outside the pre-registered windows (§0)."""


class SeenPeriodError(WindowError):
    """--end inside the unused (already seen) period (§0)."""


class ConfigError(ValueError):
    """Config costs differ from the spec's (§4)."""


def tag_keys(vid: str) -> Tuple[str, ...]:
    return TAG_KEYS_4H if VARIANTS[vid].tf == "4h" else TAG_KEYS_1D


# ---- signals (§1.1) --------------------------------------------------------------------

def signals(b: es.Bars, atr: np.ndarray, n: int) -> Tuple[np.ndarray, np.ndarray]:
    """(direction +1 LONG / -1 SHORT / 0, history_ok) per bar: close[t] vs the high / low
    channel over bars t-N..t-1 (bar t excluded); needs N prior bars and ATR14[t] > 0."""
    hh = pd.Series(b.h).rolling(n, min_periods=n).max().shift(1).to_numpy()
    ll = pd.Series(b.l).rolling(n, min_periods=n).min().shift(1).to_numpy()
    ok = ~np.isnan(hh) & ~np.isnan(atr) & (np.nan_to_num(atr, nan=0.0) > 0)
    sig = np.zeros(len(b.c), dtype=np.int8)
    sig[ok & (b.c > np.nan_to_num(hh, nan=np.inf))] = 1
    sig[ok & (b.c < np.nan_to_num(ll, nan=-np.inf))] = -1
    return sig, ok


# ---- trades (§1.2-§1.5) and control (§3) -----------------------------------------------

def control_direction(symbol: str, entry_ts_ms: int) -> str:
    """§3: parity of the first sha256 byte (even LONG, odd SHORT)."""
    digest = hashlib.sha256(f"{FAMILY}|{symbol}|{int(entry_ts_ms)}".encode("utf-8")).digest()
    return "LONG" if digest[0] % 2 == 0 else "SHORT"


def _simulate(row: dict, b: es.Bars, t: int, vid: str, models: dict) -> dict:
    """Exit from t+1 (SL first, variant TIMEOUT), canonical costs, §7 tags."""
    ex = es.simulate_exit(row["direction"], row["entry"], row["sl"], row["tp"], None, b, t,
                          fill_bar=False, timeout_bars=VARIANTS[vid].timeout)
    out = es.finish_trade(row, ex, t, b, models, fill_bar=False)
    out = {k: v for k, v in out.items() if k != "maker_r"}
    keep = tag_keys(vid)
    tags = {**out["tags"], "exit_reason": out["reason"]}
    hold = None if out["exit_idx"] is None else out["exit_idx"] - t
    return {**out, "holding_bars": hold, "tags": {k: tags[k] for k in keep}}


def _geometry(direction: str, entry: float, risk: float) -> Tuple[float, float]:
    s = 1.0 if direction == "LONG" else -1.0
    return entry - s * risk, entry + s * TARGET_R * risk


def open_trade(symbol: str, b: es.Bars, atr: np.ndarray, t: int, direction: str, vid: str,
               models: dict) -> dict:
    """§1.2-§1.4: market at close[t], SL = E -/+ 2 ATR14[t], TP = E +/- 3 d."""
    entry, risk = float(b.c[t]), SL_ATR_MULT * float(atr[t])
    sl, tp = _geometry(direction, entry, risk)
    signal_ms = int(b.open_ms[t])
    ctrl_dir = control_direction(symbol, signal_ms)
    row = {"symbol": symbol, "variant": vid, "direction": direction, "signal_ms": signal_ms,
           "signal_ts": es._iso(signal_ms), "entry": entry, "sl": sl, "tp": tp, "tp2": None,
           "target_r": abs(tp - entry) / risk, "atr": float(atr[t]),
           "tags": {"direction": direction, "control_match": ctrl_dir == direction,
                    "year": pd.Timestamp(signal_ms, unit="ms").year}}
    return _simulate(row, b, int(t), vid, models)


def control_trade(trade: dict, b: es.Bars, models: dict, vid: str) -> dict:
    """§3: same entry bar, E, d, 3R target and exits; direction from the hash bit."""
    t, entry = trade["fill_idx"], trade["entry"]
    direction = control_direction(trade["symbol"], trade["signal_ms"])
    risk = abs(entry - trade["sl"])
    sl, tp = _geometry(direction, entry, risk)
    row = {"symbol": trade["symbol"], "variant": f"CONTROL_{vid}", "direction": direction,
           "signal_ms": trade["signal_ms"], "signal_ts": trade["signal_ts"], "entry": entry,
           "sl": sl, "tp": tp, "tp2": None, "target_r": abs(tp - entry) / risk,
           "signal_direction": trade["direction"],
           "tags": {"direction": direction, "control_match": direction == trade["direction"],
                    "year": trade["tags"]["year"]}}
    return _simulate(row, b, t, vid, models)


def run_variant(symbol: str, b: es.Bars, atr: np.ndarray, vid: str, first_t: int,
                models: dict) -> Tuple[List[dict], List[dict], dict]:
    """§1.6 one open trade per symbol per variant; signals while open are skipped."""
    sig, ok = signals(b, atr, VARIANTS[vid].channel)
    counts = {"bars": len(b.c) - first_t, "no_history": int(np.sum(~ok[first_t:])),
              "signals": int(np.count_nonzero(sig[first_t:])), "skipped_open": 0}
    trades: List[dict] = []
    busy_until = -1                          # last bar on which the open trade lives
    for t in np.flatnonzero(sig[first_t:]) + first_t:
        if t <= busy_until:
            counts["skipped_open"] += 1
            continue
        r = open_trade(symbol, b, atr, int(t), "LONG" if sig[t] > 0 else "SHORT", vid, models)
        trades.append(r)
        busy_until = len(b.c) if r["exit_idx"] is None else r["exit_idx"]
    controls = [control_trade(r, b, models, vid) for r in trades]
    return trades, controls, counts


def study_symbol(symbol: str, frames: Dict[str, pd.DataFrame], config: dict, start_ms: int,
                 end_ms: int) -> dict:
    """All variants of one symbol; each timeframe truncated at --end before anything else."""
    models = es.cost_models(config)
    rows: List[dict] = []
    controls: Dict[str, list] = {}
    counts: Dict[str, dict] = {}
    for vid, v in VARIANTS.items():
        b = es.bars_from_df(es.truncate(frames[v.tf], end_ms, v.tf_ms), v.tf_ms)
        first_t = int(np.searchsorted(b.open_ms, start_ms, side="left"))
        trades, controls[vid], counts[vid] = run_variant(symbol, b, es.wilder_atr(b), vid,
                                                         first_t, models)
        rows += trades
    return {"rows": rows, "controls": controls, "counts": counts}


# ---- statistics (§5, §7) ------------------------------------------------------------------

def summarize(rows: Sequence[dict]) -> dict:
    return es.summarize(rows, k=VARIANTS_K, maker=False)


def pregate(rows: Sequence[dict], control_rows: Sequence[dict], symbols: Sequence[str]) -> dict:
    """§5 on resolved trades: closed-tool criteria 1-3, 5; criterion 4 with the +0.10 R
    margin; extra NET mean R (config commission) > 0."""
    base = es.pregate(rows, control_rows, symbols, min_trades=MIN_TRADES, k=VARIANTS_K)
    res = es.resolved(rows)
    mean, net = es._mean(res, "gross_r"), es._mean(res, "net_r")
    ctrl = es._mean(es.resolved(control_rows), "gross_r")
    crit = {**base["criteria"],
            "beats_control": es._crit(
                {"variant": mean, "control": ctrl, "margin": CONTROL_MARGIN_R},
                f"variant gross mean > control gross mean + {CONTROL_MARGIN_R}",
                mean is not None and ctrl is not None and mean > ctrl + CONTROL_MARGIN_R),
            "net_mean_r": es._crit(net, f"> {MIN_NET_MEAN_R} (NET at config commission "
                                        f"{SPEC_COMMISSION_PCT} %)",
                                   net is not None and net > MIN_NET_MEAN_R)}
    return {"criteria": crit,
            "verdict": "PASS" if all(c["passed"] for c in crit.values()) else "FAIL"}


def holding_distribution(rows: Sequence[dict]) -> dict:
    """§7 holding bars (exit bar - entry bar) of resolved trades."""
    h = [r["holding_bars"] for r in es.resolved(rows)]
    if not h:
        return {"n": 0}
    return {"n": len(h), "mean": float(np.mean(h)), "min": int(min(h)), **es._q(h),
            "max": int(max(h))}


def funnel(rows_v: Sequence[dict], counts_v: dict) -> dict:
    exits = Counter(r["reason"] for r in rows_v)
    dirs = Counter(r["direction"] for r in rows_v)
    return {**counts_v, "trades": len(rows_v), "long": dirs["LONG"], "short": dirs["SHORT"],
            "exits": dict(sorted(exits.items())), "unresolved": exits["UNRESOLVED"]}


def _variant_report(vid: str, rows_v: Sequence[dict], ctrl: Sequence[dict], counts_v: dict,
                    symbols: Sequence[str]) -> dict:
    match = Counter(r["tags"]["control_match"] for r in rows_v)
    return {"funnel": funnel(rows_v, counts_v), "metrics": summarize(rows_v),
            "tags": es.tag_breakdown(rows_v, tag_keys(vid)),
            "holding_bars": holding_distribution(rows_v),
            "pregate": pregate(rows_v, ctrl, symbols),
            "control": {"metrics": summarize(ctrl), "n_trades": len(ctrl),
                        "direction_match": match[True], "direction_flip": match[False],
                        "unresolved": sum(1 for c in ctrl if c["reason"] == "UNRESOLVED")}}


def build_report(meta: dict, rows: Sequence[dict], controls: Dict[str, list],
                 counts: Dict[str, dict], symbols: Sequence[str]) -> dict:
    variants = {v: _variant_report(v, [r for r in rows if r["variant"] == v], controls[v],
                                   counts[v], symbols) for v in VARIANT_IDS}
    trades = list(rows) + [c for v in VARIANT_IDS for c in controls[v]]
    return {"meta": meta, "family_verdict": es.family_verdict(
        {v: x["pregate"] for v, x in variants.items()}), "variants": variants,
        "trades": trades}


def merge_counts(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + b[k] for k in b}


# ---- report ---------------------------------------------------------------------------------

FUNNEL_PATH = ("bars", "no_history", "signals", "skipped_open", "trades", "unresolved")


def _md_variant(vid: str, x: dict) -> List[str]:
    v = VARIANTS[vid]
    out = [f"## Variant {vid} ({v.tf}, N {v.channel}, timeout {v.timeout}): pre-gate "
           f"{x['pregate']['verdict']}", ""]
    out += [f"- {k}: {c['value']} (rule {c['rule']}) -> {'ok' if c['passed'] else 'FAIL'}"
            for k, c in x["pregate"]["criteria"].items()]
    f = x["funnel"]
    out += ["", "funnel: " + " -> ".join(f"{k} {f[k]}" for k in FUNNEL_PATH) +
            f" | long {f['long']}, short {f['short']} | exits {f['exits']}",
            f"holding bars: {x['holding_bars']}", ""]
    out += es._md_metrics(x["metrics"]) + ["", "| tag | value | n | mean gross R | "
                                           "mean NET R |", "|---|---|---|---|---|"]
    for key, groups in x["tags"].items():
        out += [f"| {key} | {k} | {g['n']} | {es._f(g['mean_gross_r'])} | "
                f"{es._f(g['mean_net_r'])} |" for k, g in groups.items()]
    c = x["control"]
    out += ["", f"### Control {vid} (spec §3)", "",
            f"- trades {c['n_trades']} (direction match {c['direction_match']}, flip "
            f"{c['direction_flip']}), unresolved {c['unresolved']}", ""]
    return out + es._md_metrics(c["metrics"]) + [""]


def render_markdown(rep: dict) -> str:
    m = rep["meta"]
    out = ["# Donchian trend breakout event study (pre-gate, spec §5)", ""]
    out += [f"- {k}: {m[k]}" for k in ("family", "spec", "git_sha", "config", "cost", "window",
                                       "symbols", "end_semantics", "holdout_opened") if k in m]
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


# ---- guards (§0, §4) -----------------------------------------------------------------------

def check_window(start_ms: int, end_ms: int, open_holdout: bool) -> None:
    """IS window, refused seen period, holdout only with --open-holdout (and from its start)."""
    ms = es.parse_date_ms
    if start_ms >= end_ms:
        raise WindowError(f"--start {es._iso(start_ms)} is not before --end {es._iso(end_ms)}")
    if ms(IS_END) < end_ms <= ms(SEEN_END):
        raise SeenPeriodError(f"--end {es._iso(end_ms)} UTC is inside the unused (seen) period "
                              f"({IS_END}, {SEEN_END}]; this family reads only the IS window "
                              f"(--end <= {IS_END}) or, once, the holdout")
    es.check_holdout(end_ms, open_holdout)
    lo = HOLDOUT_START if end_ms > ms(SEEN_END) else IS_START
    if start_ms < ms(lo):
        raise WindowError(f"--start {es._iso(start_ms)} UTC is before {lo}, the start of the "
                          f"window this --end belongs to")


def check_costs(config: dict) -> None:
    got = es.cost_model_from_config(config).commission_pct
    if got != SPEC_COMMISSION_PCT:
        raise ConfigError(f"config backtest.commission_pct {got} != spec {SPEC_COMMISSION_PCT}"
                          " (§4: the NET pre-gate criterion is defined at 0.07 %)")


# ---- CLI ------------------------------------------------------------------------------------

def _meta(args, config: dict, symbols: Sequence[str], live: Sequence[str], start_ms: int,
          end_ms: int) -> dict:
    return {"family": FAMILY, "spec": SPEC_PATH, "git_sha": es.git_sha(),
            "config": args.config, "cost": es._cost_line(config) + "; taker entry, no maker",
            "start_ms": start_ms, "end_ms": end_ms,
            "window": f"signal bar in [{es._iso(start_ms)}, {es._iso(end_ms)}) UTC",
            "end_semantics": "date-only --end = that UTC midnight, exclusive; bars closing "
                             "after it are never read",
            "symbols": sorted(symbols), "live_symbols": sorted(live),
            "holdout_opened": bool(args.open_holdout), "variants_tried": VARIANTS_K,
            "variants": {k: v.__dict__ for k, v in VARIANTS.items()},
            "atr_len": ATR_LEN, "sl_atr_mult": SL_ATR_MULT, "target_r": TARGET_R,
            "min_trades": MIN_TRADES, "control_margin_r": CONTROL_MARGIN_R,
            "bootstrap_level": BOOTSTRAP_LEVEL,
            "control_hash": "sha256(f'{family}|{symbol}|{entry bar open ms}')[0] even=LONG",
            "cache_dir": str(args.cache_dir)}


def _run_symbols(cache, symbols: Sequence[str], config: dict, start_ms: int,
                 end_ms: int) -> Tuple[list, dict, dict]:
    rows: list = []
    controls: Dict[str, list] = {v: [] for v in VARIANT_IDS}
    counts: Dict[str, dict] = {v: {} for v in VARIANT_IDS}
    tfs = {v.tf: v.tf_ms for v in VARIANTS.values()}
    for sym in symbols:
        frames = {tf: es._load(cache, sym, tf, start_ms, end_ms, tf_ms)
                  for tf, tf_ms in tfs.items()}
        out = study_symbol(sym, frames, config, start_ms, end_ms)
        rows += out["rows"]
        for v in VARIANT_IDS:
            controls[v] += out["controls"][v]
            counts[v] = merge_counts(counts[v], out["counts"][v])
        n = Counter(r["variant"] for r in out["rows"])
        print(f"{sym}: trades " + ", ".join(f"{v} {n[v]}" for v in VARIANT_IDS), flush=True)
    return rows, controls, counts


def cmd_run(args) -> int:
    import yaml

    from data.cache import OHLCVCache

    start_ms, end_ms = es.parse_date_ms(args.start), es.parse_date_ms(args.end)
    try:
        check_window(start_ms, end_ms, args.open_holdout)
        config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
        check_costs(config)
    except (WindowError, es.HoldoutError, ConfigError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    live = list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))
    symbols = args.symbols or live
    rows, controls, counts = _run_symbols(OHLCVCache(Path(args.cache_dir)), symbols, config,
                                          start_ms, end_ms)
    rep = build_report(_meta(args, config, symbols, live, start_ms, end_ms), rows, controls,
                       counts, sorted(symbols))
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
    r.add_argument("--start", required=True,
                   help=f"UTC; date-only = that midnight; >= {IS_START} (IS)")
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
