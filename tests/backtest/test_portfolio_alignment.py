"""bt-03 (audit 2026-12-05 H2 / LA-1, F6 and L9 / LA-9): portfolio time
alignment and HTF history depth.

H2: in portfolio / grid mode the entry frame of every symbol was sliced by
POSITION on the first symbol's clock (``iloc[:i+1]``) while HTF / MTF / 1d were
sliced by TIMESTAMP. A symbol listed later, or with missing bars, got entry
bars from the future (repro: BBB 25 h ahead) judged against a past HTF context,
and a 0.25 h trade was charged 25.25 h of funding. The fix slices every symbol
by timestamp; a symbol with no bar at the cycle timestamp sits that cycle out.

L9: the CLI loaded ``kline_limit`` bars of history before the period without
checking the cache had them, so a shallow cache silently ran on a weaker HTF
bias than live. It now fails with a clear error.

Engine tests use a stub run_cycle (records what it receives; one scripted
open) - same harness idea as the audit repro
reports/audit-2026-12-05/scratch/lookahead-data/repro2_portfolio_misalign.py.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest
import yaml

import backtest.engine as bt_engine
from backtest.engine import run_backtest
from data.timeframes import resolve_timeframes
from engine import SafeOrchestrator

FULL = 6000       # 15m bars of HTF history per symbol (~62 days)
ENTRY = 400       # 15m bars of the entry frame (the simulated period)
WARM = 50
LATE = 100        # BBB lists LATE bars after the clock starts
GAP = slice(200, 206)  # CCC misses 6 entry bars


def _frame(n: int, phase: float) -> pd.DataFrame:
    idx = pd.date_range("2025-01-01", periods=n, freq="15min")
    rows = []
    for k in range(n):
        p = 100 + 0.05 * math.sin(k / 3.0 + phase)
        rows.append([p, p + 0.03, p - 0.03, p, 1.0])
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx)


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return df.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last",
         "volume": "sum"}).dropna()


def _tfs(full: pd.DataFrame, entry: pd.DataFrame) -> dict:
    return {"15m": entry, "4h": _resample(full, "4h"),
            "12h": _resample(full, "12h"), "1d": _resample(full, "1D")}


@pytest.fixture
def cfg():
    with open("configs/config.phase2_1k.yaml", encoding="utf-8") as f:
        c = yaml.safe_load(f)
    resolve_timeframes(c)
    c["safety"]["max_holding_hours"] = 0
    return c


class _Recorder(SafeOrchestrator):
    """Stub run_cycle: records the frames it is given; opens one scripted trade.

    ``OPEN`` is keyed on (symbol, now); since bt-07 / L5 ``now`` is the decision
    bar's CLOSE = the fill time = the trade's ``sim_opened_at``."""
    REC: list = []
    OPEN: dict = {}

    def run_cycle(self, symbol, df_htf, df_mtf, df_entry, df_daily=None, balance=0.0, now=None):
        now = pd.Timestamp(now)
        type(self).REC.append({"symbol": symbol, "now": now, "e_last": df_entry.index[-1],
                               "h_last": df_htf.index[-1]})
        spec = type(self).OPEN.get((symbol, now))
        if spec:
            self.lifecycle.open_position(symbol, "LONG", float(df_entry["close"].iloc[-1]),
                                         1.0, spec["sl"], spec["tp1"], None)


def _run(monkeypatch, cfg, data, open_spec=None):
    monkeypatch.setattr(_Recorder, "REC", [])
    monkeypatch.setattr(_Recorder, "OPEN", open_spec or {})
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _Recorder)
    res = run_backtest(symbols=list(data), data=data, config=cfg, initial_balance=1000.0,
                       warmup_bars=WARM, smc_window_bars=300, smc_version="v1",
                       commission_pct=0.0, funding_pct_per_8h=0.01)
    return res, pd.DataFrame(_Recorder.REC)


def _misaligned():
    """AAA complete; BBB lists LATE bars later; CCC misses 6 bars mid-period."""
    a, b, c = _frame(FULL, 0.0), _frame(FULL, 1.0), _frame(FULL, 2.0)
    c_entry = c.iloc[-ENTRY:]
    c_entry = c_entry.drop(c_entry.index[GAP])
    data = {"AAA/USDT": _tfs(a, a.iloc[-ENTRY:]),
            "BBB/USDT": _tfs(b, b.iloc[-(ENTRY - LATE):]),
            "CCC/USDT": _tfs(c, c_entry)}
    return data, a.index[-ENTRY:]


def test_every_symbol_sees_the_entry_bar_of_the_cycle_timestamp(monkeypatch, cfg):
    """H2 repro: every symbol's last entry bar is the cycle's decision bar.

    bt-07 / L5: ``now`` is that bar's CLOSE (live calls run_cycle just after the
    candle closes), so now == e_last + one entry bar on every cycle."""
    data, clock = _misaligned()
    _, rec = _run(monkeypatch, cfg, data)
    bar = pd.Timedelta(minutes=15)
    aligned = rec["now"] == rec["e_last"] + bar
    assert aligned.all(), rec[~aligned].groupby("symbol").size().to_dict()
    counts = rec.groupby("symbol").size().to_dict()
    # a symbol with no bar at the cycle timestamp sits that cycle out
    assert counts == {"AAA/USDT": ENTRY - WARM,
                      "BBB/USDT": ENTRY - LATE,
                      "CCC/USDT": ENTRY - WARM - (GAP.stop - GAP.start)}
    assert rec[rec.symbol == "BBB/USDT"]["e_last"].min() == clock[LATE]


def test_late_listed_trade_holding_time_is_its_own_bars(monkeypatch, cfg):
    """H2 repro: a BBB trade held one bar is 0.25 h long (was 25.25 h of funding)."""
    data, clock = _misaligned()
    t_open = clock[200]  # fill time: decision bar clock[199] closes here (bt-07 / L5)
    bbb = data["BBB/USDT"]["15m"].copy()
    bbb.loc[t_open + pd.Timedelta(minutes=15), ["open", "high", "low", "close"]] = \
        [100.0, 101.5, 99.9, 100.2]  # only clock[201] crosses TP1 = 101 (stamped at bar open)
    data["BBB/USDT"]["15m"] = bbb
    res, _ = _run(monkeypatch, cfg, data,
                  {("BBB/USDT", t_open): {"sl": 95.0, "tp1": 101.0}})
    assert len(res["trades"]) == 1
    t = res["trades"][0]
    assert t["exit_reason"] == "TP1"
    assert t["sim_opened_at"] == str(t_open)
    assert t["sim_closed_at"] == str(t_open + pd.Timedelta(minutes=15))
    assert res["total_funding"] == 0.0  # 0.25 h < one 8 h funding period


def test_clock_does_not_depend_on_the_first_symbol(monkeypatch, cfg):
    """Gaps in the alphabetically-first symbol must not cost the others cycles."""
    a, b = _frame(FULL, 0.0), _frame(FULL, 1.0)
    a_entry = a.iloc[-ENTRY:]
    a_entry = a_entry.drop(a_entry.index[GAP])
    data = {"AAA/USDT": _tfs(a, a_entry), "BBB/USDT": _tfs(b, b.iloc[-ENTRY:])}
    _, rec = _run(monkeypatch, cfg, data)
    counts = rec.groupby("symbol").size().to_dict()
    assert counts == {"AAA/USDT": ENTRY - WARM - (GAP.stop - GAP.start),
                      "BBB/USDT": ENTRY - WARM}


# ------------------------------------------------------------- L9: CLI depth

def _cache_with(tmp_path, frames):
    from data.cache import OHLCVCache
    cache = OHLCVCache(tmp_path)
    for (sym, tf), df in frames.items():
        cache.put(sym, tf, df)
    return tmp_path


def _bars(tf_minutes, n):
    end = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("h")  # cache index is tz-naive UTC
    idx = pd.date_range(end=end, periods=n, freq=f"{tf_minutes}min")
    return pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=idx)


def test_shallow_htf_cache_fails_with_a_clear_error(tmp_path):
    """L9: 12h cache holds 100 bars but the period needs 500 before it -> error."""
    from backtest.cli import _load_data_for_period
    d = _cache_with(tmp_path, {("X/USDT", "12h"): _bars(720, 100)})
    with pytest.raises(ValueError, match=r"X/USDT 12h.*history"):
        _load_data_for_period(["X/USDT"], ["12h"], period_days=10, cache_dir=d,
                              verify_sha=False, history_bars=500)


def test_deep_enough_cache_passes_the_depth_check(tmp_path):
    from backtest.cli import _load_data_for_period
    d = _cache_with(tmp_path, {("X/USDT", "12h"): _bars(720, 521)})  # 20 period + 500 history (+1 slack)
    data = _load_data_for_period(["X/USDT"], ["12h"], period_days=10, cache_dir=d,
                                 verify_sha=False, history_bars=500)
    assert len(data["X/USDT"]["12h"]) >= 500


def test_daily_depth_is_the_live_daily_window(tmp_path):
    """Live fetches 100 daily bars (backend/bot_runner.py); the engine caps 1d at
    that, so 1d needs 100 bars of history, not kline_limit."""
    from backtest.cli import _load_data_for_period
    d = _cache_with(tmp_path, {("X/USDT", "1d"): _bars(1440, 115)})  # 10 period + 105 history
    _load_data_for_period(["X/USDT"], ["1d"], period_days=10, cache_dir=d,
                          verify_sha=False, history_bars=500)
    shallow = _cache_with(tmp_path / "s", {("X/USDT", "1d"): _bars(1440, 60)})
    with pytest.raises(ValueError, match=r"X/USDT 1d"):
        _load_data_for_period(["X/USDT"], ["1d"], period_days=10, cache_dir=shallow,
                              verify_sha=False, history_bars=500)
