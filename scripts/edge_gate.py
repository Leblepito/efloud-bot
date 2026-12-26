#!/usr/bin/env python3
"""ADR-0011 offline edge gate, computed in code (audit 2026-12-05 H3/H4/M10/M12/M13).

Reads ``backtest.cli`` ``result.json`` files of a candidate arm and a baseline
arm plus a pre-registered spec, and prints GO / NO-GO with every number.

The ADR-0011 text leaves choices open that flip the verdict (audit MS-03). This
script fixes them, the same way every time:

- R per trade = NET pnl / (|entry - initial sl| * size) (``backtest.metrics.net_r``);
  trades of all result files are POOLED (R does not depend on each run's balance);
- IS / OOS split by ENTRY time (``sim_opened_at``) at the spec's registered
  ``oos_start`` date (IS: opened before it; OOS: opened at or after it);
- OOS PF is measured in R on the pooled OOS trades;
- a symbol is NET positive when its sum of R over the whole window is > 0;
- "better than the baseline arm" = pooled OOS mean NET R strictly higher, on
  the same window (identical ``provenance.window`` in every result file).

On top of the original ADR text (revision ``docs/adr/0011-revision-proposal-statistical-power.md``,
accepted 2026-12-26) the verdict also requires the day-clustered bootstrap
lower bound of pooled OOS mean NET R to be > 0 at one-sided level alpha / k
(k = variants tried on this window, from the spec and the variant ledger), at
least 30 LONG and 30 SHORT candidate trades over the whole window, and at least 30
up days and 30 down days of BTC in it (spec ``regime_prices``: CSV ``date,close``).
This only makes the gate stricter; ``verdict_adr_as_written`` shows the ADR-only result.

Two more safeguards and the holdout lock come from the u2Algo-Trade gate (spec
``docs/superpowers/specs/2026-12-24-four-repo-synthesis-design.md``), also stricter-only:

- the paired weekly-block bootstrap lower bound of (candidate - baseline) OOS mean
  NET R must be > 0 at alpha / k, not only the point estimate;
- a candidate that is the baseline minus a few in-sample trades is not promoted;
- when the spec registers ``holdout_start``, a result window that reaches past it is
  an input error unless this family's opening is in ``holdout_ledger``, and k is at
  least the number of families that opened that holdout.

Commission sensitivity: every result is re-costed at 0.05 and 0.07 %/leg (and
its recorded rate); the verdict is GO only if it is GO at every rate.

Input errors (exit 3, fail-closed): gross or funding-less runs; commission, funding
or slippage differing between any two result files; a symbol in two result files
of one arm (double count); a trade with no R or no entry time; a missing or unusable
BTC day in ``regime_prices``.

Exit codes: 0 GO, 1 NO-GO, 3 usage / input error.

Usage:
    python scripts/edge_gate.py --spec spec.yaml --candidate r1.json r2.json ... \\
        --baseline b1.json b2.json ... [--json verdict.json]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest.metrics import net_r  # noqa: E402  (single R definition, M12)

EXIT_GO = 0
EXIT_NO_GO = 1
EXIT_ERROR = 3

# ADR-0011 Decision 1 thresholds (accepted text). Not configurable on purpose.
MIN_WINDOW_DAYS = 180
MIN_SYMBOLS = 10
MIN_TRADES_PER_ARM = 100
MIN_OOS_PF_R = 1.30
MIN_SYMBOL_POSITIVE_SHARE = 0.60

# ADR-0011 revision, option B (H4 / M13): family-wise alpha split over k variants.
FAMILY_ALPHA = 0.05
BOOTSTRAP_SAMPLES = 10_000
BOOTSTRAP_SEED = 20261205
SENSITIVITY_COMMISSION_PCT = (0.05, 0.07)
# Each direction needs its own sample (M13): one regime can fill a one-sided window.
MIN_TRADES_PER_DIRECTION = 30
# Market phase of a UTC day: BTC close against its close 30 days before (spec 2026-12-26).
PHASE_LOOKBACK_DAYS = 30
PHASE_MOVE = 0.05
MIN_DAYS_PER_PHASE = 30
# Nested subset cut: at most 5 % new in-sample trades and 1-29 baseline trades removed.
SUBSET_MAX_NEW_SHARE = 0.05
SUBSET_MIN_REMOVED = 30
_PF_CAP = 999.0  # same sentinel as backtest.metrics (wins, no losses)


class GateError(ValueError):
    """Input that cannot be gate evidence (fail-closed)."""


# ------------------------------------------------------------------ statistics

def _pf(x: np.ndarray) -> float:
    gain, loss = x[x > 0].sum(), -x[x < 0].sum()
    return float(gain / loss) if loss > 0 else (_PF_CAP if gain > 0 else 0.0)


def _mean(x: np.ndarray) -> float | None:
    return float(x.mean()) if len(x) else None


def day_bootstrap_lb(opened: pd.DatetimeIndex, r: np.ndarray, level: float,
                     samples: int, seed: int) -> float | None:
    """Lower ``level`` quantile of pooled mean R, resampling whole ENTRY days.

    Trades opened on the same UTC day are one cluster (audit MS-09: they are not
    independent); each resample draws days with replacement and takes
    total R / total trades of the drawn days.
    """
    if len(r) == 0:
        return None
    codes, uniq = pd.factorize(opened.normalize())
    sum_r = np.bincount(codes, weights=r)
    cnt = np.bincount(codes)
    idx = np.random.default_rng(seed).integers(0, len(uniq), size=(samples, len(uniq)))
    boot = sum_r[idx].sum(axis=1) / cnt[idx].sum(axis=1)
    return float(np.quantile(boot, level))


def paired_week_bootstrap_lb(a: pd.DataFrame, b: pd.DataFrame, level: float,
                             samples: int, seed: int) -> float | None:
    """Lower ``level`` quantile of mean R(a) - mean R(b), both scored on the same
    draw of UTC entry weeks, so noise of trades the arms share cancels.

    A draw that leaves either arm without a trade counts as -inf (fail-closed).
    None = no bound: an empty arm, a single week, or a quantile that is -inf.
    """
    if a.empty or b.empty:
        return None
    codes, weeks = pd.factorize(pd.concat([a.opened, b.opened]).dt.to_period("W"))
    n = len(weeks)
    if n < 2:   # every draw is the same week: no spread, only the point estimate
        return None
    idx = np.random.default_rng(seed).integers(0, n, size=(samples, n))
    means = []
    for part, r in ((codes[:len(a)], a.r), (codes[len(a):], b.r)):
        total = np.bincount(part, weights=r, minlength=n)[idx].sum(axis=1)
        count = np.bincount(part, minlength=n)[idx].sum(axis=1)
        means.append(np.divide(total, count, out=np.full(samples, np.nan), where=count > 0))
    diff = means[0] - means[1]
    diff[np.isnan(diff)] = -np.inf
    lb = float(np.quantile(diff, level, method="lower"))
    return lb if np.isfinite(lb) else None


def subset_cut(cand: pd.DataFrame, base: pd.DataFrame) -> tuple[int, int, bool]:
    """(added, removed, is a small nested cut) of the candidate's trades against the
    baseline's, matched by symbol, direction and entry time."""
    c, b = (set(zip(f.symbol, f.direction, f.opened)) for f in (cand, base))
    added, removed = len(c - b), len(b - c)
    return added, removed, (added <= SUBSET_MAX_NEW_SHARE * len(c)
                            and 0 < removed < SUBSET_MIN_REMOVED)


