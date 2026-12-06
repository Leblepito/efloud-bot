"""bt-09 (audit 2026-12-05 M6 / C12): the one canonical trading-cost model.

Every NET R that feeds the ADR-0011 gate comes from here: the backtest run
(``run_backtest`` charges the same primitives pathwise), the forward shadow
resolver (``scripts/routines/resolve_signals.py``) and the FVG offline replay
(``tools/fvg_offline_replay.py``). Parameters come from the config
``backtest:`` block, fail-closed.

Model (identical to ``backtest/engine.py`` + ``backtest/metrics.py``):
- slippage: per-leg bp, trader-adverse (``backtest.slippage.adverse_fill``);
  entry leg on the fill, SL leg on stops and break-even, TP leg on targets;
- commission: ``commission_pct`` on entry + exit notional
  (``apply_commission_costs``);
- funding: ``funding_pct_per_8h`` on the notional still open at each
  00/08/16 UTC stamp, always a cost (``funding_notional`` /
  ``apply_funding_costs``);
- R: NET pnl / (|filled entry - initial stop| x size) (``metrics.net_r``).

Imports only ``backtest.slippage`` and ``backtest.metrics`` (numpy/pandas): no
orchestrator, no exchange client.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

import pandas as pd

from backtest.metrics import (
    apply_commission_costs, apply_funding_costs, funding_notional, net_r,
)
from backtest.slippage import SlippageConfig, adverse_fill, slippage_from_config

# (raw price or None for "BE", fraction of the entered size, "SL" | "TP" | "BE", fill time)
ExitLeg = Tuple[Optional[float], float, str, object]


@dataclass(frozen=True)
class CostModel:
    commission_pct: float       # per leg, percent of notional
    funding_pct_per_8h: float   # percent of open notional per funding stamp
    slippage: SlippageConfig


def resolve_cost_rates(config: dict, commission_pct: float | None,
                       funding_pct_per_8h: float | None) -> tuple[float, float]:
    """bt-06 / M5 (audit 2026-12-05 C5): cost rates, fail-closed.

    Each rate comes from the explicit argument, else the config ``backtest:``
    block. A config without the block (or without either key) used to fall back
    to 0.0 and silently run GROSS; it now raises. A deliberate gross run passes
    ``commission_pct=0.0, funding_pct_per_8h=0.0`` explicitly.
    """
    bt = config.get("backtest")
    bt = bt if isinstance(bt, dict) else {}
    rates = []
    for key, explicit in (("commission_pct", commission_pct),
                          ("funding_pct_per_8h", funding_pct_per_8h)):
        if explicit is None and bt.get(key) is None:
            raise ValueError(
                f"backtest cost rate missing: config has no backtest.{key} and none was "
                f"passed. Add a backtest: block (commission_pct, funding_pct_per_8h) or "
                f"pass {key}= explicitly; a missing block no longer runs gross.")
        rates.append(float(explicit if explicit is not None else bt[key]))
    return rates[0], rates[1]


def cost_model_from_config(config: dict) -> CostModel:
    """The canonical cost parameters from the config ``backtest:`` block (fail-closed)."""
    cp, fp = resolve_cost_rates(config, None, None)
    return CostModel(commission_pct=cp, funding_pct_per_8h=fp,
                     slippage=slippage_from_config(config))


def trade_net_r(direction: str, entry: float, sl: float, exits: Sequence[ExitLeg],
                opened_at, cost: CostModel) -> float | None:
    """NET R of one trade under the canonical cost model.

    ``entry`` is the unslipped entry price (the decision-bar close the backtest
    fills at), ``sl`` the initial stop, ``exits`` the legs in fill order with
    fractions summing to 1. A ``"BE"`` leg is the break-even stop: it exits at
    the FILLED entry (live moves the stop to the average fill,
    ``lifecycle.partial_close``) with SL-leg slippage. ``opened_at`` and each
    leg's time are naive-UTC timestamps (anything ``pd.Timestamp`` accepts).
    ``None`` when the initial risk is zero.
    """
    if abs(sum(float(f) for _, f, _, _ in exits) - 1.0) > 1e-9:
        raise ValueError(f"exit fractions must sum to 1: {[f for _, f, _, _ in exits]}")
    sign = 1.0 if direction == "LONG" else -1.0
    fill = adverse_fill(float(entry), direction, "entry", cost.slippage)
    pnl, last_px, legs = 0.0, fill, []
    for price, frac, leg, ts in exits:
        if leg not in ("SL", "TP", "BE"):
            raise ValueError(f"unknown exit leg {leg!r}")
        raw = fill if leg == "BE" else float(price)
        last_px = adverse_fill(raw, direction, "TP" if leg == "TP" else "SL", cost.slippage)
        pnl += sign * (last_px - fill) * float(frac)
        legs.append((pd.Timestamp(ts), float(frac)))
    # size 1: R is size-invariant. The record mirrors serialize_trade's fields.
    rec = {"id": 0, "entry": fill, "exit": last_px, "size": 1.0, "pnl": pnl, "sl": float(sl)}
    [rec], _, _ = apply_commission_costs([rec], 0.0, cost.commission_pct)
    notional = funding_notional(pd.Timestamp(opened_at), max(ts for ts, _ in legs), fill,
                                1.0, legs)
    [rec], _, _ = apply_funding_costs([rec], 0.0, cost.funding_pct_per_8h, {0: notional})
    return net_r(rec)
