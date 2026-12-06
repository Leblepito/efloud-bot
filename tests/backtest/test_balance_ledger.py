"""bt-01 (audit 2026-12-05 H1 / L2): backtest balance == trade ledger.

H1 (FE-1 / MS-01 / F4): `run_backtest` only booked PnL from its own intrabar
fills (TP1 / SL / TP2 / max-hold). Exits made INSIDE `SafeOrchestrator.run_cycle`
(STEP 5 `lifecycle.on_tick`: TP2/SL at bar close, WEAKNESS partials, reverse,
force-close) landed in the trade list but never in `final_balance`, so
`total_return_pct` disagreed with PF / win-rate (parity-41d: -$181.9 balance
delta vs -$134.4 trade sum).

L2 (FE-7 / C10): positions still open at end of data were dropped from the
trade list while their TP1 partial stayed in the balance (and paid no fee).

Invariant pinned here, with the REAL run_cycle (only the v2 setup machine is
scripted to open one known position):

    final_balance == initial_balance + sum(trade pnl)

Open positions at end of data are closed as END_OF_DATA at the last observed
close with SL-leg (market) slippage, so the invariant holds with no separate
"open partials" term and costs apply to them like any other trade.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest
import yaml

import backtest.engine as bt_engine
from backtest.engine import run_backtest
from backtest.slippage import SlippageConfig, adverse_fill
from data.timeframes import resolve_timeframes
from engine import SafeOrchestrator

SYM = "BTC/USDT"
N, WARM, I0 = 2600, 2500, 2510  # 15m bars; first cycle at WARM; entry cycle at I0
LONG = dict(direction="LONG", size=5.0, sl=98.0, tp1=102.0, tp2=103.0, entry=100.0)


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


def _flat_after(k0: int, p: float, n: int) -> dict:
    return {k: (p, p + 0.01, p - 0.01, p) for k in range(k0, k0 + n)}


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


@pytest.fixture
def run(monkeypatch):
    def _run(overrides: dict, commission_pct=0.0, funding_pct_per_8h=0.0):
        with open("configs/config.phase2_1k.yaml", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        resolve_timeframes(cfg)
        cfg["engine"]["smc_version"] = "v2"
        cfg["engine"]["smc_v2_symbols"] = [SYM]
        cfg["safety"]["max_holding_hours"] = 0
        e = _frame(overrides)
        data = {SYM: {"15m": e, "4h": _resample(e, "4h"),
                      "12h": _resample(e, "12h"), "1d": _resample(e, "1D")}}
        monkeypatch.setattr(_ScriptOrch, "SCRIPT", {e.index[I0]: LONG})
        monkeypatch.setattr(bt_engine, "SafeOrchestrator", _ScriptOrch)
        return run_backtest(symbols=[SYM], data=data, config=cfg,
                            initial_balance=2000.0, warmup_bars=WARM,
                            smc_window_bars=500,
                            commission_pct=commission_pct,
                            funding_pct_per_8h=funding_pct_per_8h)
    return _run


def _gap(r: dict) -> float:
    return (r["final_balance"] - r["initial_balance"]) - sum(t["pnl"] for t in r["trades"])


def test_run_cycle_exit_is_booked_into_balance(run):
    """S1: TP1 + TP2 in one bar (by the intrabar scan since bt-02; before, the
    TP2 remainder was closed inside run_cycle by on_tick)."""
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 104.0, 99.9, 103.5)}
    ov.update(_flat_after(I0 + 2, 102.5, 60))
    r = run(ov)
    assert len(r["trades"]) == 1
    assert abs(_gap(r)) < 1e-6, _gap(r)


def test_open_position_at_end_of_data_closes_as_end_of_data(run):
    """S5: TP1 hit, remainder never closed -> END_OF_DATA at last close, slipped."""
    last = 101.0
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 102.2, 100.0, last)}
    ov.update(_flat_after(I0 + 2, last, N - I0 - 2))
    r = run(ov)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["exit_reason"] == "END_OF_DATA"
    assert t["exit"] == pytest.approx(adverse_fill(last, "LONG", "SL", SlippageConfig()))
    # bt-07 / C13: stamped at the last bar's CLOSE (was its open)
    assert t["sim_closed_at"] == str(_frame({}).index[-1] + pd.Timedelta(minutes=15))
    assert r["end_of_data_exits"] == 1
    assert abs(_gap(r)) < 1e-6, _gap(r)


def test_ledger_invariant_holds_with_costs(run):
    """Commission + funding are netted from trades AND balance identically."""
    last = 101.0
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 102.2, 100.0, last)}
    ov.update(_flat_after(I0 + 2, last, N - I0 - 2))
    r = run(ov, commission_pct=0.07, funding_pct_per_8h=0.01)
    assert r["total_commission"] > 0
    assert abs(_gap(r)) < 1e-6, _gap(r)


def test_result_reports_mean_net_r(run):
    """bt-08 / M12 (audit MS-11): result.json carries the NET R per trade mean,
    R = net pnl / (|entry - initial sl| * size)."""
    last = 101.0
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 102.2, 100.0, last)}
    ov.update(_flat_after(I0 + 2, last, N - I0 - 2))
    r = run(ov, commission_pct=0.07, funding_pct_per_8h=0.01)
    t = r["trades"][0]
    assert r["mean_net_R"] == pytest.approx(
        t["pnl"] / (abs(t["entry"] - t["sl"]) * t["size"]), abs=1e-4)


# ---------------------------------------------------------------- raise path

def _flat_df(n=400, price=100.0):
    idx = pd.date_range("2026-01-01", periods=n, freq="15min")
    return pd.DataFrame({"open": price, "high": price, "low": price,
                         "close": price, "volume": 1.0}, index=idx)


class _CloseThenRaise(SafeOrchestrator):
    """A run_cycle that closes a position and then raises (skipped cycle)."""
    step = 0

    def run_cycle(self, symbol, df_htf, df_mtf, df_entry, df_daily=None,
                  balance=0.0, now=None):
        t = pd.Timestamp(now)
        idx = df_entry.index
        if self.step == 0 and t >= idx[0] + pd.Timedelta(minutes=15 * 300):
            self.lifecycle.open_position(symbol, "LONG", 100.0, 1.0, 90.0, 200.0, None)
            self.step = 1
        elif self.step == 1:
            self.lifecycle.close_position(self.lifecycle.positions[0], 105.0, "TP2")
            self.step = 2
            raise RuntimeError("late failure after an in-cycle close")


def test_exit_inside_a_raising_run_cycle_is_still_booked(monkeypatch):
    with open("configs/config.phase2_1k.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["safety"]["max_holding_hours"] = 0
    df = _flat_df()
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _CloseThenRaise)
    r = run_backtest(symbols=[SYM], data={SYM: {"4h": df, "12h": df, "15m": df, "1d": df}},
                     config=cfg, initial_balance=2000.0,
                     commission_pct=0.0, funding_pct_per_8h=0.0)
    assert r["skipped_cycles"] >= 1
    assert len(r["trades"]) == 1
    assert abs(_gap(r)) < 1e-6, _gap(r)
