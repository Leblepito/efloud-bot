"""bt-09 (audit 2026-12-05 M6 / C12): one canonical cost model.

The forward shadow resolver (``scripts/routines/resolve_signals.py``) netted
its R with ``engine/edge_costs.net_r``: 2 x 0.04 % taker on the entry, a flat
0.05 R slippage and a signed real-funding sum. The backtest charges the config
``backtest:`` block: per-leg bp slippage on every fill, ``commission_pct`` on
entry + exit notional and a symmetric funding drag per 00/08/16 UTC stamp.
The forward leg of the ADR-0011 gate therefore read ~0.15-0.2 R/trade better
than the offline leg on the same trades.

Pinned here: the SAME trade gives the SAME NET R through ``run_backtest`` +
``backtest.metrics.net_r`` and through the shadow resolver.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest
import yaml

import backtest.engine as bt_engine
from backtest.costs import CostModel, cost_model_from_config, trade_net_r
from backtest.engine import run_backtest
from backtest.metrics import net_r
from backtest.slippage import SlippageConfig
from data.timeframes import resolve_timeframes
from engine import SafeOrchestrator
from engine.signal_ledger import SignalLedger
from scripts.routines.resolve_signals import resolve_open_signals

SYM = "BTC/USDT"
N, WARM, I0 = 2600, 2500, 2510  # 15m bars; entry decision at bar I0 (2026-01-27 03:30)
CFG_PATH = "configs/config.phase2_1k.yaml"


def _cfg() -> dict:
    with open(CFG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    resolve_timeframes(cfg)
    return cfg


def _frame(overrides: dict) -> pd.DataFrame:
    idx = pd.date_range("2026-01-01", periods=N, freq="15min")
    rows = []
    for k in range(N):
        p = 100 + 0.05 * math.sin(k / 3.0)
        rows.append([p, p + 0.03, p - 0.03, p, 1.0])
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx)
    for k, ohlc in overrides.items():
        df.iloc[k, :4] = list(ohlc)
    return df


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return df.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last",
         "volume": "sum"}).dropna()


def _flat(k0: int, k1: int, p: float) -> dict:
    return {k: (p, p + 0.01, p - 0.01, p) for k in range(k0, k1)}


class _ScriptOrch(SafeOrchestrator):
    """Real run_cycle; only organic v2 setups are replaced by one scripted open."""
    SCRIPT: dict = {}

    def _emit_setup_candidates(self, *a, **k):
        return None

    def _advance_setup_state_tick(self, symbol, current_price, current_bar_ts,
                                  pullback_timeout_bars=8, df_15m=None,
                                  entry_block_reasons=()):
        ts = pd.Timestamp(current_bar_ts, unit="ms")
        spec = type(self).SCRIPT.get(ts)
        flag = "_opened_" + str(ts.value)
        if spec and not getattr(self, flag, False):
            setattr(self, flag, True)
            self.lifecycle.open_position(symbol, spec["direction"], spec["entry"],
                                         spec["size"], spec["sl"], spec["tp1"],
                                         spec["tp2"])


def _backtest_trade(monkeypatch, spec: dict, frame: pd.DataFrame) -> dict:
    cfg = _cfg()
    cfg["engine"]["smc_version"] = "v2"
    cfg["engine"]["smc_v2_symbols"] = [SYM]
    cfg["safety"]["max_holding_hours"] = 0
    data = {SYM: {"15m": frame, "4h": _resample(frame, "4h"),
                  "12h": _resample(frame, "12h"), "1d": _resample(frame, "1D")}}
    monkeypatch.setattr(_ScriptOrch, "SCRIPT", {frame.index[I0]: spec})
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _ScriptOrch)
    r = run_backtest(symbols=[SYM], data=data, config=cfg, initial_balance=2000.0,
                     warmup_bars=WARM, smc_window_bars=500)  # costs from the config block
    assert len(r["trades"]) == 1
    return r["trades"][0]


class _Fetcher:
    def __init__(self, frame: pd.DataFrame):
        self.bars = [{"ts": int(ts.value // 1_000_000), "open": float(o), "high": float(h),
                      "low": float(lo), "close": float(c)}
                     for ts, o, h, lo, c in zip(frame.index, frame["open"], frame["high"],
                                                frame["low"], frame["close"])]

    def fetch_bars(self, symbol, tf, since_ms, until_ms):
        return [b for b in self.bars if since_ms <= b["ts"] <= until_ms]

    def funding_sum(self, symbol, since_ms, until_ms):
        return 0.0003  # real funding sum: must NOT leak into the canonical NET


def _shadow_net_r(tmp_path, spec: dict, frame: pd.DataFrame) -> float:
    """The same trade as a v1 shadow signal emitted on bar I0: it fills at the
    next bar's open == the decision-bar close the backtest fills at."""
    led = SignalLedger(tmp_path / "sig.jsonl")
    ts0 = int(frame.index[I0].value // 1_000_000)
    sid = led.record_signal(
        symbol=SYM, direction=spec["direction"], brk_ts=ts0, emitted_entry=spec["entry"],
        sl=spec["sl"], tp1=spec["tp1"], tp2=spec["tp2"], confluence=70, rr1=2.0, rr2=3.0,
        timeframe="15m", htf_bias=spec["direction"], regime="trend", reasons=[],
        was_tradeable=True, entry_is_retrace=False, exit_model="partial_tp1_runner",
        ts_emitted=ts0)
    cfg = {"resolution_tf": "15m", "max_horizon_hours": 48, "max_symbols": 25,
           "fetch_fail_alert_pct": 20, "smc_version": "v1", "fill_window_bars": 8,
           "state_dir": str(tmp_path), "costs": cost_model_from_config(_cfg())}
    resolve_open_signals(led, _Fetcher(frame), cfg)
    rec = [r for r in led.all_signals() if r.signal_id == sid][0]
    assert rec.status == "resolved", rec.status
    return rec.outcome, rec.hypo_r_net


LONG = dict(direction="LONG", size=5.0, sl=98.0, tp1=102.0, tp2=103.0, entry=100.0)
SHORT = dict(direction="SHORT", size=5.0, sl=102.0, tp1=98.0, tp2=97.0, entry=100.0)


def _tp1_then_tp2() -> pd.DataFrame:
    """LONG: TP1 at 09:45 (after the 08:00 stamp), TP2 at 18:30 (after 16:00),
    so funding is charged on the full and then on the half notional."""
    ov = {I0: (100, 100.01, 99.99, 100.0)}
    ov.update(_flat(I0 + 1, I0 + 25, 100.0))
    ov[I0 + 25] = (100.0, 102.2, 100.0, 101.5)
    ov.update(_flat(I0 + 26, I0 + 60, 101.5))
    ov[I0 + 60] = (101.5, 103.5, 101.4, 103.0)
    ov.update(_flat(I0 + 61, N, 103.0))
    return _frame(ov)


def _short_stop() -> pd.DataFrame:
    ov = {I0: (100, 100.01, 99.99, 100.0)}
    ov.update(_flat(I0 + 1, I0 + 30, 100.0))
    ov[I0 + 30] = (100.0, 102.5, 99.9, 102.2)
    ov.update(_flat(I0 + 31, N, 102.2))
    return _frame(ov)


def _tp1_then_break_even() -> pd.DataFrame:
    ov = {I0: (100, 100.01, 99.99, 100.0)}
    ov.update(_flat(I0 + 1, I0 + 25, 100.0))
    ov[I0 + 25] = (100.0, 102.2, 100.1, 101.5)
    ov.update(_flat(I0 + 26, I0 + 60, 101.5))
    ov[I0 + 60] = (101.5, 101.6, 99.5, 99.8)   # back through break-even
    ov.update(_flat(I0 + 61, N, 99.8))
    return _frame(ov)


@pytest.mark.parametrize("spec,frame_fn,outcome,bt_reason", [
    (LONG, _tp1_then_tp2, "tp2", "TP2"),
    (SHORT, _short_stop, "sl", "SL"),
    (LONG, _tp1_then_break_even, "tp1", "SL"),
])
def test_same_trade_same_net_r_backtest_and_shadow(monkeypatch, tmp_path, spec, frame_fn,
                                                   outcome, bt_reason):
    frame = frame_fn()
    bt = _backtest_trade(monkeypatch, spec, frame)
    assert bt["exit_reason"] == bt_reason
    shadow_outcome, shadow_net = _shadow_net_r(tmp_path, spec, frame)
    assert shadow_outcome == outcome
    assert shadow_net == pytest.approx(net_r(bt), abs=1e-9)


# ---- the canonical function itself -----------------------------------------

ZERO = CostModel(commission_pct=0.0, funding_pct_per_8h=0.0,
                 slippage=SlippageConfig(0.0, 0.0, 0.0))
T0 = pd.Timestamp("2026-01-01 01:00")


def test_zero_costs_give_gross_r():
    legs = [(102.0, 0.5, "TP", T0), (103.0, 0.5, "TP", T0)]
    assert trade_net_r("LONG", 100.0, 98.0, legs, T0, ZERO) == pytest.approx(1.25)
    assert trade_net_r("SHORT", 100.0, 102.0, [(102.0, 1.0, "SL", T0)], T0, ZERO) \
        == pytest.approx(-1.0)


def test_break_even_leg_exits_at_the_filled_entry():
    """Live moves the stop to the FILLED average entry (lifecycle.partial_close)."""
    cost = CostModel(0.0, 0.0, SlippageConfig(entry_slip_pct=0.1, sl_slip_pct=0.0,
                                              exit_slip_pct=0.0))
    legs = [(102.0, 0.5, "TP", T0), (None, 0.5, "BE", T0)]
    fill = 100.0 * 1.001
    want = 0.5 * (102.0 - fill) / (fill - 98.0)
    assert trade_net_r("LONG", 100.0, 98.0, legs, T0, cost) == pytest.approx(want)


def test_exit_fractions_must_sum_to_one():
    with pytest.raises(ValueError):
        trade_net_r("LONG", 100.0, 98.0, [(102.0, 0.5, "TP", T0)], T0, ZERO)


def test_cost_model_is_fail_closed_without_backtest_block():
    with pytest.raises(ValueError):
        cost_model_from_config({})


def test_cost_model_reads_the_config_block():
    cm = cost_model_from_config(_cfg())
    bt = _cfg()["backtest"]
    assert cm.commission_pct == bt["commission_pct"]
    assert cm.funding_pct_per_8h == bt["funding_pct_per_8h"]
    assert cm.slippage == SlippageConfig(bt["entry_slip_pct"], bt["sl_slip_pct"],
                                         bt["exit_slip_pct"])


def test_engine_edge_costs_is_the_canonical_function():
    """No second (non-equivalent) cost model left behind in engine/edge_costs."""
    import engine.edge_costs as ec
    assert ec.trade_net_r is trade_net_r
    assert not hasattr(ec, "net_r")