def concentration(oos: pd.DataFrame) -> dict:
    """OOS mean NET R without the 2 symbols, and without the month, that made the most R.
    A mean <= 0 here says that the result hangs on them. Report only."""
    if oos.empty:
        return {"without_top2_symbols": None, "without_best_month": None}

    def rest(groups, n: int) -> float | None:
        best = oos.r.groupby(groups).sum().nlargest(n).index
        return _mean(oos.r[~groups.isin(best)].to_numpy())
    return {"without_top2_symbols": rest(oos.symbol, 2),
            "without_best_month": rest(oos.opened.dt.strftime("%Y-%m"), 1)}


def _frame(trades: list[dict]) -> pd.DataFrame:
    rows = []
    for t in trades:
        r = net_r(t)
        if r is None:
            raise GateError(f"trade with zero initial risk, R undefined: {t.get('id', t)}")
        opened = pd.Timestamp(t.get("sim_opened_at"))
        if pd.isna(opened):   # would count in n but in neither IS nor OOS
            raise GateError(f"trade without sim_opened_at, IS/OOS undefined: {t.get('id', t)}")
        rows.append((t["symbol"], t.get("direction"), opened,
                     r, float(t.get("pnl", 0.0) or 0.0)))
    return pd.DataFrame(rows, columns=["symbol", "direction", "opened", "r", "pnl"])


