"""Default-OFF LuxAlgo-mode keys: ``sl_beyond_liquidity`` and ``single_tp``.

Operator request 2026-12-24: the stop must sit past the liquidity level instead
of at the ATR floor, and one TP order must replace two targets that are often
almost the same price. Both keys live under ``smc_v2.luxalgo`` and are opt-in.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from engine.safe_orchestrator import SafeOrchestrator
from engine.smc_v2 import luxalgo as lx
from engine.smc_v2.setup_state import SetupCandidate, SetupStateStore
from engine.smc_v2.zones import ZoneSpec
from exchange import BinanceClient, OrderManager


def _lux(lows=(), highs=(), equals=(), zones=None):
    return lx.LuxResult("BULL", "BULL", [], [], [], [], list(equals), zones, None, None,
                        swing_high_pivots=[(i, p) for i, p in enumerate(highs)],
                        swing_low_pivots=[(i, p) for i, p in enumerate(lows)])


# --- liquidity_sl (pure) ---------------------------------------------------

def test_long_stop_goes_just_past_nearest_low_beyond_the_base_stop():
    # 99 is inside the base stop, 97 is the nearest pool past it, 90 is farther
    sl = lx.liquidity_sl("LONG", 98.0, _lux(lows=(99.0, 97.0, 90.0)))
    assert sl == pytest.approx(97.0 * 0.998)


def test_short_stop_goes_just_past_nearest_high_beyond_the_base_stop():
    sl = lx.liquidity_sl("SHORT", 102.0, _lux(highs=(101.0, 103.0, 110.0)))
    assert sl == pytest.approx(103.0 * 1.002)


def test_equal_levels_use_the_outer_price_and_only_the_stop_side():
    lux = _lux(equals=[lx.LuxEqual("EQL", 97.0, 97.1, 1, 2), lx.LuxEqual("EQH", 97.8, 97.8, 1, 2)])
    assert lx.liquidity_sl("LONG", 98.0, lux) == pytest.approx(97.0 * 0.998)
    lux = _lux(equals=[lx.LuxEqual("EQH", 103.0, 102.9, 1, 2), lx.LuxEqual("EQL", 102.1, 102.1, 1, 2)])
    assert lx.liquidity_sl("SHORT", 102.0, lux) == pytest.approx(103.0 * 1.002)


def test_trailing_extreme_is_a_pool():
    z = lx.LuxZones(105.0, 95.0)
    assert lx.liquidity_sl("LONG", 98.0, _lux(zones=z)) == pytest.approx(95.0 * 0.998)
    assert lx.liquidity_sl("SHORT", 102.0, _lux(zones=z)) == pytest.approx(105.0 * 1.002)


def test_no_pool_beyond_the_base_stop_returns_none():
    assert lx.liquidity_sl("LONG", 98.0, _lux(lows=(99.0,))) is None
    assert lx.liquidity_sl("SHORT", 102.0, _lux(highs=(101.0,))) is None


# --- wiring through _place_v2_entry_order ----------------------------------

def _cfg(**lux_keys):
    return {
        "structure": {"swing_lookback": 5, "ob_sequential": 5, "body_mode": True,
                      "eq_threshold_pct": 0.1, "range_lookback": 50},
        "fibonacci": {"ote_lower": 0.618, "ote_upper": 0.786, "ext_tp2": 1.618},
        "risk": {"max_open_positions": 7, "min_rr": 1.8, "risk_per_trade_pct": 0.75},
        "safety": {"daily_loss_limit_pct": 3.0, "weekly_drawdown_limit_pct": 8.0,
                   "consecutive_loss_limit": 3, "consecutive_pause_min": 120,
                   "starting_balance": 10000, "max_position_notional_pct": 20,
                   "max_total_exposure": 5.0, "max_holding_hours": 48,
                   "max_pyramid_adds": 2, "min_sl_atr": 2.0, "max_sl_atr": 5.0,
                   "adx_trend_threshold": 25, "adx_range_threshold": 20,
                   "volatile_atr_mult": 2.5, "reverse_min_profit_pct": 0.2,
                   "sl_atr_buffer": 0.5},
        "timeframes": {"htf": "4h", "mtf": "1h", "entry": "15m"},
        "operation": {"check_interval_sec": 30, "log_level": "INFO"},
        "exchange": {"leverage": 1},
        "engine": {"smc_version": "v2", "smc_v2_symbols": ["ETH/USDT"],
                   "smc_v2_shadow": False, "v2_use_real_atr": True},
        "smc_v2": {"luxalgo": {"enabled": True, **lux_keys}},
    }


def _place(tmp_path, lux, df="flat", direction="LONG", **lux_keys):
    """Kwargs of the order sent at 100 with real ATR = 1 (None = rejected)."""
    if isinstance(df, str):
        idx = pd.date_range("2026-01-01", periods=40, freq="15min")
        df = pd.DataFrame({"open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0,
                           "volume": 1.0}, index=idx)
    client = MagicMock(spec=BinanceClient)
    client.exchange = MagicMock()
    client.get_balance = MagicMock(return_value=10000.0)
    client.get_available_margin = MagicMock(return_value=10000.0)
    om = OrderManager(client, dry_run=True)
    orc = SafeOrchestrator(_cfg(**lux_keys), state_dir=str(tmp_path), persist=False,
                           setup_state_store=SetupStateStore(tmp_path / "s.json"),
                           order_manager=om)
    cand = SetupCandidate(symbol="ETH/USDT", direction=direction, trigger_bar_ts=2_500,
                          trigger_price=100.0, htf_bias="BULL" if direction == "LONG" else "BEAR",
                          target_zone=ZoneSpec(low=99.6, high=100.2, source="OB"),
                          htf_swing_anchor=99.6 if direction == "LONG" else 100.2, bars_waited=2, state="IN_ZONE",
                          confluence_score=75, reasons=[])
    with patch.object(om, "open_position", return_value=MagicMock()) as spy, \
            patch.object(lx, "analyze", return_value=lux):
        orc._place_v2_entry_order(cand, current_price=100.0, entry_price=100.0, df_entry=df)
    return spy.call_args.kwargs if spy.call_count else None


LUX = _lux(lows=(97.0,), highs=(108.0, 108.2))


def test_defaults_keep_the_atr_floor_stop_and_two_targets(tmp_path):
    kw = _place(tmp_path, LUX)
    assert kw["sl"] == pytest.approx(98.0)
    assert (kw["tp1"], kw["tp2"]) == (108.0, 108.2)


def test_liquidity_stop_is_used_for_the_order_and_the_rr_gate(tmp_path):
    kw = _place(tmp_path, LUX, sl_beyond_liquidity=True)
    assert kw["sl"] == pytest.approx(97.0 * 0.998)
    # risk is now 3.194, so a 5-point target fails min_rr 1.8 (it passed at risk 2)
    near = _lux(lows=(97.0,), highs=(105.0,))
    assert _place(tmp_path, near) is not None
    assert _place(tmp_path, near, sl_beyond_liquidity=True) is None


def test_liquidity_stop_past_max_sl_atr_rejects_the_setup(tmp_path):
    lux = _lux(lows=(94.0,), highs=(120.0,))
    assert _place(tmp_path, lux) is not None
    assert _place(tmp_path, lux, sl_beyond_liquidity=True) is None


def test_no_liquidity_level_rejects_the_setup(tmp_path):
    lux = _lux(highs=(108.0,))
    assert _place(tmp_path, lux) is not None
    assert _place(tmp_path, lux, sl_beyond_liquidity=True) is None


def test_liquidity_stop_without_candles_rejects_instead_of_using_the_atr_stop(tmp_path):
    assert _place(tmp_path, LUX, df=None) is not None
    assert _place(tmp_path, LUX, df=None, sl_beyond_liquidity=True) is None


def test_single_tp_sends_only_the_farther_target(tmp_path):
    kw = _place(tmp_path, LUX, single_tp=True)
    assert (kw["tp1"], kw["tp2"]) == (108.2, None)
    assert (kw["tp1_target_type"], kw["tp2_target_type"]) == ("LUX_LIQ_HIGH", "NONE")


def test_single_tp_keeps_tp1_when_there_is_no_second_target(tmp_path):
    kw = _place(tmp_path, _lux(highs=(108.0,)), single_tp=True)
    assert (kw["tp1"], kw["tp2"]) == (108.0, None)


@pytest.mark.parametrize("value", ["false", "off", 1, None])
def test_only_a_real_true_turns_the_keys_on(tmp_path, value):
    kw = _place(tmp_path, LUX, sl_beyond_liquidity=value, single_tp=value)
    assert kw["sl"] == pytest.approx(98.0) and kw["tp2"] == 108.2


@pytest.mark.parametrize("direction, lux, sl, tp", [
    ("LONG", LUX, 97.0 * 0.998, 108.2),
    ("SHORT", _lux(lows=(92.0, 91.8), highs=(103.0,)), 103.0 * 1.002, 91.8),
])
def test_both_keys_together_on_both_sides(tmp_path, direction, lux, sl, tp):
    kw = _place(tmp_path, lux, direction=direction, sl_beyond_liquidity=True, single_tp=True)
    assert kw["sl"] == pytest.approx(sl)
    assert (kw["tp1"], kw["tp2"]) == (tp, None)


def test_keys_do_nothing_when_luxalgo_mode_is_off(tmp_path):
    off = _place(tmp_path, LUX, enabled=False)
    on = _place(tmp_path, LUX, enabled=False, sl_beyond_liquidity=True, single_tp=True)
    assert (on["sl"], on["tp1"], on["tp2"]) == (off["sl"], off["tp1"], off["tp2"])
