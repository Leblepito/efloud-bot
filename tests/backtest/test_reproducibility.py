"""bt-07: reproducible backtest runs (audit 2026-12-05 M11 / L5 / L4).

M11 (MS-06): the CLI window ended at the wall clock (``time.time()``), the data
was not cut at that end, result.json carried no window / config hash / data
manifest, and trade ``id`` / ``opened_at`` / ``closed_at`` were uuid / wall
clock, so two runs of the same code on the same cache never gave the same file.
Fix: ``--end`` (UTC), data cut at bars closed by ``end``, a deterministic
``provenance`` block in result.json, sim-time / sequential trade fields.

L5 (LA-5 / C13): ``run_cycle`` got the decision bar's OPEN as ``now`` while the
decision (and the live call, ~2 s after the candle closes) is at its CLOSE.

L4 (LA-4 / F10): a BTC/ETH backtest trained the regime model into the repo's
``state/regime_model_weights.json`` (wall-clock 24 h gate, absolute path).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

import backtest.cli as bt_cli
import backtest.engine as bt_engine
from backtest.engine import run_backtest
from data.cache import OHLCVCache
from engine import SafeOrchestrator

SYM = "BTC/USDT"
REPO = Path(__file__).resolve().parents[2]
CFG_PATH = REPO / "configs" / "config.phase2_1k.yaml"
END = "2026-11-20T00:00"
END_TS = pd.Timestamp(END)
KLINE = 60  # small live window so the synthetic cache stays tiny


def _cfg() -> dict:
    with open(CFG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _bars(tf_minutes: int, last_open: pd.Timestamp, n: int, seed: int = 0) -> pd.DataFrame:
    """Prices are a function of the timestamp, so a longer cache repeats the same bars."""
    idx = pd.date_range(end=last_open, periods=n, freq=f"{tf_minutes}min")
    hours = idx.asi8 / 3.6e12
    close = 100.0 + 5.0 * np.sin(hours / (7.0 + seed % 5)) + np.sin(hours * 1.3)
    return pd.DataFrame({"open": close, "high": close + 0.3, "low": close - 0.3,
                         "close": close, "volume": 1.0 + (hours % 7) / 7}, index=idx)


def _write_cache(root: Path, extra_days: int = 3) -> None:
    """Bars for every TF reaching ``extra_days`` PAST ``END`` (a cache refreshed later)."""
    cache = OHLCVCache(root / "cache" / "ohlcv")
    last = END_TS + pd.Timedelta(days=extra_days)
    for tf, minutes, n in (("15m", 15, 3000), ("4h", 240, 400), ("12h", 720, 200), ("1d", 1440, 200)):
        cache.put(SYM, tf, _bars(minutes, last.floor(f"{minutes}min") - pd.Timedelta(minutes=minutes),
                                 n, seed=minutes))


def _write_cfg(root: Path) -> Path:
    cfg = _cfg()
    cfg["timeframes"]["kline_limit"] = KLINE
    p = root / "configs" / "config.phase2_1k.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return p


# ------------------------------------------------------------------- M11 --end

def test_every_run_command_accepts_end():
    p = bt_cli.build_parser()
    for argv in (["single", "--symbol", SYM], ["portfolio", "--symbols", SYM],
                 ["grid", "--grid", "g.yaml", "--symbols", SYM], ["compare", "--symbols", SYM]):
        assert p.parse_args(argv + ["--end", END]).end == END


def test_end_fixes_the_window_and_cuts_bars_closing_after_it(tmp_path):
    _write_cache(tmp_path)
    end_ms = int(END_TS.timestamp() * 1000)
    data = bt_cli._load_data_for_period([SYM], ["15m", "12h"], period_days=2,
                                        cache_dir=tmp_path / "cache" / "ohlcv",
                                        verify_sha=False, history_bars=KLINE, end_ms=end_ms)
    for tf, minutes in (("15m", 15), ("12h", 720)):
        df = data[SYM][tf]
        # every bar is CLOSED by the window end; the bar closing exactly at end is kept
        assert df.index[-1] + pd.Timedelta(minutes=minutes) == END_TS
        # the start is end - period - live history, independent of the wall clock
        start = END_TS - pd.Timedelta(days=2) - KLINE * pd.Timedelta(minutes=minutes)
        assert df.index[0] >= start and df.index[0] - pd.Timedelta(minutes=minutes) < start


def test_end_parses_utc_and_rejects_garbage():
    assert bt_cli._end_ms(END) == int(END_TS.timestamp() * 1000)
    assert bt_cli._end_ms("2026-11-20T03:00+03:00") == int(END_TS.timestamp() * 1000)
    with pytest.raises(SystemExit):
        bt_cli._end_ms("not-a-date")


class _OneTrade(SafeOrchestrator):
    """Fast stand-in: one scripted LONG on the first cycle (real lifecycle -> real id/opened_at)."""

    def run_cycle(self, symbol, df_htf, df_mtf, df_entry, df_daily=None,
                  balance=0.0, now=None):
        if not self.lifecycle.positions:
            px = float(df_entry["close"].iloc[-1])
            self.lifecycle.open_position(symbol, "LONG", px, 1.0, px - 0.5, px + 0.5, None)


def _cli_run(tmp_path, monkeypatch) -> tuple[dict, dict]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _OneTrade)
    before = set((tmp_path / "reports" / "backtests").glob("*")) if (
        tmp_path / "reports" / "backtests").exists() else set()
    args = bt_cli.build_parser().parse_args(
        ["single", "--symbol", SYM, "--period-days", "2", "--config", "configs/config.phase2_1k.yaml",
         "--end", END])
    bt_cli.cmd_single(args)
    (out,) = set((tmp_path / "reports" / "backtests").glob("*")) - before
    return (json.loads((out / "result.json").read_text()),
            json.loads((out / "provenance.json").read_text()))


def test_two_runs_with_the_same_end_give_identical_results_and_provenance(tmp_path, monkeypatch):
    _write_cache(tmp_path)
    _write_cfg(tmp_path)
    r1, _ = _cli_run(tmp_path, monkeypatch)
    _write_cache(tmp_path, extra_days=5)  # the cache is refreshed past END in between
    r2, _ = _cli_run(tmp_path, monkeypatch)
    assert r1["trades"], "scripted run must produce a trade"
    assert r1 == r2


def test_result_carries_window_config_data_costs_and_git(tmp_path, monkeypatch):
    _write_cache(tmp_path)
    cfg_path = _write_cfg(tmp_path)
    r, prov_file = _cli_run(tmp_path, monkeypatch)
    prov = r["provenance"]
    assert prov["window"]["end"] == str(END_TS)
    assert prov["window"]["start"] == str(END_TS - pd.Timedelta(days=2))
    assert prov["window"]["period_days"] == 2
    import hashlib
    assert prov["config"]["sha256"] == hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    m = prov["data"][SYM]["15m"]
    assert set(m) == {"min_ts", "max_ts", "rows", "sha256"}
    assert pd.Timestamp(m["max_ts"]) + pd.Timedelta(minutes=15) == END_TS
    assert prov["costs"] == {"commission_pct": 0.07, "funding_pct_per_8h": 0.01,
                             "slippage": r["slippage"]}
    assert set(prov["git"]) == {"sha", "dirty"}
    assert prov["args"]["end"] == END and prov["args"]["symbol"] == SYM
    # git state is the code's repo, not the cwd the CLI was started from
    import subprocess
    head = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    assert prov["git"]["sha"] == head
    assert "started_at" in prov_file  # wall-clock environment stays in provenance.json


def test_trade_ids_and_times_are_sim_based(tmp_path, monkeypatch):
    _write_cache(tmp_path)
    _write_cfg(tmp_path)
    r, _ = _cli_run(tmp_path, monkeypatch)
    t = r["trades"][0]
    assert t["id"] == "bt-00001"
    assert t["opened_at"] == t["sim_opened_at"] and t["closed_at"] == t["sim_closed_at"]


# --------------------------------------------------------------- L5 sim now

class _Recorder(SafeOrchestrator):
    SEEN: list = []

    def run_cycle(self, symbol, df_htf, df_mtf, df_entry, df_daily=None,
                  balance=0.0, now=None):
        type(self).SEEN.append((pd.Timestamp(now), df_entry.index[-1]))
        if not self.lifecycle.positions:
            px = float(df_entry["close"].iloc[-1])
            self.lifecycle.open_position(symbol, "LONG", px, 1.0, px - 50, px + 50, None)


def test_run_cycle_now_is_the_decision_bar_close(monkeypatch):
    """Live calls run_cycle just after the candle closes; the 23:45 bar's loss is next day's."""
    monkeypatch.setattr(_Recorder, "SEEN", [])
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _Recorder)
    df = _bars(15, pd.Timestamp("2026-01-05 23:45"), 300)
    r = run_backtest(symbols=[SYM], data={SYM: {"4h": df, "12h": df, "15m": df, "1d": df}},
                     config=_cfg(), initial_balance=2000.0, warmup_bars=200, smc_window_bars=200)
    assert all(now == e_last + pd.Timedelta(minutes=15) for now, e_last in _Recorder.SEEN)
    first_now, first_bar = _Recorder.SEEN[0]
    # the position fills at the decision-bar close: that is its sim open time
    assert r["trades"][0]["sim_opened_at"] == str(first_bar + pd.Timedelta(minutes=15))


# ----------------------------------------------------------- L4 state writes

@pytest.fixture
def sentinel_weights():
    """Put a sentinel in the repo's regime weights file; restore the original after."""
    path = REPO / "state" / "regime_model_weights.json"
    original = path.read_bytes() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"sentinel": "bt-07"}')
    try:
        yield path
    finally:
        if original is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(original)