def _crit(value, rule: str, passed: bool) -> dict:
    return {"value": value, "rule": rule, "passed": bool(passed)}


def evaluate(candidate: list[dict], baseline: list[dict], *, oos_start, k: int,
             window_days: int, same_window: bool = True, alpha: float = FAMILY_ALPHA,
             samples: int = BOOTSTRAP_SAMPLES, seed: int = BOOTSTRAP_SEED) -> dict:
    """Gate verdict for one cost level. Trades are ``backtest`` trade records."""
    cut = pd.Timestamp(oos_start)
    c, b = _frame(candidate), _frame(baseline)
    is_, oos = c[c.opened < cut], c[c.opened >= cut]
    b_oos = b[b.opened >= cut]
    is_mean, oos_mean = _mean(is_.r.to_numpy()), _mean(oos.r.to_numpy())
    b_oos_mean = _mean(b_oos.r.to_numpy())
    sym_sum = c.groupby("symbol").r.sum()
    sym_share = float((sym_sum > 0).mean()) if len(sym_sum) else 0.0
    oos_pf = _pf(oos.r.to_numpy())

    criteria = {
        "window_days": _crit(window_days, f">= {MIN_WINDOW_DAYS}", window_days >= MIN_WINDOW_DAYS),
        "symbols": _crit(len(sym_sum), f">= {MIN_SYMBOLS}", len(sym_sum) >= MIN_SYMBOLS),
        "n_trades": _crit(len(c), f">= {MIN_TRADES_PER_ARM}", len(c) >= MIN_TRADES_PER_ARM),
        "baseline_n_trades": _crit(len(b), f">= {MIN_TRADES_PER_ARM}",
                                   len(b) >= MIN_TRADES_PER_ARM),
        "is_mean_net_r": _crit(is_mean, "> 0", is_mean is not None and is_mean > 0),
        "oos_mean_net_r": _crit(oos_mean, "> 0", oos_mean is not None and oos_mean > 0),
        "oos_pf_r": _crit(oos_pf, f">= {MIN_OOS_PF_R}", len(oos) > 0 and oos_pf >= MIN_OOS_PF_R),
        "symbols_positive_share": _crit(sym_share, f">= {MIN_SYMBOL_POSITIVE_SHARE}",
                                        sym_share >= MIN_SYMBOL_POSITIVE_SHARE),
        "same_window": _crit(same_window, "identical window in both arms", same_window),
        "beats_baseline_oos_mean_net_r": _crit(
            b_oos_mean, "candidate OOS mean NET R > baseline",
            oos_mean is not None and b_oos_mean is not None and oos_mean > b_oos_mean),
    }
    level = alpha / max(int(k), 1)
    lb = day_bootstrap_lb(pd.DatetimeIndex(oos.opened), oos.r.to_numpy(), level, samples, seed)
    paired_lb = paired_week_bootstrap_lb(oos, b_oos, level, samples, seed)
    added, removed, is_cut = subset_cut(is_, b[b.opened < cut])
    n_dir = min(int((c.direction == d).sum()) for d in ("LONG", "SHORT"))
    safeguards = {
        "n_trades_per_direction": _crit(
            n_dir, f">= {MIN_TRADES_PER_DIRECTION} LONG and SHORT each",
            n_dir >= MIN_TRADES_PER_DIRECTION),
        "oos_day_bootstrap_lb": _crit(
            lb, f"> 0 (one-sided {level:.4g} = {alpha}/k, k={k}, day clusters)",
            lb is not None and lb > 0),
        "oos_paired_baseline_lb": _crit(
            paired_lb, f"> 0 (one-sided {level:.4g}, candidate - baseline, same weeks)",
            paired_lb is not None and paired_lb > 0),
        "not_small_subset_cut": _crit(
            f"+{added}/-{removed}", f"IS trades vs baseline: > {SUBSET_MAX_NEW_SHARE:.0%} new, "
            f"or 0 or >= {SUBSET_MIN_REMOVED} removed", not is_cut),
    }
    adr_go = all(x["passed"] for x in criteria.values())
    go = adr_go and all(x["passed"] for x in safeguards.values())
    by_dir = {d: {"n": int(len(g)), "mean_net_r": float(g.r.mean())}
              for d, g in c.groupby("direction")}
    info = {
        "n_is": int(len(is_)), "n_oos": int(len(oos)),
        "oos_days": int(oos.opened.dt.normalize().nunique()) if len(oos) else 0,
        "mean_net_r": _mean(c.r.to_numpy()),
        "oos_pf_usd": _pf(oos.pnl.to_numpy()),
        "by_direction": by_dir,
        "oos_by_month": {str(m): {"n": int(len(g)), "mean_net_r": float(g.r.mean())}
                         for m, g in oos.groupby(oos.opened.dt.to_period("M"))} if len(oos) else {},
        "oos_concentration": concentration(oos),
        "per_symbol": {s: {"n": int(len(g)), "sum_r": float(g.r.sum()),
                           "mean_r": float(g.r.mean())} for s, g in c.groupby("symbol")},
    }
    return {"criteria": criteria, "safeguards": safeguards, "info": info,
            "verdict_adr_as_written": "GO" if adr_go else "NO-GO",
            "verdict": "GO" if go else "NO-GO"}


