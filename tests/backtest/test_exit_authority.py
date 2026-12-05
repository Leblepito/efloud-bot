"""bt-02 (audit 2026-12-05 M1 / M3 / L1): the intrabar resolver is the only
price-exit authority in the backtest.

Live, price exits are exchange orders: SL, TP1 and TP2 rest on Binance as
STOP_MARKET / TAKE_PROFIT_MARKET (exchange/__init__.py) and the stop moves to
break-even when the bot's reconcile sees the TP1 fill. Reconcile runs every
operation.check_interval_sec = 30 s (configs/config.phase2_1k.yaml:314;
backend/bot_runner.py _run_loop -> OrderManager.reconcile ->
_move_sl_to_breakeven, exchange/__init__.py:1512), so the break-even stop can
already rest inside the TP1 bar. The backtest simulates those orders with
`backtest.intrabar`. Before this PR two other exit paths also fired:

* M1 (FE-3): a bar that crossed TP1 *and* TP2 filled only TP1; TP2 waited for
  a later bar (sometimes lost to the break-even stop) although live has the
  TP2 order resting in that bar. Fix: both fill on that bar, under an explicit
  MODELLING ASSUMPTION - TP2 fills before any retrace to break-even (OHLC
  cannot order them; small optimistic bias when the bar's low/high is at or
  beyond entry). Pinned by TestResolveExits::
  test_tp1_and_tp2_bar_dipping_to_entry_assumes_tp2_before_break_even.
* L1 (FE-2): `lifecycle.on_tick` (run_cycle STEP 5) closed the remainder at
  the unslipped bar CLOSE when the close was beyond TP2 / the stop.
* M3 (LA-3, FE-6): `on_tick` WEAKNESS 25 % partials, which live never sends to
  the exchange, with a wall-clock cooldown, so the result depended on how fast
  the machine ran the backtest.

Engine tests run the REAL run_cycle; only the v2 setup machine is scripted to
open one known position (same harness as test_balance_ledger.py).
"""
from __future__ import annotations

import datetime as _dt
import math
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

import backtest.engine as bt_engine
import engine.lifecycle as lifecycle_mod
from backtest.engine import run_backtest
import backtest.intrabar as intrabar
from backtest.intrabar import Bar
from backtest.slippage import SlippageConfig, adverse_fill
from data.timeframes import resolve_timeframes
from engine import SafeOrchestrator

SYM = "BTC/USDT"
N, WARM, I0 = 2600, 2500, 2510  # 15m bars; first cycle at WARM; entry cycle at I0
LONG = dict(direction="LONG", size=5.0, sl=98.0, tp1=102.0, tp2=103.0, entry=100.0)
CFG = SlippageConfig()


# ------------------------------------------------------------ unit: resolver

def _pos(direction="LONG", sl=90.0, tp1=110.0, tp2=120.0, tp1_hit=False):
    return SimpleNamespace(direction=direction, sl=sl, tp1=tp1, tp2=tp2, tp1_hit=tp1_hit)


class TestResolveExits:
    def test_tp1_and_tp2_in_one_bar_closing_above_tp2(self):
        assert intrabar.resolve_exits(_pos(), Bar(100, 125, 95, 121)) == [("TP1", 110.0), ("TP2", 120.0)]

    def test_tp1_and_tp2_in_one_bar_closing_below_tp2(self):
        assert intrabar.resolve_exits(_pos(), Bar(100, 125, 95, 115)) == [("TP1", 110.0), ("TP2", 120.0)]

    def test_short_tp1_and_tp2_in_one_bar(self):
        pos = _pos(direction="SHORT", sl=110.0, tp1=90.0, tp2=80.0)
        assert intrabar.resolve_exits(pos, Bar(100, 105, 75, 85)) == [("TP1", 90.0), ("TP2", 80.0)]

    def test_gap_beyond_tp2_fills_both_at_the_open(self):
        assert intrabar.resolve_exits(_pos(), Bar(130, 131, 129, 130)) == [("TP1", 130.0), ("TP2", 130.0)]

    def test_sl_first_when_the_stop_is_also_touched(self):
        # ambiguous bar: SL, TP1 and TP2 all inside the range -> SL wins, alone
        assert intrabar.resolve_exits(_pos(), Bar(100, 125, 89, 121)) == [("SL", 90.0)]

    def test_tp1_and_tp2_bar_dipping_to_entry_assumes_tp2_before_break_even(self):
        # MODELLING ASSUMPTION (optimistic bias, see resolve_exits docstring):
        # live reconcile runs every 30 s (configs/config.phase2_1k.yaml:314), so
        # the break-even stop can already rest inside this bar. OHLC cannot tell
        # whether price reached TP2 before or after retracing to entry; the
        # backtest assumes TP2 first. low (100) <= entry (100) but > SL (90).
        pos = _pos(sl=90.0, tp1=110.0, tp2=120.0)
        assert intrabar.resolve_exits(pos, Bar(100, 125, 100, 118)) == [("TP1", 110.0), ("TP2", 120.0)]

    def test_tp1_only_when_tp2_not_reached(self):
        assert intrabar.resolve_exits(_pos(), Bar(100, 111, 95, 108)) == [("TP1", 110.0)]

    def test_single_target_closes_at_tp1_only(self):
        assert intrabar.resolve_exits(_pos(tp2=None), Bar(100, 200, 95, 150)) == [("TP1", 110.0)]

    def test_after_tp1_same_as_resolve_exit(self):
        assert intrabar.resolve_exits(_pos(sl=100.0, tp1_hit=True), Bar(115, 121, 112, 120)) == [("TP2", 120.0)]
        assert intrabar.resolve_exits(_pos(sl=100.0, tp1_hit=True), Bar(105, 106, 99, 100)) == [("SL", 100.0)]
        assert intrabar.resolve_exits(_pos(), Bar(100, 101, 99, 100)) == []


