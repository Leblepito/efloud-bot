"""CHoCH -> OB retest -> FVG target event study (offline, pre-registered, 2026-12-06).

Contract: docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md (section refs below are
to that file). Plan: docs/research/2026-12-06-next-choch-ob-fvg-plan.md. No orders, no live
state, no strategy code: detections are read from ``engine/smc_v2/luxalgo.py`` ``analyze``
(one causal pass per symbol, 15m entry + 4h bias), every trade is simulated bar by bar with
the spec's conservative intrabar rules and costed with the canonical ``backtest/costs.py``.

    python tools/choch_ob_event_study.py run --config configs/config.phase2_1k.yaml \\
        --cache-dir cache/ohlcv --start 2025-06-01 --end 2026-06-08 \\
        --out out/choch_is

``--out PREFIX`` writes PREFIX.json (meta + per-variant results + every trade row) and
PREFIX.md. ``--start`` / ``--end`` are UTC; a date-only value is THAT day's UTC midnight and
``--end`` is EXCLUSIVE: only bars whose close is <= --end are read (so ``--end 2026-06-08``
reads nothing from 2026-06-08 on). An ``--end`` later than the holdout start (2026-06-08)
needs ``--open-holdout`` (spec §0). A break bar must open in [start, end).

Modelling choices the spec leaves open (all conservative, fixed before any run):
- funding: opened at the fill bar's OPEN (control: entry bar close); every exit leg is stamped
  at the exit bar's CLOSE (variant D: the TP1 half pays funding to the final exit too);
- variant D: on the TP1 bar TP2 is not credited (it is from the next bar on);
- MFE counts bars after the fill bar, MAE includes the fill bar (control: bars after entry);
- cost-budget bucket (§6) = ex-ante (2 x commission + entry slip + SL slip) / risk, in R;
- win rate = share of trades with gross R > 0;
- control arm (§3) is built for every filled A trade, incl. ones UNRESOLVED at --end;
- a limit order still pending when the data ends is reported as ``pending_at_end``.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest.costs import CostModel, cost_model_from_config, trade_net_r  # noqa: E402
from backtest.slippage import SlippageConfig  # noqa: E402
from engine.smc_v2 import luxalgo as lx  # noqa: E402
from scripts.edge_gate import (  # noqa: E402
    BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED, FAMILY_ALPHA, day_bootstrap_lb,
)

FAMILY = "choch-ob-fvg_15m_10sym_IS-2025-06-01_2026-06-08"           # §0
SPEC_PATH = "docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md"
HOLDOUT_START = "2026-06-08"                                         # §0
ENTRY_TF, BIAS_TF = "15m", "4h"                                      # §0
M15_MS, H4_MS = 15 * 60_000, 4 * 3_600_000
ATR_LEN = 14                     # §1.2 Wilder/RMA ATR on 15m
DISPLACEMENT_ATR = 1.0           # §1.2 body >= 1.0 x ATR14
SL_BUFFER = 0.002                # §1.3 OB distal edge -/+ 0.2 %
MIN_RR = 1.8                     # §1.5 (= config risk.min_rr)
FILL_WINDOW_BARS = 48            # §1.6 (= config smc_v2.luxalgo.pullback_timeout_bars)
TIMEOUT_BARS = 192               # §1.7 48 h of 15m bars
CONTROL_LOOKBACK_BARS = 672      # §3 7 days of 15m bars
ALT_COMMISSION_PCT = 0.05        # §4 second NET level
MAKER_COMMISSION_PCT = 0.02      # §4 maker sensitivity, entry leg
VARIANTS = ("A", "B", "C", "D")  # §2
VARIANTS_K = len(VARIANTS)       # §5.5 alpha / k
MIN_GROSS_MEAN_R = 0.25          # §5.1
MIN_TRADES = 200                 # §5.2
MIN_POSITIVE_SYMBOLS = 6         # §5.3
SESSIONS = ((7, "asia"), (12, "london"), (20, "ny"), (24, "late"))  # §6 UTC hour upper bounds
COST_BUCKETS = ((0.10, "<0.10"), (0.15, "0.10-0.15"), (0.30, "0.15-0.30"))  # §6
QUANTILES = (0.25, 0.50, 0.75, 0.90)  # §6 MFE / MAE
TAG_KEYS = ("internal", "htf", "sweep", "session", "cost_bucket")
_GROSS = CostModel(0.0, 0.0, SlippageConfig(0.0, 0.0, 0.0))


class HoldoutError(ValueError):
    """--end reaches into the sealed holdout without --open-holdout (spec §0)."""


class HistoryError(RuntimeError):
    """Cached data does not cover the requested window."""


@dataclass(frozen=True)
class Bars:
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    open_ms: np.ndarray
    tf_ms: int


@dataclass(frozen=True)
class Fvgs:
    top: np.ndarray
    bot: np.ndarray
    idx: np.ndarray
    mit: np.ndarray
    bull: np.ndarray

    @classmethod
    def from_lux(cls, fvgs: Sequence[lx.LuxFVG]) -> "Fvgs":
        return cls(top=np.array([f.top for f in fvgs], dtype=float),
                   bot=np.array([f.bot for f in fvgs], dtype=float),
                   idx=np.array([f.idx for f in fvgs], dtype=np.int64),
                   mit=np.array([f.mitigated_idx for f in fvgs], dtype=np.int64),
                   bull=np.array([f.bias == lx.BULL for f in fvgs], dtype=bool))


@dataclass(frozen=True)
class Event:
    direction: str      # LONG | SHORT
    t: int              # break bar
    ob_idx: int
    ob_top: float
    ob_bot: float
    internal: bool
    kind: str = "CHoCH"   # LuxBreak.kind (CHoCH | BOS)


@dataclass(frozen=True)
class Exit:
    reason: str
    idx: int
    legs: tuple         # ((price | None, fraction, "SL" | "TP" | "BE"), ...)


@dataclass(frozen=True)
class Ctx:
    symbol: str
    bars: Bars
    atr: np.ndarray
    fvgs: Fvgs
    htf_close_ms: np.ndarray
    htf_dirs: list
    low_pivots: list
    high_pivots: list
    swing_length: int
    models: dict


# ---- detection (§1.1, §1.2, §1.5) ---------------------------------------------

def choch_events(breaks: Sequence[lx.LuxBreak], first_t: int = 0,
                 kinds: Tuple[str, ...] = ("CHoCH",)) -> Tuple[List[Event], dict]:
    """CHoCH breaks (or any ``kinds``) with an OB, deduped on (direction, ob.idx, ob.top,
    ob.bot) over ALL such breaks (first kept); only breaks at bar >= first_t are counted
    and returned."""
    counts = {"choch": 0, "no_ob": 0, "duplicate": 0, "events": 0}
    seen, events = set(), []
    for br in breaks:
        if br.kind not in kinds:
            continue
        inside = br.idx >= first_t
        counts["choch"] += inside
        ob = br.order_block
        if ob is None:
            counts["no_ob"] += inside
            continue
        d = "LONG" if br.direction == lx.BULL else "SHORT"
        key = (d, ob.idx, ob.top, ob.bot)
        if key in seen:
            counts["duplicate"] += inside
            continue
        seen.add(key)
        if inside:
            events.append(Event(d, br.idx, ob.idx, ob.top, ob.bot, br.internal, br.kind))
    counts["events"] = len(events)
    return events, counts


def wilder_atr(b: Bars) -> np.ndarray:
    return lx._rma_atr(b.h, b.l, b.c, ATR_LEN)   # Pine ta.atr (RMA), shared helper


def has_displacement(ev: Event, b: Bars, atr: np.ndarray, f: Fvgs) -> bool:
    """§1.2: a bar in (ob.idx, t] with |close-open| >= 1.0 x ATR14 (that bar's ATR) AND a
    break-direction FVG with ob.idx < f.idx <= t-1."""
    lo, hi = ev.ob_idx + 1, ev.t + 1
    body = np.abs(b.c[lo:hi] - b.o[lo:hi])
    a = atr[lo:hi]
    big = bool(np.any(~np.isnan(a) & (body >= DISPLACEMENT_ATR * np.nan_to_num(a, nan=np.inf))))
    same = f.bull == (ev.direction == "LONG")
    fvg = bool(np.any(same & (f.idx > ev.ob_idx) & (f.idx <= ev.t - 1)))
    return big and fvg


def fvg_targets(direction: str, entry: float, risk: float, f: Fvgs,
                t: int) -> Tuple[Optional[float], Optional[float]]:
    """§1.5 target (near edge of the nearest FVG known and unmitigated at t, either bias,
    >= MIN_RR x risk away) and the next qualifying near edge strictly beyond it (§2 D TP2)."""
    live = (f.idx + 1 <= t) & ((f.mit < 0) | (f.mit > t))
    if direction == "LONG":
        edges = np.sort(f.bot[live & (f.bot > entry)])
        ok = edges[edges - entry >= MIN_RR * risk]
    else:
        edges = -np.sort(-f.top[live & (f.top < entry)])
        ok = edges[entry - edges >= MIN_RR * risk]
    if len(ok) == 0:
        return None, None
    tp = float(ok[0])
    beyond = ok[ok > tp] if direction == "LONG" else ok[ok < tp]
    return tp, (float(beyond[0]) if len(beyond) else None)


def stop_price(ev: Event) -> float:
    return ev.ob_bot * (1 - SL_BUFFER) if ev.direction == "LONG" else ev.ob_top * (1 + SL_BUFFER)


def entry_price(ev: Event, variant: str) -> float:
    if variant == "B":
        return (ev.ob_top + ev.ob_bot) / 2
    return ev.ob_top if ev.direction == "LONG" else ev.ob_bot


# ---- simulation (§1.6, §1.7, §2 D, §3) -----------------------------------------

def _touches(direction: str, b: Bars):
    """(adverse, favourable) touch tests for bar k at a price."""
    if direction == "LONG":
        return (lambda k, px: b.l[k] <= px), (lambda k, px: b.h[k] >= px)
    return (lambda k, px: b.h[k] >= px), (lambda k, px: b.l[k] <= px)


def simulate_fill(direction: str, entry: float, tp: float, b: Bars, t: int) -> Tuple[str, int]:
    """§1.6 limit at ``entry`` active t+1..t+48; target touch first (same bar incl.) cancels."""
    adv, fav = _touches(direction, b)
    for j in range(t + 1, t + FILL_WINDOW_BARS + 1):
        if j >= len(b.c):
            return "pending", -1
        if fav(j, tp):
            return "ran_away", j
        if adv(j, entry):
            return "filled", j
    return "expired", -1


def simulate_exit(direction: str, entry: float, sl: float, tp: float, tp2: Optional[float],
                  b: Bars, start: int, fill_bar: bool = True,
                  timeout_bars: Optional[int] = None) -> Optional[Exit]:
    """§1.7 exit. ``fill_bar``: bar ``start`` is a limit-fill bar (SL only); otherwise the
    trade entered at its close (control arm). SL first on every bar; TIMEOUT at the close of
    bar start+192 (``timeout_bars``, default TIMEOUT_BARS) as an SL leg. With ``tp2`` (§2 D):
    TP1 50 %, stop -> entry (BE); TP1 bar touching BE exits the rest at BE. None = data ends
    first (UNRESOLVED)."""
    adv, fav = _touches(direction, b)
    if fill_bar and adv(start, sl):
        return Exit("SL", start, ((sl, 1.0, "SL"),))
    last = start + (TIMEOUT_BARS if timeout_bars is None else timeout_bars)
    half = False
    for k in range(start + 1, last + 1):
        if k >= len(b.c):
            return None
        if adv(k, entry if half else sl):
            return (Exit("BE", k, ((tp, 0.5, "TP"), (None, 0.5, "BE"))) if half
                    else Exit("SL", k, ((sl, 1.0, "SL"),)))
        if half:
            if fav(k, tp2):
                return Exit("TP2", k, ((tp, 0.5, "TP"), (tp2, 0.5, "TP")))
        elif fav(k, tp):
            if tp2 is None:
                return Exit("TP", k, ((tp, 1.0, "TP"),))
            if adv(k, entry):
                return Exit("BE", k, ((tp, 0.5, "TP"), (None, 0.5, "BE")))
            half = True
    rest = float(b.c[last])
    return Exit("TIMEOUT", last, ((tp, 0.5, "TP"), (rest, 0.5, "SL")) if half
                else ((rest, 1.0, "SL"),))


def excursions(direction: str, entry: float, risk: float, b: Bars, fill_idx: int,
               exit_idx: int, fill_bar: bool = True) -> Tuple[float, float]:
    """(MFE, MAE) in R: MFE over bars after the fill bar, MAE incl. the fill bar."""
    s = 1.0 if direction == "LONG" else -1.0
    fav_px, adv_px = (b.h, b.l) if direction == "LONG" else (b.l, b.h)
    fav = fav_px[fill_idx + 1: exit_idx + 1]
    adv = adv_px[(fill_idx if fill_bar else fill_idx + 1): exit_idx + 1]
    mfe = max(0.0, float(np.max(s * (fav - entry)))) if len(fav) else 0.0
    mae = max(0.0, float(np.max(s * (entry - adv)))) if len(adv) else 0.0
    return mfe / risk, mae / risk


# ---- costs (§4) ----------------------------------------------------------------

def cost_models(config: dict) -> Dict[str, CostModel]:
    net = cost_model_from_config(config)   # canonical, fail-closed
    return {"gross": _GROSS, "net": net,
            "net05": replace(net, commission_pct=ALT_COMMISSION_PCT),
            "maker_base": replace(net, slippage=replace(net.slippage, entry_slip_pct=0.0))}


def trade_rs(direction: str, entry: float, sl: float, legs: tuple, opened_ms: int,
             closed_ms: int, models: Dict[str, CostModel]) -> dict:
    """Gross / NET (config) / NET at 0.05 % / maker-sensitivity R via ``trade_net_r``."""
    ts = pd.Timestamp(int(closed_ms), unit="ms")
    full = [(p, f, leg, ts) for p, f, leg in legs]
    op = pd.Timestamp(int(opened_ms), unit="ms")
    out = {k: trade_net_r(direction, entry, sl, full, op, models[m])
           for k, m in (("gross_r", "gross"), ("net_r", "net"), ("net05_r", "net05"))}
    rebate = (models["net"].commission_pct - MAKER_COMMISSION_PCT) / 100 * entry / abs(entry - sl)
    out["maker_r"] = trade_net_r(direction, entry, sl, full, op, models["maker_base"]) + rebate
    return out


def ex_ante_cost_r(entry: float, risk: float, model: CostModel) -> float:
    s = model.slippage
    return (2 * model.commission_pct + s.entry_slip_pct + s.sl_slip_pct) / 100 * entry / risk


def cost_bucket(x: float) -> str:
    for hi, name in COST_BUCKETS:
        if x < hi:
            return name
    return ">=0.30"


# ---- tags (§2 C, §6) -------------------------------------------------------------

def htf_swing_breaks(lux4, b4: Bars) -> Tuple[np.ndarray, list]:
    """4h SWING breaks (internal False): close times (ascending) and directions."""
    sw = [br for br in lux4.breaks if not br.internal]
    return (np.array([int(b4.open_ms[br.idx]) + b4.tf_ms for br in sw], dtype=np.int64),
            [br.direction for br in sw])


def htf_bias(close_ms: np.ndarray, dirs: list, at_ms: int) -> Optional[str]:
    """Direction of the last 4h swing break whose 4h close <= ``at_ms``."""
    k = int(np.searchsorted(close_ms, at_ms, side="right"))
    return dirs[k - 1] if k else None


def htf_tag(direction: str, bias: Optional[str]) -> str:
    if bias is None:
        return "none"
    return "aligned" if (bias == lx.BULL) == (direction == "LONG") else "counter"


def sweep_tag(ev: Event, low_pivots: list, high_pivots: list, swing_length: int) -> bool:
    """§6: OB distal edge beyond the last swing pivot confirmed by ob.idx."""
    piv = low_pivots if ev.direction == "LONG" else high_pivots
    ok = [px for i, px in piv if i + swing_length <= ev.ob_idx]
    if not ok:
        return False
    return ev.ob_bot < ok[-1] if ev.direction == "LONG" else ev.ob_top > ok[-1]


def session_of(ms: int) -> str:
    hour = (int(ms) // 3_600_000) % 24
    return next(name for hi, name in SESSIONS if hour < hi)


# ---- per-event rows --------------------------------------------------------------

def _iso(ms) -> str:
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").strftime("%Y-%m-%d %H:%M")


def finish_trade(row: dict, ex: Optional[Exit], fill_idx: int, b: Bars,
                 models: Dict[str, CostModel], fill_bar: bool = True) -> dict:
    d, entry, sl = row["direction"], row["entry"], row["sl"]
    risk = abs(entry - sl)
    opened = int(b.open_ms[fill_idx]) + (0 if fill_bar else b.tf_ms)
    tags = {**row.get("tags", {}), "session": session_of(opened),
            "cost_bucket": cost_bucket(ex_ante_cost_r(entry, risk, models["net"]))}
    row = {**row, "status": "filled", "fill_idx": int(fill_idx), "fill_ms": opened,
           "fill_ts": _iso(opened), "tags": tags}
    if ex is None:
        return {**row, "reason": "UNRESOLVED", "exit_idx": None, "exit_close_ms": None,
                "exit_ts": None, "gross_r": None, "net_r": None, "net05_r": None,
                "maker_r": None, "mfe_r": None, "mae_r": None}
    closed = int(b.open_ms[ex.idx]) + b.tf_ms
    mfe, mae = excursions(d, entry, risk, b, fill_idx, ex.idx, fill_bar)
    return {**row, "reason": ex.reason, "exit_idx": int(ex.idx), "exit_close_ms": closed,
            "exit_ts": _iso(closed), **trade_rs(d, entry, sl, ex.legs, opened, closed, models),
            "mfe_r": mfe, "mae_r": mae}


def variant_row(ev: Event, v: str, base: dict, ctx: Ctx) -> dict:
    row = {**base, "variant": v}
    if v == "C" and base["tags"]["htf"] != "aligned":
        return {**row, "status": "not_aligned"}
    entry, sl = entry_price(ev, v), stop_price(ev)
    risk = abs(entry - sl)
    tp, tp2 = fvg_targets(ev.direction, entry, risk, ctx.fvgs, ev.t)
    if tp is None:
        return {**row, "status": "no_target"}
    tp2 = tp2 if v == "D" else None
    row.update(entry=entry, sl=sl, tp=tp, tp2=tp2, target_r=abs(tp - entry) / risk)
    status, j = simulate_fill(ev.direction, entry, tp, ctx.bars, ev.t)
    if status != "filled":
        return {**row, "status": status}
    ex = simulate_exit(ev.direction, entry, sl, tp, tp2, ctx.bars, j)
    return finish_trade(row, ex, j, ctx.bars, ctx.models)


def event_base(ev: Event, ctx: Ctx) -> dict:
    """Variant-independent fields + tags of one event; 4h bias at the break bar's close."""
    b = ctx.bars
    bias = htf_bias(ctx.htf_close_ms, ctx.htf_dirs, int(b.open_ms[ev.t]) + b.tf_ms)
    return {"symbol": ctx.symbol, "direction": ev.direction, "break_ms": int(b.open_ms[ev.t]),
            "break_ts": _iso(b.open_ms[ev.t]), "ob_idx": ev.ob_idx, "ob_top": ev.ob_top,
            "ob_bot": ev.ob_bot,
            "tags": {"internal": ev.internal, "htf": htf_tag(ev.direction, bias),
                     "sweep": sweep_tag(ev, ctx.low_pivots, ctx.high_pivots, ctx.swing_length)}}


def event_rows(ev: Event, ctx: Ctx) -> List[dict]:
    """One outcome row per variant for one CHoCH event."""
    b, base = ctx.bars, event_base(ev, ctx)
    if not has_displacement(ev, b, ctx.atr, ctx.fvgs):
        return [{**base, "variant": v, "status": "invalid_ob"} for v in VARIANTS]
    return [variant_row(ev, v, base, ctx) for v in VARIANTS]


def control_trade(a: dict, b: Bars, models: Dict[str, CostModel]) -> Optional[dict]:
    """§3: market at the close of the bar 672 before the A fill, same %risk and target R."""
    c_idx = a["fill_idx"] - CONTROL_LOOKBACK_BARS
    if c_idx < 0:
        return None
    s = 1.0 if a["direction"] == "LONG" else -1.0
    risk_frac = abs(a["entry"] - a["sl"]) / a["entry"]
    m = s * (a["tp"] - a["entry"]) / abs(a["entry"] - a["sl"])
    px = float(b.c[c_idx])
    sl, tp = px - s * px * risk_frac, px + s * m * px * risk_frac
    row = {"symbol": a["symbol"], "variant": "CONTROL", "direction": a["direction"],
           "entry": px, "sl": sl, "tp": tp, "tp2": None, "target_r": m,
           "a_fill_idx": a["fill_idx"], "tags": {}}
    ex = simulate_exit(a["direction"], px, sl, tp, None, b, c_idx, fill_bar=False)
    return finish_trade(row, ex, c_idx, b, models, fill_bar=False)


# ---- data / window -----------------------------------------------------------------

def parse_date_ms(s: str) -> int:
    """UTC ms; a date-only value is that day's UTC midnight."""
    ts = pd.Timestamp(s)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return int(ts.value // 1_000_000)


def check_holdout(end_ms: int, open_holdout: bool) -> None:
    if end_ms > parse_date_ms(HOLDOUT_START) and not open_holdout:
        raise HoldoutError(f"--end {_iso(end_ms)} UTC is after the holdout start "
                           f"{HOLDOUT_START}; the holdout opens once, with --open-holdout")


def _index_ms(df: pd.DataFrame) -> np.ndarray:
    idx = df.index
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    return idx.as_unit("ms").asi8.astype("int64")


def truncate(df: pd.DataFrame, end_ms: int, tf_ms: int) -> pd.DataFrame:
    """Bars whose CLOSE is <= end_ms: nothing at/after --end is read (§0)."""
    return df[_index_ms(df) + tf_ms <= end_ms]


def bars_from_df(df: pd.DataFrame, tf_ms: int) -> Bars:
    return Bars(*(df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close")),
                open_ms=_index_ms(df), tf_ms=tf_ms)


def build_ctx(symbol: str, df_entry: pd.DataFrame, df4: pd.DataFrame, config: dict,
              end_ms: int, entry_tf_ms: int = M15_MS) -> Tuple[Ctx, "lx.LuxResult"]:
    """Truncate at --end, one causal ``analyze`` pass per timeframe, per-symbol context."""
    de, d4 = truncate(df_entry, end_ms, entry_tf_ms), truncate(df4, end_ms, H4_MS)
    conf = lx.LuxConfig.from_dict((config.get("smc_v2", {}) or {}).get("luxalgo", {}))
    lux, lux4 = lx.analyze(de, conf), lx.analyze(d4, conf)
    b, b4 = bars_from_df(de, entry_tf_ms), bars_from_df(d4, H4_MS)
    close4, dirs4 = htf_swing_breaks(lux4, b4)
    ctx = Ctx(symbol, b, wilder_atr(b), Fvgs.from_lux(lux.fvgs), close4, dirs4,
              lux.swing_low_pivots, lux.swing_high_pivots, conf.swing_length,
              cost_models(config))
    return ctx, lux


def study_symbol(symbol: str, df15: pd.DataFrame, df4: pd.DataFrame, config: dict,
                 start_ms: int, end_ms: int) -> dict:
    ctx, lux = build_ctx(symbol, df15, df4, config, end_ms)
    b = ctx.bars
    first_t = int(np.searchsorted(b.open_ms, start_ms, side="left"))
    events, counts = choch_events(lux.breaks, first_t)
    rows = [r for e in events for r in event_rows(e, ctx)]
    ctrl = [control_trade(r, b, ctx.models) for r in rows
            if r["variant"] == "A" and r["status"] == "filled"]
    counts["control_skipped"] = sum(c is None for c in ctrl)
    return {"rows": rows, "controls": [c for c in ctrl if c is not None], "counts": counts}


# ---- statistics (§5, §6) -----------------------------------------------------------

def resolved(rows: Sequence[dict]) -> List[dict]:
    return [r for r in rows if r.get("gross_r") is not None]


def gross_lb(rows: Sequence[dict], k: int = VARIANTS_K) -> Optional[float]:
    """§5.5 one-sided alpha/k day-clustered bootstrap lower bound of mean gross R."""
    res = resolved(rows)
    opened = pd.DatetimeIndex(pd.to_datetime([r["fill_ms"] for r in res], unit="ms"))
    return day_bootstrap_lb(opened, np.array([r["gross_r"] for r in res], dtype=float),
                            FAMILY_ALPHA / k, BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED)


def per_symbol_mean(rows: Sequence[dict], key: str = "gross_r") -> Dict[str, float]:
    acc: Dict[str, list] = defaultdict(list)
    for r in resolved(rows):
        acc[r["symbol"]].append(r[key])
    return {s: float(np.mean(v)) for s, v in sorted(acc.items())}


def _q(vals: Sequence[float]) -> dict:
    return {f"p{int(q * 100)}": float(np.quantile(vals, q)) for q in QUANTILES} if vals else {}


def _mean(rows: Sequence[dict], key: str) -> Optional[float]:
    return float(np.mean([r[key] for r in rows])) if rows else None


def summarize(rows: Sequence[dict], k: int = VARIANTS_K, maker: bool = True) -> dict:
    """``maker=False`` omits the maker-sensitivity line (rows then need no ``maker_r``)."""
    res = resolved(rows)
    if not res:
        return {"n": 0}
    g = np.array([r["gross_r"] for r in res], dtype=float)
    gain, loss = g[g > 0].sum(), -g[g < 0].sum()
    return {"n": len(res), "win_rate": float(np.mean(g > 0)),
            "mean_gross_r": float(g.mean()), "median_gross_r": float(np.median(g)),
            "mean_net_r": _mean(res, "net_r"), "mean_net05_r": _mean(res, "net05_r"),
            **({"mean_maker_net_r": _mean(res, "maker_r")} if maker else {}),
            "pf_gross": float(gain / loss) if loss > 0 else (999.0 if gain > 0 else 0.0),
            "per_symbol_gross_mean": per_symbol_mean(res), "bootstrap_lb_gross": gross_lb(res, k),
            "mfe_r": _q([r["mfe_r"] for r in res]), "mae_r": _q([r["mae_r"] for r in res])}


def tag_breakdown(rows: Sequence[dict], keys: Sequence[str] = TAG_KEYS) -> dict:
    out = {}
    for key in keys:
        groups: Dict[str, list] = defaultdict(list)
        for r in resolved(rows):
            groups[str(r["tags"][key])].append(r)
        out[key] = {k: {"n": len(v), "mean_gross_r": _mean(v, "gross_r"),
                        "mean_net_r": _mean(v, "net_r")} for k, v in sorted(groups.items())}
    return out


def overlap_rate(rows: Sequence[dict]) -> float:
    """Share of trades whose [fill, exit] bars overlap another trade of the same symbol."""
    by_sym: Dict[str, list] = defaultdict(list)
    for r in rows:
        by_sym[r["symbol"]].append((r["fill_idx"], r["exit_idx"]))
    hit = 0
    for iv in by_sym.values():
        hit += sum(any(j != i and a <= d and c <= b for j, (c, d) in enumerate(iv))
                   for i, (a, b) in enumerate(iv))
    return hit / len(rows) if rows else 0.0


def _crit(value, rule: str, passed: bool) -> dict:
    return {"value": value, "rule": rule, "passed": bool(passed)}


def pregate(rows: Sequence[dict], control_rows: Sequence[dict], symbols: Sequence[str],
            min_trades: int = MIN_TRADES, k: int = VARIANTS_K) -> dict:
    """§5: all five criteria on GROSS R of resolved fills (IS window)."""
    res = resolved(rows)
    n, mean = len(res), _mean(res, "gross_r")
    ctrl = _mean(resolved(control_rows), "gross_r")
    per = per_symbol_mean(res)
    pos = sum(1 for s in symbols if per.get(s, 0.0) > 0)
    lb = gross_lb(res, k)
    crit = {
        "mean_gross_r": _crit(mean, f">= {MIN_GROSS_MEAN_R}",
                              mean is not None and mean >= MIN_GROSS_MEAN_R),
        "n": _crit(n, f">= {min_trades} (UNRESOLVED excluded)", n >= min_trades),
        "positive_symbols": _crit(pos, f">= {MIN_POSITIVE_SYMBOLS} of {len(symbols)} symbols "
                                       f"with gross mean R > 0", pos >= MIN_POSITIVE_SYMBOLS),
        "beats_control": _crit({"variant": mean, "control": ctrl}, "variant gross mean > "
                               "control gross mean",
                               mean is not None and ctrl is not None and mean > ctrl),
        "bootstrap_lb": _crit(lb, f"> 0 (one-sided {FAMILY_ALPHA}/{k}, entry-day "
                                  f"clusters, seed {BOOTSTRAP_SEED})", lb is not None and lb > 0),
    }
    return {"criteria": crit, "verdict": "PASS" if all(c["passed"] for c in crit.values())
            else "FAIL"}


def family_verdict(pregates: Dict[str, dict]) -> str:
    if any(p["verdict"] == "PASS" for p in pregates.values()):
        return "PASS"
    return "CLOSED (no variant passed the pre-gate; spec §5)"


def funnel(rows_v: Sequence[dict], counts: dict) -> dict:
    st = Counter(r["status"] for r in rows_v)
    filled = [r for r in rows_v if r["status"] == "filled"]
    exits = Counter(r["reason"] for r in filled)
    valid = counts["events"] - st["invalid_ob"]
    return {"choch": counts["choch"], "no_ob": counts["no_ob"],
            "duplicate": counts["duplicate"], "events": counts["events"],
            "invalid_ob": st["invalid_ob"], "valid_ob": valid,
            "not_aligned": st["not_aligned"], "no_target": st["no_target"],
            "has_target": valid - st["not_aligned"] - st["no_target"],
            "ran_away": st["ran_away"], "expired": st["expired"],
            "pending_at_end": st["pending"], "filled": len(filled),
            "exits": dict(sorted(exits.items())), "unresolved": exits["UNRESOLVED"],
            "overlap_rate": overlap_rate(resolved(filled))}


def build_report(meta: dict, rows: Sequence[dict], controls: Sequence[dict], counts: dict,
                 symbols: Sequence[str]) -> dict:
    variants = {}
    for v in VARIANTS:
        vr = [r for r in rows if r["variant"] == v]
        filled = [r for r in vr if r["status"] == "filled"]
        variants[v] = {"funnel": funnel(vr, counts), "metrics": summarize(filled),
                       "tags": tag_breakdown(filled),
                       "pregate": pregate(filled, controls, symbols)}
    control = {"metrics": summarize(controls), "skipped_before_data_start":
               counts.get("control_skipped", 0),
               "unresolved": sum(1 for c in controls if c["reason"] == "UNRESOLVED")}
    trades = [r for r in rows if r["status"] == "filled"] + list(controls)
    return {"meta": meta, "family_verdict": family_verdict(
        {v: x["pregate"] for v, x in variants.items()}), "variants": variants,
        "control": control, "trades": trades}


# ---- report ------------------------------------------------------------------------

def _f(x, fmt="+.3f") -> str:
    return "n/a" if x is None else format(x, fmt)


def _md_metrics(m: dict) -> List[str]:
    """The maker NET R column is shown only when ``summarize`` produced it."""
    if not m.get("n"):
        return ["- no resolved trades"]
    mk = "mean_maker_net_r" in m
    return ["| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | " +
            ("maker NET R | " if mk else "") + "PF gross | boot LB |",
            "|---" * (9 if mk else 8) + "|",
            f"| {m['n']} | {m['win_rate']:.0%} | {_f(m['mean_gross_r'])} | "
            f"{_f(m['median_gross_r'])} | {_f(m['mean_net_r'])} | {_f(m['mean_net05_r'])} | " +
            (f"{_f(m['mean_maker_net_r'])} | " if mk else "") + f"{m['pf_gross']:.2f} | "
            f"{_f(m['bootstrap_lb_gross'])} |", "",
            f"- MFE R {m['mfe_r']}", f"- MAE R {m['mae_r']}",
            "- per-symbol gross mean: " + ", ".join(
                f"{s} {v:+.3f}" for s, v in m["per_symbol_gross_mean"].items())]


def _md_variant(v: str, x: dict) -> List[str]:
    out = [f"## Variant {v}: pre-gate {x['pregate']['verdict']}", ""]
    out += [f"- {k}: {c['value']} (rule {c['rule']}) -> {'ok' if c['passed'] else 'FAIL'}"
            for k, c in x["pregate"]["criteria"].items()]
    f = x["funnel"]
    out += ["", "funnel: " + " -> ".join(f"{k} {f[k]}" for k in (
        "choch", "events", "valid_ob", "has_target", "filled")) +
        f" | invalid_ob {f['invalid_ob']}, not_aligned {f['not_aligned']}, no_target "
        f"{f['no_target']}, ran_away {f['ran_away']}, expired {f['expired']}, pending_at_end "
        f"{f['pending_at_end']} | exits {f['exits']} | overlap {f['overlap_rate']:.0%}", ""]
    out += _md_metrics(x["metrics"]) + ["", "| tag | value | n | mean gross R | mean NET R |",
                                        "|---|---|---|---|---|"]
    for key, groups in x["tags"].items():
        out += [f"| {key} | {k} | {g['n']} | {_f(g['mean_gross_r'])} | {_f(g['mean_net_r'])} |"
                for k, g in groups.items()]
    return out + [""]


def render_markdown(rep: dict) -> str:
    m = rep["meta"]
    out = ["# CHoCH -> OB -> FVG event study (pre-gate, spec §5)", ""]
    out += [f"- {k}: {m[k]}" for k in ("family", "spec", "git_sha", "config", "cost", "window",
                                       "symbols", "end_semantics", "holdout_opened") if k in m]
    out += ["", f"**Family verdict: {rep['family_verdict']}**", ""]
    for v, x in rep["variants"].items():
        out += _md_variant(v, x)
    c = rep["control"]
    out += ["## Control arm (spec §3)", "",
            f"- skipped (before data start): {c['skipped_before_data_start']}, "
            f"unresolved: {c['unresolved']}", ""] + _md_metrics(c["metrics"])
    return "\n".join(out) + "\n"


def write_report(rep: dict, prefix: Path) -> None:
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps(rep, indent=1, default=str),
                                           encoding="utf-8")
    prefix.with_suffix(".md").write_text(render_markdown(rep), encoding="utf-8")


def git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _cost_line(config: dict) -> str:
    c = cost_model_from_config(config)
    return (f"canonical (backtest/costs.py): commission {c.commission_pct}%/leg (also "
            f"{ALT_COMMISSION_PCT}%), funding {c.funding_pct_per_8h}%/8h, slip entry "
            f"{c.slippage.entry_slip_pct}% SL {c.slippage.sl_slip_pct}% TP "
            f"{c.slippage.exit_slip_pct}%; gross = zero cost model")


# ---- CLI ---------------------------------------------------------------------------

def _load(cache, sym: str, tf: str, start_ms: int, end_ms: int, tf_ms: int) -> pd.DataFrame:
    df = cache.get(sym, tf)
    if df is None or df.empty:
        raise HistoryError(f"{sym} {tf}: no cached data; run scripts.prefetch_data first")
    ms = _index_ms(df)
    if ms[0] > start_ms or ms[-1] + tf_ms < end_ms:
        raise HistoryError(f"{sym} {tf}: cache {_iso(ms[0])}..{_iso(ms[-1] + tf_ms)} does not "
                           f"cover {_iso(start_ms)}..{_iso(end_ms)} UTC")
    return df


def cmd_run(args) -> int:
    import yaml

    from data.cache import OHLCVCache

    start_ms, end_ms = parse_date_ms(args.start), parse_date_ms(args.end)
    try:
        check_holdout(end_ms, args.open_holdout)
    except HoldoutError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    live = list((config.get("engine", {}) or {}).get("smc_v2_symbols", []))
    symbols = args.symbols or live
    cache = OHLCVCache(Path(args.cache_dir))
    rows, controls, counts = [], [], Counter()
    for sym in symbols:
        out = study_symbol(sym, _load(cache, sym, ENTRY_TF, start_ms, end_ms, M15_MS),
                           _load(cache, sym, BIAS_TF, start_ms, end_ms, H4_MS),
                           config, start_ms, end_ms)
        rows += out["rows"]
        controls += out["controls"]
        counts.update(out["counts"])
        print(f"{sym}: {out['counts']['events']} CHoCH events, fills " + ", ".join(
            f"{v} {sum(1 for r in out['rows'] if r['variant'] == v and r['status'] == 'filled')}"
            for v in VARIANTS), flush=True)
    meta = {"family": FAMILY, "spec": SPEC_PATH, "git_sha": git_sha(), "config": args.config,
            "cost": _cost_line(config), "start_ms": start_ms, "end_ms": end_ms,
            "window": f"break bar in [{_iso(start_ms)}, {_iso(end_ms)}) UTC",
            "end_semantics": "date-only --end = that UTC midnight, exclusive; bars closing "
                             "after it are never read",
            "symbols": sorted(symbols), "live_symbols": sorted(live),
            "holdout_opened": bool(args.open_holdout), "variants_tried": VARIANTS_K,
            "cache_dir": str(args.cache_dir), "timeframes": [ENTRY_TF, BIAS_TF],
            "luxalgo": (config.get("smc_v2", {}) or {}).get("luxalgo", {})}
    rep = build_report(meta, rows, controls, dict(counts), sorted(symbols))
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
