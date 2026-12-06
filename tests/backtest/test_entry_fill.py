"""bt-05 / M2 (audit 2026-12-05 LA-2, FE-4, F3): v2 entry fill + live entry rejects.

Live opens a v2 entry with a MARKET order right after the decision bar closes
(OrderManager.open_position) and rejects it when the live price drifted past
safety.max_entry_drift_pct from the signal entry or is already past TP1. The
backtest (order_manager None) opened the paper position at the signal entry,
which can be the close of an engulfing bar many bars old. The backtest now
fills at the decision-bar close and applies the same rejects; SL/TP/size stay
computed from the signal entry, as in live.
"""
from __future__ import annotations

import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

import backtest.engine as bt_engine
from data.timeframes import resolve_timeframes
from engine import SafeOrchestrator
from engine.notifications import NullNotificationManager
from engine.smc_v2.setup_state import SetupCandidate, SetupStateStore
from engine.smc_v2.zones import ZoneSpec

SYMBOL = "XRP/USDT"  # in the live config's smc_v2_symbols whitelist


@pytest.fixture
def live_cfg():
    with open("configs/config.phase2_1k.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    resolve_timeframes(cfg)
    return cfg


def _build_orch(cfg: dict) -> SafeOrchestrator:
    """The orchestrator exactly as run_backtest builds it (order_manager None)."""
    cfg = copy.deepcopy(cfg)
    # Synthetic frame: TP from calc_tp_targets, no Po3 block (both unrelated to the fill).
    cfg["smc_v2"]["luxalgo"]["tp_mode"] = "rr"
    cfg["smc_v2"]["po3_gate"] = False
    cfg = bt_engine._offline_run_config(cfg)
    sd = tempfile.mkdtemp(prefix="bt_fill_")
    store = SetupStateStore(path=Path(sd) / "setup_candidates.json",
                            max_pending_per_symbol=int(cfg["smc_v2"]["max_pending_per_symbol"]))
    orch = SafeOrchestrator(cfg, state_dir=sd, notification_mgr=NullNotificationManager(),
                            freshness_check=False, persist=False, setup_state_store=store)
    orch.breaker.current_balance = 2000.0
    return orch


def _stale_engulfing_frame(closes_after: list[float]) -> pd.DataFrame:
    """Bullish engulfing (close 99.5, in zone) followed by len(closes_after) bars."""
    m = 60
    k = m - 1 - len(closes_after)  # engulfing bar index
    ix = pd.date_range("2026-10-05", periods=m, freq="15min")
    o, h, lo, c = [], [], [], []
    for _ in range(m):
        o.append(101.0); c.append(101.01); h.append(101.5); lo.append(100.5)
    o[k - 1], c[k - 1] = 99.4, 99.1   # bearish
    o[k], c[k] = 99.0, 99.5           # bullish engulfing, close 99.5
    h[k - 1], lo[k - 1], h[k], lo[k] = 99.6, 98.9, 99.7, 98.9
    prev = c[k]
    for j, close in zip(range(k + 1, m), closes_after):
        # small bull bars, never an engulfing of a bearish bar
        o[j], c[j] = prev + 0.05, close
        h[j], lo[j] = close + 0.1, prev
        prev = close
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": 1.0}, index=ix)


def _advance(orch: SafeOrchestrator, df: pd.DataFrame) -> SetupCandidate:
    cand = SetupCandidate(
        symbol=SYMBOL, direction="LONG", trigger_bar_ts=int(df.index[30].timestamp() * 1000),
        trigger_price=101.0, htf_bias="BULL", target_zone=ZoneSpec(98.8, 101.0, "OB"),
        htf_swing_anchor=98.0, bars_waited=2, state="IN_ZONE", confluence_score=2,
        has_left_zone=True)
    orch.setup_state_store.candidates.append(cand)
    orch._advance_setup_state_tick(
        symbol=SYMBOL, current_price=float(df["close"].iloc[-1]),
        current_bar_ts=int(df.index[-1].timestamp() * 1000), df_15m=df,
        entry_block_reasons=())
    return cand


class TestDecisionCloseFill:
    def test_engulfing_three_bars_old_fills_at_decision_close(self, live_cfg):
        df = _stale_engulfing_frame([99.7, 99.85, 100.0])  # drift 0.50 % < 1 %
        orch = _build_orch(live_cfg)
        rejects = bt_engine._fill_v2_entries_at_decision_close(orch, 1.0)

        cand = _advance(orch, df)

        assert cand.state == "CONFIRMED"
        [pos] = orch.lifecycle.open_positions(SYMBOL)
        assert pos.avg_entry_price == pytest.approx(100.0)  # close[i], not the engulfing 99.5
        assert rejects == []

    def test_sl_and_tp_stay_anchored_to_the_signal_entry(self, live_cfg):
        df = _stale_engulfing_frame([99.7, 99.85, 100.0])
        plain = _build_orch(live_cfg)
        _advance(plain, df)
        filled = _build_orch(live_cfg)
        bt_engine._fill_v2_entries_at_decision_close(filled, 1.0)
        _advance(filled, df)

        [p0] = plain.lifecycle.open_positions(SYMBOL)
        [p1] = filled.lifecycle.open_positions(SYMBOL)
        assert p0.avg_entry_price == pytest.approx(99.5)  # signal entry (stale engulfing close)
        assert (p1.sl, p1.tp1, p1.tp2, p1.total_size_entered) == (
            p0.sl, p0.tp1, p0.tp2, p0.total_size_entered)

    def test_drift_beyond_limit_is_rejected(self, live_cfg):
        df = _stale_engulfing_frame([99.9, 100.3, 100.7])  # drift 1.21 % > 1 %
        orch = _build_orch(live_cfg)
        rejects = bt_engine._fill_v2_entries_at_decision_close(orch, 1.0)

        _advance(orch, df)

        assert orch.lifecycle.open_positions(SYMBOL) == []
        assert len(rejects) == 1 and "entry drift" in rejects[0]


class _FakeLifecycle:
    def __init__(self):
        self.opened = []

    def open_position(self, symbol, direction, entry_price, size, sl, tp1, tp2,
                      scenario_id=None, **kwargs):
        self.opened.append(entry_price)
        return SimpleNamespace(entry=entry_price)


class _FakeOrch:
    """Calls lifecycle.open_position like the paper branch of _place_v2_entry_order."""

    def __init__(self, sl, tp1):
        self.lifecycle = _FakeLifecycle()
        self.sl, self.tp1 = sl, tp1

    def _place_v2_entry_order(self, cand, current_price, entry_price, df_entry=None):
        return self.lifecycle.open_position(
            symbol=cand.symbol, direction=cand.direction, entry_price=entry_price,
            size=1.0, sl=self.sl, tp1=self.tp1, tp2=None)


class TestLiveRejectRules:
    @pytest.mark.parametrize("direction,sl,tp1,current", [
        ("LONG", 95.0, 100.4, 100.5),   # LONG: live >= TP1
        ("SHORT", 105.0, 99.6, 99.5),   # SHORT: live <= TP1
    ])
    def test_price_past_tp1_is_rejected(self, direction, sl, tp1, current):
        orch = _FakeOrch(sl=sl, tp1=tp1)
        rejects = bt_engine._fill_v2_entries_at_decision_close(orch, 1.0)

        pos = orch._place_v2_entry_order(
            SimpleNamespace(symbol=SYMBOL, direction=direction),
            current_price=current, entry_price=100.0)

        assert pos is None and orch.lifecycle.opened == []
        assert len(rejects) == 1 and "past TP1" in rejects[0]

    def test_guard_off_still_fills_at_decision_close(self):
        # safety.max_entry_drift_pct 0 disables the live guard; the market fill stays.
        orch = _FakeOrch(sl=95.0, tp1=101.0)
        rejects = bt_engine._fill_v2_entries_at_decision_close(orch, 0.0)

        orch._place_v2_entry_order(SimpleNamespace(symbol=SYMBOL, direction="LONG"),
                                   current_price=103.0, entry_price=100.0)

        assert orch.lifecycle.opened == [103.0] and rejects == []

    def test_lifecycle_open_position_is_restored_after_the_call(self):
        orch = _FakeOrch(sl=95.0, tp1=110.0)
        bt_engine._fill_v2_entries_at_decision_close(orch, 1.0)
        orch._place_v2_entry_order(SimpleNamespace(symbol=SYMBOL, direction="LONG"),
                                   current_price=100.5, entry_price=100.0)

        # Any other caller (v1 path, tests) sees the unwrapped lifecycle method.
        orch.lifecycle.open_position(SYMBOL, "LONG", 42.0, 1.0, 40.0, 44.0, None)
        assert orch.lifecycle.opened == [100.5, 42.0]


def _tiny_data():
    import numpy as np
    rng = np.random.default_rng(42)
    n = 400
    idx = {
        "15m": pd.date_range("2025-01-01", periods=n, freq="15min", tz="UTC"),
        "4h": pd.date_range("2025-01-01", periods=n // 16 + 1, freq="4h", tz="UTC"),
        "12h": pd.date_range("2025-01-01", periods=n // 48 + 2, freq="12h", tz="UTC"),
        "1d": pd.date_range("2025-01-01", periods=max(n // 96 + 2, 5), freq="1D", tz="UTC"),
    }
    out = {}
    for tf, ix in idx.items():
        closes = 100 + np.cumsum(rng.normal(0, 0.5, len(ix)))
        out[tf] = pd.DataFrame({"open": closes, "high": closes + 0.3, "low": closes - 0.3,
                                "close": closes, "volume": 1000.0}, index=ix)
    return {"ETH/USDT": out}


@pytest.mark.parametrize("version,installed", [("v2", True), ("v1", False)])
def test_run_backtest_wires_the_fill_from_live_safety_config(live_cfg, monkeypatch,
                                                             version, installed):
    seen = []
    real = bt_engine._fill_v2_entries_at_decision_close
    monkeypatch.setattr(bt_engine, "_fill_v2_entries_at_decision_close",
                        lambda orch, pct: seen.append(pct) or real(orch, pct))

    r = bt_engine.run_backtest(symbols=["ETH/USDT"], data=_tiny_data(), config=live_cfg,
                               smc_version=version)

    assert seen == ([live_cfg["safety"]["max_entry_drift_pct"]] if installed else [])
    assert r["entry_drift_rejects"] == 0