# ------------------------------------------------------- spec, ledger, results

def _validate_spec(spec: dict) -> dict:
    for key in ("family", "oos_start", "variants_tried", "regime_prices"):
        if spec.get(key) in (None, ""):
            raise GateError(f"spec needs '{key}' (pre-registered before the runs)")
    try:
        cut = pd.Timestamp(spec["oos_start"])
    except (ValueError, TypeError) as e:
        raise GateError(f"spec oos_start is not a date: {spec['oos_start']!r}") from e
    if pd.isna(cut):
        raise GateError(f"spec oos_start is not a date: {spec['oos_start']!r}")
    if cut.tzinfo is not None:   # trade times are naive UTC (backtest.cli _end_ms)
        cut = cut.tz_convert("UTC").tz_localize(None)
    if int(spec["variants_tried"]) < 1:
        raise GateError("spec variants_tried must be >= 1")
    if spec.get("holdout_start") and not spec.get("holdout_ledger"):
        raise GateError("spec holdout_start needs 'holdout_ledger'")
    return {**spec, "oos_start": str(cut)}


def load_spec(path) -> dict:
    with open(path, encoding="utf-8") as f:
        spec = yaml.safe_load(f) or {}
    return _validate_spec(spec)


def variant_count(spec: dict) -> int:
    """k = the larger of the spec's ``variants_tried`` and the number of distinct
    variants the ledger lists for the spec's ``family`` (audit M10 / MS-05)."""
    k = int(spec["variants_tried"])
    ledger = spec.get("ledger")
    if ledger:
        names = set()
        for line in Path(ledger).read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("family") == spec["family"]:
                    names.add(row.get("variant"))
        k = max(k, len(names))
    return k


