"""Backtest metrics aggregation."""
from __future__ import annotations

import numpy as np
import pandas as pd

# Profit factor sentinel: used when there are wins but zero losses (perfect trader).
# Plain 999.0 is JSON-serializable; float("inf") is not. Consumers should treat
# any value >= 999 as "effectively infinite — perfect record".
_PROFIT_FACTOR_INFINITY_PROXY = 999.0


def serialize_trade(p) -> dict:
    # Initial SL is what was set at open time. Position.sl can move to break-even
    # on TP1 hit; initial_sl preserves the original zone for visualization.
    initial_sl = getattr(p, "initial_sl", None) or float(p.sl)
    return {
        "id": p.id,  # S2b: stable key to map funding (sim-time holding) per trade
        "symbol": p.symbol,
        "direction": p.direction,
        "entry": float(p.avg_entry_price),
        "exit": float(p.exits[-1].price) if p.exits else None,
        # Total entered size — used by the S2 commission model (round-trip taker
        # fee on entry + exit notional). For a fully-closed trade, exit size == entry size.
        "size": float(getattr(p, "total_size_entered", 0.0)),
        "pnl": float(p.realized_pnl),
        "exit_reason": p.exits[-1].reason if p.exits else None,
        "opened_at": str(p.opened_at),
        "closed_at": str(p.closed_at) if p.closed_at else None,
        # Zone fields — original SL/TP1/TP2 set at entry (not mutated post-open)
        "sl": float(initial_sl),
        "tp1": float(p.tp1),
        # tp2=None is a valid SMC v2 single-target marker (PR #S5.5).
        # JSON serializes None as null; downstream consumers must handle.
        "tp2": float(p.tp2) if p.tp2 is not None else None,
        "sl_moved_to_be": bool(getattr(p, "sl_moved_to_be", False)),
        # MAE/MFE — populated by per-bar update_excursion calls in backtest engine
        "mae_pct": float(getattr(p, "mae_pct", 0.0)),
        "mfe_pct": float(getattr(p, "mfe_pct", 0.0)),
    }


def apply_commission_costs(
    trades: list[dict], balance: float, commission_pct: float,
) -> tuple[list[dict], float, float]:
    """Deduct round-trip taker commission from each trade's pnl and the balance.

    S2: the backtest modelled slippage but no commission. Per-leg fee =
    ``commission_pct`` % of that leg's notional; a round trip charges the entry
    leg + the exit leg: ``rate * size * (entry + exit)``. Making both the
    per-trade pnl AND the final balance net keeps PF / win_rate / sharpe /
    total_return_pct mutually consistent and realistic.

    Comprehensive by construction: works off the closed-trade records, so it
    captures every trade regardless of which path closed it. NOT pathwise, so
    the engine's MTM ``max_drawdown_pct`` stays gross-of-commission (a small,
    documented optimism). Returns ``(net_trades, net_balance, total_commission)``.
    """
    if commission_pct <= 0:
        return trades, balance, 0.0
    rate = commission_pct / 100.0
    total = 0.0
    out: list[dict] = []
    for t in trades:
        size = abs(float(t.get("size", 0.0) or 0.0))
        entry = float(t.get("entry", 0.0) or 0.0)
        exit_px = float(t.get("exit", 0.0) or 0.0)
        commission = rate * size * (entry + exit_px)
        total += commission
        nt = dict(t)
        nt["pnl"] = float(t.get("pnl", 0.0) or 0.0) - commission
        nt["commission"] = round(commission, 6)
        out.append(nt)
    return out, balance - total, total


_FUNDING_INTERVAL = pd.Timedelta(hours=8)


def funding_stamps(open_ts, close_ts) -> list:
    """bt-06 / L3: Binance USD-M funding stamps (00/08/16 UTC) in ``(open_ts, close_ts]``.

    A fill at a stamp's own instant happens after it (orders fill seconds past
    the boundary), so an entry AT a stamp does not pay it and an exit at or
    after a stamp does. Timestamps are naive UTC (or tz-aware UTC).
    """
    if open_ts is None or close_ts is None or close_ts <= open_ts:
        return []
    first = pd.Timestamp(open_ts).floor("8h") + _FUNDING_INTERVAL
    return list(pd.date_range(first, close_ts, freq="8h"))


def funding_notional(open_ts, close_ts, price: float, size: float, exits) -> float:
    """Sum over the stamps in ``(open_ts, close_ts]`` of the notional open at each.

    ``exits`` is ``[(sim_ts, size), ...]``; an exit at ``sim_ts`` still held its
    size at every stamp ``<= sim_ts``. ``price`` is the cost basis per unit.
    """
    total = 0.0
    for s in funding_stamps(open_ts, close_ts):
        closed = sum(sz for ts, sz in exits if ts < s)
        total += price * max(size - closed, 0.0)
    return total


