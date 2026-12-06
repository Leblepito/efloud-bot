"""Intrabar SL/TP fill resolution with explicit tie-break.

Spec: docs/superpowers/specs/2026-05-04-backtest-design.md §6.3
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class Bar:
    open: float
    high: float
    low: float
    close: float


def resolve_fill(
    pos, bar: Bar, tie_break: str = "pessimistic",
) -> Tuple[Optional[str], Optional[float]]:
    """Return (level, fill_price) for the position, or (None, None) if no level hit.

    ``pos`` must expose: .direction ("LONG"|"SHORT"), .entry, .sl, .tp1

    Tie-break when both SL and TP are touched in the same bar (BT-17):
      "pessimistic" (DEFAULT) → SL wins. OHLC cannot tell us which came first.
      "open_heuristic"        → legacy: bar.open side of entry decides. OPTIMISTIC,
                                inflates win_rate when both levels fit inside one
                                bar's range. Kept only to reproduce old reports.
      "optimistic"            → TP always wins. Upper bound of the uncertainty band.

    Fill formula (pessimistic / realistic gap handling):
      SL fill: min(bar.open, sl)  for LONG   — gap-down worsens fill
               max(bar.open, sl)  for SHORT  — gap-up worsens fill
      TP fill: max(bar.open, tp1) for LONG   — open already past target → fill at open
               min(bar.open, tp1) for SHORT  — open already past target → fill at open
    """
    sl_hit = (
        (pos.direction == "LONG" and bar.low <= pos.sl) or
        (pos.direction == "SHORT" and bar.high >= pos.sl)
    )
    tp_hit = (
        (pos.direction == "LONG" and bar.high >= pos.tp1) or
        (pos.direction == "SHORT" and bar.low <= pos.tp1)
    )

    if not sl_hit and not tp_hit:
        return (None, None)

    if sl_hit and not tp_hit:
        return ("SL", _adverse_fill(bar.open, pos.sl, pos.direction, "SL"))

    if tp_hit and not sl_hit:
        return ("TP1", _adverse_fill(bar.open, pos.tp1, pos.direction, "TP"))

    # ---- Both hit in the SAME bar: order is UNKNOWABLE from OHLC ----
    # BT-17 (2026-07-25): the old rule was "LONG + bar.open >= entry -> TP won".
    # That is an OPTIMISTIC guess, and it is catastrophic exactly where it is
    # used most: when SL and TP are both narrower than one bar's range, EVERY
    # trade resolves on the first bar and roughly half the ambiguous ones are
    # handed to TP for free. Measured on 2026-07-25 (scalp config, smc v1 leg):
    # median SL 0.15% / TP1 0.297% -> 252 TP1 vs 29 SL, win_rate 84.3%,
    # PF 7.22, median hold ONE 5m bar, median MAE 0.0%. None of that is real;
    # it is this tie-break. The smc v2 leg (SL 2.33% / TP1 2.23%, far wider
    # than a 5m bar) was unaffected, so the comparison gate was scoring an
    # honest strategy against a fabricated baseline and REJECTing everything.
    #
    # Convention now: SL wins ties (pessimistic). Standard for OHLC backtests
    # and the only choice that cannot flatter a strategy. Pass
    # tie_break="open_heuristic" to reproduce the old behaviour; the spread
    # between the two IS the intrabar uncertainty of the result.
    if tie_break == "open_heuristic":
        if pos.direction == "LONG":
            if bar.open < pos.entry:
                return ("SL", _adverse_fill(bar.open, pos.sl, pos.direction, "SL"))
            return ("TP1", _adverse_fill(bar.open, pos.tp1, pos.direction, "TP"))
        if bar.open > pos.entry:
            return ("SL", _adverse_fill(bar.open, pos.sl, pos.direction, "SL"))
        return ("TP1", _adverse_fill(bar.open, pos.tp1, pos.direction, "TP"))

    if tie_break == "optimistic":
        return ("TP1", _adverse_fill(bar.open, pos.tp1, pos.direction, "TP"))

    return ("SL", _adverse_fill(bar.open, pos.sl, pos.direction, "SL"))


def _adverse_fill(bar_open: float, trigger: float, direction: str, kind: str) -> float:
    """Pessimistic/realistic fill price.

    SL: min(open, trigger) for LONG, max(open, trigger) for SHORT — gap-through worsens fill.
    TP: max(open, trigger) for LONG, min(open, trigger) for SHORT — fill at open if past target.
    """
    if kind == "SL":
        return min(bar_open, trigger) if direction == "LONG" else max(bar_open, trigger)
    # TP
    return max(bar_open, trigger) if direction == "LONG" else min(bar_open, trigger)


def resolve_exit(pos, bar: Bar) -> Tuple[Optional[str], Optional[float]]:
    """Exchange-parity exit for one bar (spec 2026-11-07 §3.2), pessimistic.

    Live (``exchange.OrderManager``): TP1 closes 50 % (100 % when ``tp2`` is None)
    and moves the stop to break-even; TP2 closes the rest. ``pos`` exposes
    ``.direction .sl .tp1 .tp2 .tp1_hit``. Order inside one bar: SL first, then
    TP1; TP2 is only considered once TP1 was hit on an earlier bar. Fills gap to
    the open. The backtest engine calls ``resolve_exits``, which adds the
    same-bar TP2 fill on the TP1 bar.
    """
    long = pos.direction == "LONG"
    if (bar.low <= pos.sl) if long else (bar.high >= pos.sl):
        return "SL", (min(bar.open, pos.sl) if long else max(bar.open, pos.sl))
    if not pos.tp1_hit:
        if (bar.high >= pos.tp1) if long else (bar.low <= pos.tp1):
            return "TP1", (max(bar.open, pos.tp1) if long else min(bar.open, pos.tp1))
        return None, None
    if pos.tp2 is not None and ((bar.high >= pos.tp2) if long else (bar.low <= pos.tp2)):
        return "TP2", (max(bar.open, pos.tp2) if long else min(bar.open, pos.tp2))
    return None, None


def resolve_exits(pos, bar: Bar) -> List[Tuple[str, float]]:
    """Every exchange fill for one bar, in fill order (bt-02, audit M1 / FE-3).

    Live, TP1 and TP2 rest on the exchange at the same time. The stop moves to
    break-even when the bot's reconcile sees the TP1 fill, and reconcile runs
    every ``operation.check_interval_sec`` = 30 s
    (``configs/config.phase2_1k.yaml:314``; ``backend/bot_runner.py`` ``_run_loop``
    -> ``exchange.OrderManager.reconcile`` -> ``_move_sl_to_breakeven``,
    ``exchange/__init__.py:1512``). So the break-even stop can already be
    resting INSIDE the TP1 bar: a bar that fills TP1, retraces to entry and
    only then reaches TP2 exits the remainder at break-even live.

    MODELLING ASSUMPTION: on a bar that crosses TP1 and TP2 without touching
    the ORIGINAL stop (``resolve_exit`` checks that stop first, SL-first on an
    ambiguous bar), TP2 is assumed to fill before any retrace to break-even.
    OHLC cannot order the two, so this is a small OPTIMISTIC bias when the
    bar's low (LONG) / high (SHORT) is at or beyond entry. Denying TP2 whenever
    the bar touches entry is not used: almost every TP1 bar opens near entry,
    so it would undo the same-bar TP2 fill (audit M1) on nearly every bar.
    TP2 is gapped to the open like every other fill.
    """
    level, price = resolve_exit(pos, bar)
    if level is None:
        return []
    fills = [(level, price)]
    if level == "TP1" and pos.tp2 is not None:
        long = pos.direction == "LONG"
        if (bar.high >= pos.tp2) if long else (bar.low <= pos.tp2):
            fills.append(("TP2", max(bar.open, pos.tp2) if long else min(bar.open, pos.tp2)))
    return fills