def holdout_openings(spec: dict, windows: list[tuple[str, str]]) -> int:
    """Families that opened the spec's holdout; 0 when no result window reads it.

    Raises when a window reaches past ``holdout_start`` and this family's opening
    is not in the ledger: the opening is written before the run, never after it.
    """
    if not spec.get("holdout_start"):
        return 0
    start = pd.Timestamp(spec["holdout_start"])
    if all(pd.Timestamp(end) <= start for _, end in windows):
        return 0
    lines = Path(spec["holdout_ledger"]).read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    families = {row["family"] for row in rows if pd.Timestamp(row["holdout_start"]) == start}
    if spec["family"] not in families:
        raise GateError(f"window reads the holdout from {start.date()} but family "
                        f"{spec['family']!r} has no opening in {spec['holdout_ledger']}")
    return len(families)


def _window(res: dict) -> tuple[str, str]:
    try:
        w = res["provenance"]["window"]
        return str(pd.Timestamp(w["start"])), str(pd.Timestamp(w["end"]))
    except (KeyError, TypeError) as e:
        raise GateError("result has no provenance.window (run with backtest.cli --end)") from e


def day_phases(path, start: str, end: str) -> tuple[pd.Series, str]:
    """("up" / "down" / "flat" for every UTC day of the window, SHA-256 of the file)."""
    raw = Path(path).read_bytes()
    try:
        prices = pd.read_csv(io.BytesIO(raw))
        close = pd.Series(pd.to_numeric(prices["close"]).to_numpy(float),
                          index=pd.to_datetime(prices["date"], format="%Y-%m-%d"))
    except (KeyError, ValueError) as e:
        raise GateError(f"{path}: needs the columns date (YYYY-MM-DD) and close: {e}") from e
    if close.index.has_duplicates:
        raise GateError(f"{path}: a date is listed twice")
    last = (pd.Timestamp(end) - pd.Timedelta(1, "ns")).normalize()    # the end is exclusive
    days = pd.date_range(pd.Timestamp(start).normalize(), last)
    back = pd.Timedelta(days=PHASE_LOOKBACK_DAYS)
    needed = close.reindex(pd.date_range(days[0] - back, last))
    bad = needed.index[~(np.isfinite(needed) & (needed > 0))]
    if len(bad):
        raise GateError(f"{path}: {len(bad)} BTC days missing or not a price, first {bad[0].date()}")
    # rounded: 105 against 100 is exactly 5 %, not a float hair above it
    move = np.round(needed[days].to_numpy() / needed[days - back].to_numpy() - 1, 9)
    phase = np.select([move > PHASE_MOVE, move < -PHASE_MOVE], ["up", "down"], "flat")
    return pd.Series(phase, index=days), hashlib.sha256(raw).hexdigest()


def market_phase(trades: list[dict], phases: pd.Series, sha256: str) -> dict:
    """Day counts (the requirement) and candidate trades by phase of the entry day (report only)."""
    c = _frame(trades)
    of_trade = c.opened.dt.normalize().map(phases)
    return {"up_days": int((phases == "up").sum()), "down_days": int((phases == "down").sum()),
            "flat_days": int((phases == "flat").sum()), "prices_sha256": sha256,
            "by_phase": {p: {"n": int(len(g)), "mean_net_r": float(g.r.mean())}
                         for p, g in c.groupby(of_trade)}}


def recost(trades: list[dict], recorded_pct: float, pct: float) -> list[dict]:
    """Re-price commission from ``recorded_pct`` to ``pct`` %/leg with the
    ``backtest.metrics.apply_commission_costs`` formula: rate * size * (entry + exit)."""
    d = (recorded_pct - pct) / 100.0
    return [{**t, "pnl": float(t.get("pnl", 0.0) or 0.0)
             + d * abs(float(t.get("size", 0.0) or 0.0))
             * (float(t.get("entry", 0.0) or 0.0) + float(t.get("exit", 0.0) or 0.0))}
            for t in trades]