def test_btc_backtest_does_not_write_the_repo_regime_weights(sentinel_weights):
    df = _bars(15, pd.Timestamp("2026-01-05 23:45"), 330, seed=7)
    run_backtest(symbols=[SYM], data={SYM: {"4h": df, "12h": df, "15m": df, "1d": df}},
                 config=_cfg(), initial_balance=2000.0, warmup_bars=250, smc_window_bars=250,
                 smc_version="v1")
    assert sentinel_weights.read_bytes() == b'{"sentinel": "bt-07"}'


# ------------------------------------------------- M11 grid / compare manifest

def _grid_run(tmp_path, monkeypatch) -> dict:
    """cmd_grid over a 2-config grid; returns the run's manifest.json."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _OneTrade)
    grid = tmp_path / "grid.yaml"
    grid.write_text(yaml.safe_dump({"base": "configs/config.phase2_1k.yaml",
                                    "overrides": {"backtest.commission_pct": [0.07, 0.05]}}),
                    encoding="utf-8")
    root = tmp_path / "reports" / "backtests"
    before = set(root.glob("grid_*")) if root.exists() else set()
    bt_cli.cmd_grid(bt_cli.build_parser().parse_args(
        ["grid", "--grid", "grid.yaml", "--symbols", SYM, "--period-days", "2", "--end", END]))
    (out,) = set(root.glob("grid_*")) - before
    return json.loads((out / "manifest.json").read_text())


def test_grid_writes_a_deterministic_manifest(tmp_path, monkeypatch):
    _write_cache(tmp_path)
    cfg_path = _write_cfg(tmp_path)
    m1 = _grid_run(tmp_path, monkeypatch)
    _write_cache(tmp_path, extra_days=5)  # cache refreshed past END in between
    m2 = _grid_run(tmp_path, monkeypatch)
    assert m1 == m2
    import hashlib
    assert m1["window"] == {"start": str(END_TS - pd.Timedelta(days=2)), "end": str(END_TS),
                            "period_days": 2}
    assert m1["config"]["sha256"] == hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    assert m1["grid"]["sha256"] == hashlib.sha256((tmp_path / "grid.yaml").read_bytes()).hexdigest()
    assert pd.Timestamp(m1["data"][SYM]["15m"]["max_ts"]) + pd.Timedelta(minutes=15) == END_TS
    assert set(m1["git"]) == {"sha", "dirty"} and m1["args"]["end"] == END
    assert "costs" not in m1  # costs vary per grid config; each result row carries its own


def test_compare_report_carries_provenance(tmp_path, monkeypatch):
    _write_cache(tmp_path)
    cfg_path = _write_cfg(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _OneTrade)
    bt_cli.cmd_compare(bt_cli.build_parser().parse_args(
        ["compare", "--symbols", SYM, "--period-days", "2",
         "--config", "configs/config.phase2_1k.yaml", "--end", END]))
    (out,) = (tmp_path / "reports" / "backtests").glob("*compare*")
    report = json.loads((out / "comparison.json").read_text())
    prov = report["provenance"]
    import hashlib
    assert prov["window"]["end"] == str(END_TS)
    assert prov["config"]["sha256"] == hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    assert pd.Timestamp(prov["data"][SYM]["15m"]["max_ts"]) + pd.Timedelta(minutes=15) == END_TS
    assert prov["costs"]["commission_pct"] == report["v1"]["commission_pct"]
    assert prov["args"]["end"] == END
