"""bt-10 / M9 (audit 2026-12-05 F7 (a)): golden replay of the REAL run_cycle.

``tests/backtest/test_live_parity.py`` replaces run_cycle with a script, so no
test drove the real decision path against what live actually did. The golden
replay feeds operator-recorded klines through ``run_backtest`` (real
SafeOrchestrator.run_cycle) and asserts the live journal's entries come out on
the same (symbol, direction, decision bar) with SL/TP within one tick.

The recorded data is NOT in the repo (raw data never enters it): point
``EFLOUD_GOLDEN_REPLAY_DIR`` at a fixture dir (layout: docs/runbooks/backtest-gate.md
§ Golden replay). Without it the live test is skipped with that reason. The
self-generated fixture below proves the harness logic (load, replay, match).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import pytest
import yaml

import backtest.engine as bt_engine
from backtest import golden_replay as gr
from engine import SafeOrchestrator

_LIVE = Path(__file__).resolve().parents[2] / "configs" / "config.phase2_1k.yaml"
_START = pd.Timestamp("2026-11-20 00:00")
_END = pd.Timestamp("2026-11-21 00:00")
_KLINE_LIMIT = 60
_TICK = {"BTC/USDT": 0.1, "ETH/USDT": 0.01}
# decision = entry-bar close; live fills a few seconds later
_T_BTC = _START + pd.Timedelta(hours=2)
_T_ETH = _START + pd.Timedelta(hours=5, minutes=15)
_OPENS = [
    (_T_BTC, "BTC/USDT", "LONG", 95.0, 110.0, 120.0),
    (_T_ETH, "ETH/USDT", "SHORT", 105.0, 90.0, None),
]


# ---------------------------------------------------------------------------
# Live (operator) fixture
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not os.environ.get(gr.ENV_VAR),
    reason=f"{gr.ENV_VAR} not set: the golden replay needs operator-recorded klines + the "
           "live trade journal, which never enter the repo (docs/runbooks/backtest-gate.md)",
)
def test_operator_golden_replay_matches_live_journal():
    path = Path(os.environ[gr.ENV_VAR])
    if not path.is_dir():
        pytest.fail(f"{gr.ENV_VAR}={path} is not a directory")
    report = gr.run(path)
    assert report["ok"], json.dumps(gr.summary(report), indent=2, default=str)


# ---------------------------------------------------------------------------
# Self-generated fixture: proves the harness logic
# ---------------------------------------------------------------------------

def _flat_klines(tf: str, minutes: int) -> pd.DataFrame:
    first = _START - pd.Timedelta(minutes=minutes) * (_KLINE_LIMIT + 5)
    idx = pd.date_range(first, _END, freq=f"{minutes}min", inclusive="left")
    ms = (idx - pd.Timestamp(0)) // pd.Timedelta(milliseconds=1)  # unit-agnostic (pandas 3: us)
    return pd.DataFrame({"timestamp": ms,
                         "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
                         "volume": 1.0})


def _journal_row(ts, symbol, direction, sl, tp1, tp2, n):
    return {"trade_id": f"t{n}", "symbol": symbol, "direction": direction, "timeframe": "15m",
            "entry_timestamp": (ts + pd.Timedelta(seconds=2.5)).isoformat(),
            "entry_price": 100.0, "sl_initial": sl, "tp1_initial": tp1, "tp2_initial": tp2}


def _write_fixture(root: Path, rows=None, kline_limit=_KLINE_LIMIT) -> Path:
    cfg = yaml.safe_load(_LIVE.read_text(encoding="utf-8"))
    cfg["timeframes"]["kline_limit"] = kline_limit
    (root / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (root / "fixture.yaml").write_text(yaml.safe_dump({
        "config": "config.yaml", "replay_start": str(_START), "replay_end": str(_END),
        "balance": 400.0, "tick_size": _TICK}), encoding="utf-8")
    kl = root / "klines"
    kl.mkdir()
    for sym in _TICK:
        for tf, m in (("12h", 720), ("4h", 240), ("15m", 15), ("1d", 1440)):
            _flat_klines(tf, m).to_csv(kl / f"{sym.replace('/', '_')}_{tf}.csv", index=False)
    if rows is None:
        rows = [_journal_row(*o, n) for n, o in enumerate(_OPENS)]
    (root / "trade_journal.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return root


class _Scripted(SafeOrchestrator):
    """Opens the scripted entries at their decision time (stands in for run_cycle)."""

    def run_cycle(self, symbol, df_htf, df_mtf, df_entry, df_daily=None, balance=0.0, now=None):
        for ts, sym, direction, sl, tp1, tp2 in _OPENS:
            if sym == symbol and pd.Timestamp(now) == ts:
                self.lifecycle.open_position(symbol=sym, direction=direction, entry_price=100.0,
                                             sl=sl, tp1=tp1, tp2=tp2, size=1.0)


@pytest.fixture
def scripted(monkeypatch):
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _Scripted)


class TestHarnessEndToEnd:
    def test_replay_matches_its_own_recording(self, tmp_path, scripted):
        report = gr.run(_write_fixture(tmp_path))
        assert report["ok"], gr.summary(report)
        assert len(report["matched"]) == 2
        assert report["skipped_cycles"] == 0

    def test_a_two_tick_sl_difference_fails(self, tmp_path, scripted):
        rows = [_journal_row(*o, n) for n, o in enumerate(_OPENS)]
        rows[0]["sl_initial"] = 95.0 - 2 * _TICK["BTC/USDT"]
        report = gr.run(_write_fixture(tmp_path, rows))
        assert not report["ok"]
        [m] = report["level_mismatches"]
        assert (m["symbol"], m["field"]) == ("BTC/USDT", "sl")
        assert m["ticks"] == pytest.approx(-2.0)  # live - backtest, in ticks

    def test_a_backtest_entry_live_did_not_take_fails(self, tmp_path, scripted):
        rows = [_journal_row(*_OPENS[0], 0)]
        report = gr.run(_write_fixture(tmp_path, rows))
        assert not report["ok"]
        assert [t["symbol"] for t in report["extra_in_backtest"]] == ["ETH/USDT"]

    def test_shallow_history_fails_loudly(self, tmp_path, scripted):
        # klines hold KLINE_LIMIT+5 bars before the start; ask for more
        root = _write_fixture(tmp_path)
        cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
        cfg["timeframes"]["kline_limit"] = _KLINE_LIMIT + 20
        (root / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
        with pytest.raises(ValueError, match="Shallow"):
            gr.run(root)

    def test_missing_fixture_file_names_it(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="fixture.yaml"):
            gr.load_fixture(tmp_path)


def _bt(symbol, direction, opened, sl=95.0, tp1=110.0, tp2=120.0):
    return {"symbol": symbol, "direction": direction, "sim_opened_at": str(opened),
            "sl": sl, "tp1": tp1, "tp2": tp2}


def _live(symbol, direction, ts, sl=95.0, tp1=110.0, tp2=120.0):
    return {"symbol": symbol, "direction": direction, "entry_timestamp": str(ts),
            "sl_initial": sl, "tp1_initial": tp1, "tp2_initial": tp2}


def _compare(live, bt):
    return gr.compare(live, bt, tick_size={"BTC/USDT": 0.1}, entry_minutes=15,
                      start=_START, end=_END)


class TestCompare:
    def test_fill_seconds_after_the_close_matches_that_decision_bar(self):
        r = _compare([_live("BTC/USDT", "LONG", _T_BTC + pd.Timedelta(seconds=14))],
                     [_bt("BTC/USDT", "LONG", _T_BTC)])
        assert r["ok"] and len(r["matched"]) == 1

    def test_a_different_decision_bar_does_not_match(self):
        r = _compare([_live("BTC/USDT", "LONG", _T_BTC + pd.Timedelta(minutes=15, seconds=3))],
                     [_bt("BTC/USDT", "LONG", _T_BTC)])
        assert not r["ok"]
        assert len(r["missing_in_backtest"]) == 1 and len(r["extra_in_backtest"]) == 1

    def test_direction_must_match(self):
        r = _compare([_live("BTC/USDT", "SHORT", _T_BTC)], [_bt("BTC/USDT", "LONG", _T_BTC)])
        assert not r["ok"] and not r["matched"]

    def test_sub_tick_rounding_passes(self):
        r = _compare([_live("BTC/USDT", "LONG", _T_BTC, sl=95.04, tp1=109.96)],
                     [_bt("BTC/USDT", "LONG", _T_BTC)])
        assert r["ok"], r

    def test_single_target_on_one_side_only_fails(self):
        r = _compare([_live("BTC/USDT", "LONG", _T_BTC, tp2=None)],
                     [_bt("BTC/USDT", "LONG", _T_BTC)])
        assert not r["ok"]
        assert r["level_mismatches"][0]["field"] == "tp2"

    def test_rows_outside_the_window_are_ignored(self):
        before = _START - pd.Timedelta(hours=1)
        after = _END + pd.Timedelta(hours=1)
        r = _compare([_live("BTC/USDT", "LONG", before), _live("BTC/USDT", "LONG", after)],
                     [_bt("BTC/USDT", "LONG", after)])
        assert r["ok"] and not r["matched"]

    def test_symbol_without_a_tick_size_fails_loudly(self):
        with pytest.raises(KeyError, match="ETH/USDT"):
            _compare([_live("ETH/USDT", "LONG", _T_BTC)], [_bt("ETH/USDT", "LONG", _T_BTC)])


def test_real_run_cycle_replays_the_fixture_without_raising(tmp_path):
    """No script: the real run_cycle runs every cycle of the window. A flat
    market takes no entry, so an empty journal matches."""
    report = gr.run(_write_fixture(tmp_path, rows=[]))
    assert report["cycles"] == 2 * 97  # 2 symbols x 15m decisions at start..end inclusive
    assert report["skipped_cycles"] == 0
    assert report["ok"], gr.summary(report)