def _check_costs(results: list[dict]) -> float:
    """Every result must be NET (commission and funding > 0) at the same cost
    model; returns the recorded commission %/leg."""
    rates = {float(r.get("commission_pct") or 0.0) for r in results}
    if any(x <= 0 for x in rates):
        raise GateError("gross run (commission_pct <= 0) is not gate evidence")
    if len(rates) != 1:
        raise GateError(f"results use different commission rates: {sorted(rates)}")
    funding = [r.get("funding_pct_per_8h") for r in results]
    if any(f is None or float(f) <= 0 for f in funding):
        raise GateError("run without funding (funding_pct_per_8h missing or <= 0) "
                        "is not gate evidence")
    if len({float(f) for f in funding}) != 1:
        raise GateError(f"results use different funding rates: {sorted(set(map(float, funding)))}")
    slippage = {json.dumps(r.get("slippage"), sort_keys=True) for r in results}
    if len(slippage) != 1:
        raise GateError(f"results use different slippage: {sorted(slippage)}")
    return rates.pop()


def _check_no_double_count(arm: list[dict], name: str) -> None:
    """Windows are identical, so a symbol in two files of one arm is the same
    trades counted twice (e.g. one file passed twice)."""
    seen: dict = {}
    for i, res in enumerate(arm):
        for sym in {t.get("symbol") for t in res.get("trades", [])}:
            if sym in seen:
                raise GateError(f"{name} arm: symbol {sym} has trades in more than one "
                                f"result file (#{seen[sym]} and #{i})")
            seen[sym] = i


def run_gate(spec: dict, candidate: list[dict], baseline: list[dict], *,
             samples: int = BOOTSTRAP_SAMPLES, seed: int = BOOTSTRAP_SEED) -> dict:
    """Full gate over loaded result dicts; GO only if GO at every cost level."""
    spec = _validate_spec(spec)
    results = candidate + baseline
    if not candidate:
        raise GateError("no candidate result files")
    recorded = _check_costs(results)
    _check_no_double_count(candidate, "candidate")
    _check_no_double_count(baseline, "baseline")
    windows = [_window(r) for r in results]
    cand_windows = windows[:len(candidate)]
    window_days = min((pd.Timestamp(e) - pd.Timestamp(s)).days for s, e in cand_windows)
    openings = holdout_openings(spec, windows)
    k = max(variant_count(spec), openings)
    c_trades = [t for r in candidate for t in r.get("trades", [])]
    b_trades = [t for r in baseline for t in r.get("trades", [])]
    phase = market_phase(c_trades, *day_phases(spec["regime_prices"], *cand_windows[0]))
    phase_days = min(phase["up_days"], phase["down_days"])
    by_rate = []
    for pct in sorted({recorded, *SENSITIVITY_COMMISSION_PCT}):
        res = evaluate(recost(c_trades, recorded, pct), recost(b_trades, recorded, pct),
                       oos_start=spec["oos_start"], k=k, window_days=window_days,
                       same_window=len(set(windows)) == 1, samples=samples, seed=seed)
        crit = _crit(phase_days, f">= {MIN_DAYS_PER_PHASE} BTC up days and down days each",
                     phase_days >= MIN_DAYS_PER_PHASE)
        res["safeguards"]["market_phase_days"] = crit
        if not crit["passed"]:
            res["verdict"] = "NO-GO"
        by_rate.append({"commission_pct": pct, **res})
    gits = [(r.get("provenance") or {}).get("git") or {} for r in results]
    shas = sorted({str(g.get("sha")) + ("+dirty" if g.get("dirty") else "") for g in gits})
    return {
        "verdict": "GO" if all(x["verdict"] == "GO" for x in by_rate) else "NO-GO",
        "verdict_adr_as_written": ("GO" if all(x["verdict_adr_as_written"] == "GO"
                                               for x in by_rate) else "NO-GO"),
        "family": spec["family"], "oos_start": str(pd.Timestamp(spec["oos_start"])),
        "registered_at": spec.get("registered_at"), "k": k,
        "holdout_openings": openings,
        "windows": sorted(set(windows)), "git_sha": shas, "market_phase": phase,
        "cost": {"recorded_commission_pct": recorded,
                 "funding_pct_per_8h": sorted({r.get("funding_pct_per_8h") for r in results},
                                              key=str),
                 "slippage": candidate[0].get("slippage")},
        "by_commission": by_rate,
    }