# ------------------------------------------------------- engine: real run_cycle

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
    WEAK = False
    LAST = None

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        type(self).LAST = self
        if type(self).WEAK:
            self.intent.check_weakness = lambda df, bias: True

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
    def _run(overrides: dict, weak: bool = False):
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
        monkeypatch.setattr(_ScriptOrch, "WEAK", weak)
        monkeypatch.setattr(bt_engine, "SafeOrchestrator", _ScriptOrch)
        return run_backtest(symbols=[SYM], data=data, config=cfg,
                            initial_balance=2000.0, warmup_bars=WARM,
                            smc_window_bars=500,
                            commission_pct=0.0, funding_pct_per_8h=0.0)
    return _run


def _exits():
    return [(x.reason, x.price) for x in _ScriptOrch.LAST.lifecycle.positions[0].exits]


def _dual_target_pnl(entry: float) -> float:
    tp1 = adverse_fill(LONG["tp1"], "LONG", "TP", CFG)
    tp2 = adverse_fill(LONG["tp2"], "LONG", "TP", CFG)
    half = LONG["size"] / 2
    return half * (tp1 - entry) + half * (tp2 - entry)


@pytest.mark.parametrize("close", [103.5, 102.8], ids=["close_above_tp2", "close_below_tp2"])
def test_bar_crossing_tp1_and_tp2_fills_both_on_that_bar(run, close):
    """M1 + L1: two exits on the crossing bar, both at the slipped level."""
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 104.0, 99.9, close)}
    ov.update(_flat_after(I0 + 2, 102.5, 60))  # never back to 103 afterwards
    r = run(ov)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert _exits() == [("TP1", pytest.approx(adverse_fill(102.0, "LONG", "TP", CFG))),
                        ("TP2", pytest.approx(adverse_fill(103.0, "LONG", "TP", CFG)))]
    assert t["exit_reason"] == "TP2"
    assert t["sim_closed_at"] == str(_frame({}).index[I0 + 1])
    assert t["pnl"] == pytest.approx(_dual_target_pnl(t["entry"]), rel=1e-9)


def test_close_beyond_break_even_is_left_to_the_resolver(run):
    """L1: TP1 bar closes below the BE stop. on_tick used to close at that
    close, unslipped; the resting stop fills on the next bar, slipped."""
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 102.5, 99.0, 99.5)}
    ov.update(_flat_after(I0 + 2, 99.5, 60))
    r = run(ov)
    t = r["trades"][0]
    assert [x[0] for x in _exits()] == ["TP1", "SL"]
    assert t["exit"] == pytest.approx(adverse_fill(99.5, "LONG", "SL", CFG))
    assert t["sim_closed_at"] == str(_frame({}).index[I0 + 2])


def _weak_scenario() -> dict:
    """TP1 on I0+1, then 40 quiet bars above BE, then TP2 on I0+42."""
    ov = {I0: (100, 100.01, 99.99, 100.0), I0 + 1: (100.0, 102.2, 100.0, 101.0)}
    ov.update(_flat_after(I0 + 2, 101.0, 40))
    ov[I0 + 42] = (101.0, 103.2, 101.0, 102.0)
    ov.update(_flat_after(I0 + 43, 102.0, 30))
    return ov


def test_forced_weakness_yields_no_backtest_exit(run):
    """M3: live sends no WEAKNESS order to the exchange, so neither may the backtest."""
    r = run(_weak_scenario(), weak=True)
    assert [x[0] for x in _exits()] == ["TP1", "TP2"]
    assert _ScriptOrch.LAST.lifecycle.positions[0].weakness_exit_count == 0
    t = r["trades"][0]
    assert t["pnl"] == pytest.approx(_dual_target_pnl(t["entry"]), rel=1e-9)


def _clock(monkeypatch, step: _dt.timedelta):
    """engine.lifecycle's wall clock advances `step` on every now() call."""
    state = {"t": _dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc)}

    class _FakeDT(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            state["t"] = state["t"] + step
            return state["t"] if tz else state["t"].replace(tzinfo=None)

    monkeypatch.setattr(lifecycle_mod, "datetime", _FakeDT)


def test_result_is_independent_of_wall_clock_speed(run, monkeypatch):
    """M3: same data, same result whether the machine is fast or slow."""
    results = {}
    for name, step in (("fast", _dt.timedelta(milliseconds=1)),
                       ("live_pace", _dt.timedelta(minutes=15))):
        _clock(monkeypatch, step)
        r = run(_weak_scenario(), weak=True)
        results[name] = ([x[0] for x in _exits()], r["trades"][0]["pnl"], r["final_balance"])
    assert results["fast"] == results["live_pace"]
