"""bt-06 (audit 2026-12-05 M5 / H5 / L3 / M8 / M4): backtest cost model.

M5 (C5): a config without a ``backtest:`` cost block silently ran GROSS
(commission and funding fell back to 0.0). Now ``run_backtest`` fails closed
unless both rates come from the block or from explicit arguments (an explicit
``commission_pct=0.0, funding_pct_per_8h=0.0`` is a deliberate gross run).

H5 (FE-5 / C6): slippage was hard-coded (``SlippageConfig()``). Now the
``backtest:`` block may set ``entry_slip_pct`` / ``sl_slip_pct`` /
``exit_slip_pct`` (TP leg); absent keys keep the ``SlippageConfig`` defaults.

L3 (C1 / C2): funding was ``floor(hours / 8)`` periods on the full entry
notional. Now it is charged per real 00/08/16 UTC funding stamp the position
was open across, on the notional still open at that stamp (after partials).

M8 (F1 / FE-9): the CLI default ``--balance`` was 2000; it is now the config's
``safety.starting_balance`` (the live account size).
"""
from __future__ import annotations

import pandas as pd
import pytest
import yaml

import backtest.cli as bt_cli
import backtest.engine as bt_engine
from backtest.engine import run_backtest
import backtest.metrics as bt_metrics
import backtest.slippage as bt_slippage
from backtest.slippage import SlippageConfig, adverse_fill
from engine import SafeOrchestrator

SYM = "BTC/USDT"
CFG_PATH = "configs/config.phase2_1k.yaml"
T0 = pd.Timestamp("2026-01-01")