# ------------------------------------------------------------------------ CLI

def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


def format_report(out: dict) -> str:
    """ASCII-only (Windows cp1252 console)."""
    lines = [f"ADR-0011 edge gate  family={out['family']}  k={out['k']}  "
             f"OOS from {out['oos_start']} (entry time)  registered_at={out['registered_at']}",
             f"windows={out['windows']}  git={out['git_sha']}",
             f"cost: recorded commission {out['cost']['recorded_commission_pct']}%/leg, "
             f"funding {out['cost']['funding_pct_per_8h']}%/8h, slippage {out['cost']['slippage']}"]
    p = out["market_phase"]
    by_phase = " ".join(f"{name}:n={v['n']},R={v['mean_net_r']:.4f}" for name, v in p["by_phase"].items())
    lines.append(f"market_phase (BTC {PHASE_LOOKBACK_DAYS}d move beyond {PHASE_MOVE:.0%}): "
                 f"up={p['up_days']}d down={p['down_days']}d flat={p['flat_days']}d  {by_phase}  "
                 f"prices_sha256={p['prices_sha256'][:12]}")
    for res in out["by_commission"]:
        lines.append(f"-- commission {res['commission_pct']}%/leg: {res['verdict']} "
                     f"(ADR as written: {res['verdict_adr_as_written']})")
        for name, c in {**res["criteria"], **res["safeguards"]}.items():
            mark = "PASS" if c["passed"] else "FAIL"
            lines.append(f"   [{mark}] {name:32s} {_fmt(c['value']):>12s}  {c['rule']}")
        i = res["info"]
        dirs = " ".join(f"{d}:n={v['n']},R={v['mean_net_r']:.4f}"
                        for d, v in i["by_direction"].items())
        lines.append(f"   info: n_is={i['n_is']} n_oos={i['n_oos']} oos_days={i['oos_days']} "
                     f"mean_net_R={_fmt(i['mean_net_r'])} oos_pf_usd={_fmt(i['oos_pf_usd'])} "
                     f"directions {dirs}")
        conc = i["oos_concentration"]
        lines.append(f"   info: OOS mean_net_R without top 2 symbols "
                     f"{_fmt(conc['without_top2_symbols'])}, without best month "
                     f"{_fmt(conc['without_best_month'])} (<= 0: concentrated)")
    lines.append(f"VERDICT: {out['verdict']}  (ADR-0011 as written: {out['verdict_adr_as_written']})")
    return "\n".join(lines)


def _load_json(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", required=True, help="pre-registered gate spec (yaml/json)")
    ap.add_argument("--candidate", nargs="+", required=True, help="candidate result.json files")
    ap.add_argument("--baseline", nargs="*", default=[], help="baseline result.json files")
    ap.add_argument("--json", help="write the full verdict JSON here")
    args = ap.parse_args(argv)
    try:
        spec = load_spec(args.spec)
        out = run_gate(spec, [_load_json(p) for p in args.candidate],
                       [_load_json(p) for p in args.baseline])
    except (GateError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"edge_gate: error: {e}", file=sys.stderr)
        return EXIT_ERROR
    print(format_report(out))
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    return EXIT_GO if out["verdict"] == "GO" else EXIT_NO_GO


if __name__ == "__main__":
    sys.exit(main())