def apply_funding_costs(
    trades: list[dict], balance: float, funding_pct_per_8h: float,
    funding_notional_by_id: dict,
) -> tuple[list[dict], float, float]:
    """S2b: subtract an average funding drag per trade from pnl + balance.

    cost = rate% × Σ(notional open at each 00/08/16 UTC funding stamp crossed),
    the sum coming from :func:`funding_notional` on the engine's sim-time
    tracking (bt-06 / L3: was ``floor(hours/8)`` periods on the full entry
    notional). Modelled as a SYMMETRIC MAGNITUDE (always a cost) — a constant
    rate cannot represent real funding sign flips (long pays / short receives,
    and the rate itself flips). A per-symbol funding-rate series is a further
    follow-up (S2c). Default rate 0 → no change. Returns
    ``(net_trades, net_balance, total_funding)``.
    """
    if funding_pct_per_8h <= 0:
        return trades, balance, 0.0
    rate = funding_pct_per_8h / 100.0
    total = 0.0
    out: list[dict] = []
    for t in trades:
        funding = rate * float(funding_notional_by_id.get(t.get("id"), 0.0) or 0.0)
        total += funding
        nt = dict(t)
        nt["pnl"] = float(t.get("pnl", 0.0) or 0.0) - funding
        nt["funding"] = round(funding, 6)
        out.append(nt)
    return out, balance - total, total


def net_r(t: dict) -> float | None:
    """bt-08 / M12 (audit MS-11): NET R of one trade record.

    ``pnl / (|entry - sl| * size)``: ``pnl`` is net of every cost applied to the
    record, ``entry`` the filled (slipped) average entry, ``sl`` the initial stop
    (``serialize_trade``). ``None`` when the initial risk is zero (R undefined).
    """
    entry = float(t.get("entry", 0.0) or 0.0)
    sl = float(t.get("sl", 0.0) or 0.0)
    risk = abs(entry - sl) * abs(float(t.get("size", 0.0) or 0.0))
    if risk <= 0:
        return None
    return float(t.get("pnl", 0.0) or 0.0) / risk


def aggregate_metrics(
    trades: list[dict],
    initial_balance: float,
    peak_balance: float,
    final_balance: float,
) -> dict:
    """Compute win_rate, profit_factor, sharpe-like, etc.

    Returns a dict with keys:
        total_trades, wins, losses, win_rate, profit_factor,
        total_return_pct, realized_giveback_pct, sharpe_like, mean_net_R
    """
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] < 0]
    sum_wins = sum(t["pnl"] for t in wins)
    sum_losses = abs(sum(t["pnl"] for t in losses))
    pf = sum_wins / sum_losses if sum_losses > 0 else (_PROFIT_FACTOR_INFINITY_PROXY if sum_wins > 0 else 0.0)

    pnl_pcts = [t["pnl"] / initial_balance * 100 for t in trades]
    rs = [r for r in (net_r(t) for t in trades) if r is not None]
    sharpe = (
        float(np.mean(pnl_pcts)) / float(np.std(pnl_pcts))
        if len(pnl_pcts) > 2 and np.std(pnl_pcts) > 0
        else 0.0
    )

    return {
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
        "profit_factor": round(pf, 2),
        "total_return_pct": round((final_balance - initial_balance) / initial_balance * 100, 2) if initial_balance > 0 else 0.0,
        # realized_giveback_pct: how much of the realized peak balance was given back to final.
        # This is NOT a peak-to-trough across the trade timeline — it's just (peak - final) / peak.
        # The TRUE peak-to-trough MTM drawdown lives in the engine's `max_drawdown_pct` (set per-tick
        # during run_backtest, not here).
        "realized_giveback_pct": (
            round((peak_balance - final_balance) / peak_balance * 100, 2)
            if peak_balance > 0
            else 0.0
        ),
        "sharpe_like": round(sharpe, 2),
        # bt-08 / M12: mean NET R over trades with a defined risk (None if none).
        "mean_net_R": round(float(np.mean(rs)), 4) if rs else None,
    }


def compute_stop_hunt_rate(
    trades: list[dict],
    data: dict,
    entry_tf: str = "15m",
    lookback_bars: int = 4,
) -> float:
    """Fraction of SL exits where price subsequently reached the original tp1.

    A stop-hunt is when an SL fires and price reaches the originally-planned
    tp1 within `lookback_bars` bars after the exit timestamp. This proxies
    the spec §8.2 metric: "SL hit, then price moves to original target within 1h"
    (1h = 4 × 15m bars at the default entry TF).

    Returns 0.0 if there are no SL exits among `trades`.

    Direction semantics:
        LONG  → stop-hunt if any high in next N bars >= tp1
        SHORT → stop-hunt if any low  in next N bars <= tp1
    """
    sl_trades = [t for t in trades if t.get("exit_reason") == "SL"]
    if not sl_trades:
        return 0.0
    hunt_count = 0
    for t in sl_trades:
        sym = t["symbol"]
        sym_data = data.get(sym)
        if sym_data is None or entry_tf not in sym_data:
            continue
        df = sym_data[entry_tf]
        # BT-7 (2026-07-11 review): backtest kayitlarinda closed_at wall-clock'tur
        # (kosu ani) — tarihsel df.index ile asla kesismez ve metrik hep ~0'a
        # cokuyordu (olu metrik). Sim zamani varsa onu kullan; canli/legacy
        # kayitlar closed_at ile calismaya devam eder.
        close_ts = t.get("sim_closed_at") or t.get("closed_at")
        if close_ts is None:
            continue
        closed_at = pd.Timestamp(close_ts)
        after = df.loc[df.index > closed_at].iloc[:lookback_bars]
        if after.empty:
            continue
        tp1 = float(t["tp1"])
        if t["direction"] == "LONG":
            if (after["high"] >= tp1).any():
                hunt_count += 1
        else:  # SHORT
            if (after["low"] <= tp1).any():
                hunt_count += 1
    return hunt_count / len(sl_trades)