def _cfg() -> dict:
    with open(CFG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _flat_df(n=400, price=100.0):
    idx = pd.date_range(T0, periods=n, freq="15min")
    return pd.DataFrame({"open": price, "high": price, "low": price,
                         "close": price, "volume": 1.0}, index=idx)


# ------------------------------------------------------------- M5 fail-closed

def test_config_without_backtest_block_raises():
    cfg = _cfg()
    cfg.pop("backtest")
    df = _flat_df()
    with pytest.raises(ValueError, match="backtest"):
        run_backtest(symbols=[SYM], data={SYM: {"4h": df, "12h": df, "15m": df, "1d": df}},
                     config=cfg, initial_balance=2000.0)


@pytest.mark.parametrize("missing", ["commission_pct", "funding_pct_per_8h"])
def test_backtest_block_missing_a_rate_raises(missing):
    cfg = _cfg()
    cfg["backtest"].pop(missing)
    df = _flat_df()
    with pytest.raises(ValueError, match=missing):
        run_backtest(symbols=[SYM], data={SYM: {"4h": df, "12h": df, "15m": df, "1d": df}},
                     config=cfg, initial_balance=2000.0)


# ------------------------------------------------------------ H5 slippage cfg

def test_slippage_keys_are_read_from_backtest_block():
    s = bt_slippage.slippage_from_config({"backtest": {"entry_slip_pct": 0.02, "sl_slip_pct": 0.3,
                                           "exit_slip_pct": 0.01}})
    assert (s.entry_slip_pct, s.sl_slip_pct, s.exit_slip_pct) == (0.02, 0.3, 0.01)


def test_absent_slippage_keys_keep_defaults():
    d = SlippageConfig()
    s = bt_slippage.slippage_from_config({"backtest": {"commission_pct": 0.07, "entry_slip_pct": 0.02}})
    assert s.entry_slip_pct == 0.02
    assert (s.sl_slip_pct, s.exit_slip_pct) == (d.sl_slip_pct, d.exit_slip_pct)


# ------------------------------------------------------- scripted-run harness

class _OpenAt(SafeOrchestrator):
    """run_cycle replaced by one scripted LONG open when ``now == OPEN_TS``.

    bt-07 / L5: ``now`` is the decision bar's CLOSE, i.e. the fill time, so
    ``OPEN_TS`` is the trade's ``sim_opened_at`` (decision bar = OPEN_TS - 15m).
    """
    OPEN_TS: pd.Timestamp = T0
    SPEC: dict = {}

    def run_cycle(self, symbol, df_htf, df_mtf, df_entry, df_daily=None,
                  balance=0.0, now=None):
        if pd.Timestamp(now) == type(self).OPEN_TS and not self.lifecycle.positions:
            s = type(self).SPEC
            self.lifecycle.open_position(symbol, "LONG", 100.0, 1.0, s["sl"], s["tp1"], s["tp2"])


def _scripted_run(monkeypatch, *, open_ts, max_hold_h, cfg=None, df=None,
                  commission_pct=0.0, funding_pct_per_8h=0.01,
                  sl=90.0, tp1=200.0, tp2=300.0):
    cfg = cfg or _cfg()
    cfg["safety"]["max_holding_hours"] = max_hold_h
    df = _flat_df() if df is None else df
    monkeypatch.setattr(_OpenAt, "OPEN_TS", pd.Timestamp(open_ts))
    monkeypatch.setattr(_OpenAt, "SPEC", {"sl": sl, "tp1": tp1, "tp2": tp2})
    monkeypatch.setattr(bt_engine, "SafeOrchestrator", _OpenAt)
    return run_backtest(symbols=[SYM], data={SYM: {"4h": df, "12h": df, "15m": df, "1d": df}},
                        config=cfg, initial_balance=2000.0,
                        commission_pct=commission_pct, funding_pct_per_8h=funding_pct_per_8h)


def test_slippage_keys_reach_fills(monkeypatch):
    cfg = _cfg()
    cfg["backtest"].update({"entry_slip_pct": 0.02, "sl_slip_pct": 0.3})
    r = _scripted_run(monkeypatch, cfg=cfg, open_ts="2026-01-03 07:00", max_hold_h=2)
    custom = bt_slippage.slippage_from_config(cfg)
    t = r["trades"][0]
    assert t["sim_opened_at"] == "2026-01-03 07:00:00"
    assert t["entry"] == pytest.approx(adverse_fill(100.0, "LONG", "entry", custom))
    # max-hold close is a market exit on the SL leg
    assert t["exit"] == pytest.approx(adverse_fill(100.0, "LONG", "SL", custom))


# ------------------------------------------------------------ L3 funding stamps

def test_funding_stamps_are_00_08_16_utc_in_open_close_interval():
    assert bt_metrics.funding_stamps(pd.Timestamp("2026-01-01 07:00"), pd.Timestamp("2026-01-01 09:00")) \
        == [pd.Timestamp("2026-01-01 08:00")]
    # 7.9 h held between two stamps: none
    assert bt_metrics.funding_stamps(pd.Timestamp("2026-01-01 00:05"),
                          pd.Timestamp("2026-01-01 07:59")) == []
    # opened exactly at a stamp (fill after it) does not pay it; open at close does
    assert bt_metrics.funding_stamps(pd.Timestamp("2026-01-01 08:00"), pd.Timestamp("2026-01-01 16:00")) \
        == [pd.Timestamp("2026-01-01 16:00")]
    assert len(bt_metrics.funding_stamps(pd.Timestamp("2026-01-01 07:00"),
                              pd.Timestamp("2026-01-01 16:30"))) == 2


def test_funding_notional_uses_remaining_size_after_partials():
    o, c = pd.Timestamp("2026-01-01 07:00"), pd.Timestamp("2026-01-01 17:00")
    # half closed at 09:00 -> stamp 08:00 on 1.0, stamp 16:00 on 0.5
    exits = [(pd.Timestamp("2026-01-01 09:00"), 0.5), (c, 0.5)]
    assert bt_metrics.funding_notional(o, c, 100.0, 1.0, exits) == pytest.approx(100.0 + 50.0)
    # an exit fill in the bar OPENING at a stamp still held the position at it
    exits = [(pd.Timestamp("2026-01-01 08:00"), 0.5), (c, 0.5)]
    assert bt_metrics.funding_notional(o, c, 100.0, 1.0, exits) == pytest.approx(100.0 + 50.0)


def test_two_hour_trade_crossing_0800_pays_funding(monkeypatch):
    # decision bar 06:45 -> fill at its close 07:00; max-hold 2 h closes at 09:00
    r = _scripted_run(monkeypatch, open_ts="2026-01-03 07:00", max_hold_h=2)
    t = r["trades"][0]
    assert (t["sim_opened_at"], t["sim_closed_at"]) == ("2026-01-03 07:00:00", "2026-01-03 09:00:00")
    assert t["exit_reason"] == "MANUAL"
    assert t["funding"] == pytest.approx(0.0001 * t["entry"] * 1.0, abs=1e-6)
    assert r["total_funding"] == pytest.approx(t["funding"], abs=1e-4)  # rounded to 4 dp


def test_trade_between_stamps_pays_no_funding(monkeypatch):
    # decision bar 00:00 -> fill 00:15, max-hold 7.5 h closes at 07:45: no 00/08/16 stamp in between
    r = _scripted_run(monkeypatch, open_ts="2026-01-04 00:15", max_hold_h=7.5)
    t = r["trades"][0]
    assert (t["sim_opened_at"], t["sim_closed_at"]) == ("2026-01-04 00:15:00", "2026-01-04 07:45:00")
    assert t["exit_reason"] == "MANUAL"
    assert r["total_funding"] == 0.0


def test_funding_after_tp1_partial_is_on_remaining_notional(monkeypatch):
    df = _flat_df()
    k = df.index.get_loc(pd.Timestamp("2026-01-03 07:30"))
    # TP1 fills in the 07:30 bar (before 08:00); price then holds above break-even
    df.iloc[k, :4] = [100.5, 101.5, 100.5, 100.8]
    df.iloc[k + 1:, :4] = 100.8
    r = _scripted_run(monkeypatch, df=df, open_ts="2026-01-03 07:00", max_hold_h=2,
                      tp1=101.0, tp2=300.0)
    t = r["trades"][0]
    assert t["sim_opened_at"] == "2026-01-03 07:00:00"
    assert t["funding"] == pytest.approx(0.0001 * t["entry"] * 0.5, abs=1e-6)


# ---------------------------------------------------------- M8 balance default

def test_cli_balance_defaults_to_config_starting_balance(monkeypatch, tmp_path):
    args = bt_cli.build_parser().parse_args(
        ["single", "--symbol", SYM, "--config", str(_abs_cfg())])
    assert args.balance is None
    seen, starting = {}, _cfg()["safety"]["starting_balance"]

    def fake_run(**kw):
        seen["initial_balance"] = kw["initial_balance"]
        return {"skipped_cycles": 0, "cycles": 1}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bt_cli, "_load_data_for_period", lambda *a, **k: {})
    monkeypatch.setattr(bt_cli, "capture_provenance", lambda d, **k: d.mkdir(parents=True))
    monkeypatch.setattr(bt_cli, "run_backtest", fake_run)
    bt_cli.cmd_single(args)
    assert seen["initial_balance"] == pytest.approx(starting)


def test_cli_explicit_balance_wins():
    args = bt_cli.build_parser().parse_args(["single", "--symbol", SYM, "--balance", "5000"])
    assert bt_cli._balance(args, _cfg()) == 5000.0


def _abs_cfg():
    from pathlib import Path
    return Path(CFG_PATH).resolve()
