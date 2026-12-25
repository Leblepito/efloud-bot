"""Forward shadow log for the daily EMA 10/50 rule: signals and paper PnL, never orders
(docs/research/2026-12-25-daily-trend-holdout-result.md, docs/runbooks/daily-trend-shadow.md)."""
import ast
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts import daily_trend_shadow as sh
from tools import daily_trend_study as ds
from tools import six_strategy_study as ss

COSTS = ss.Costs(0.0012, 0.0003)
SRC = Path(sh.__file__).read_text(encoding="utf-8")


def closes(n=260, end="2027-01-10", drifts=(0.004, -0.004)):
    idx = pd.date_range(end=end, periods=n, freq="D")
    return pd.DataFrame({f"S{i}/USDT": 100 * np.exp(d * np.arange(n))
                         for i, d in enumerate(drifts)}, index=idx)


def test_first_run_logs_only_the_latest_closed_day():
    rows = sh.new_rows(closes(), last_logged=None, costs=COSTS)
    assert {r["day"] for r in rows} == {"2027-01-10"}
    assert {r["symbol"]: r["signal"] for r in rows} == {"S0/USDT": 1, "S1/USDT": -1}


def test_later_runs_backfill_every_missed_day_and_nothing_older():
    rows = sh.new_rows(closes(), last_logged="2027-01-07", costs=COSTS)
    assert sorted({r["day"] for r in rows}) == ["2027-01-08", "2027-01-09", "2027-01-10"]
    assert sh.new_rows(closes(), last_logged="2027-01-10", costs=COSTS) == []


def test_rows_carry_the_same_paper_pnl_as_the_research_tool():
    c = closes()
    rows = sh.new_rows(c, last_logged="2027-01-08", costs=COSTS)
    pos = np.column_stack([ss.trend_pos(c[s].to_numpy(), 10, 50) for s in c.columns])
    want = ds.daily_net(pos, c, COSTS)["per_symbol"]
    for r in rows:
        assert r["net"] == pytest.approx(want.loc[r["day"], r["symbol"].split("/")[0]])
    r0 = next(r for r in rows if r["symbol"] == "S0/USDT" and r["day"] == "2027-01-10")
    assert r0["prev_signal"] == 1 and r0["ret"] == pytest.approx(np.exp(0.004) - 1)
    assert r0["gross"] == pytest.approx(r0["ret"])
    assert r0["net"] == pytest.approx(r0["ret"] - 0.0003)       # funding only, no turnover


def test_a_symbol_with_too_little_history_is_skipped_not_guessed():
    c = closes()
    c.iloc[:100, 1] = np.nan
    rows = sh.new_rows(c, last_logged=None, costs=COSTS)
    assert {r["symbol"] for r in rows} == {"S0/USDT"}


def test_append_is_one_json_line_per_row_and_round_trips(tmp_path):
    log = tmp_path / "logs" / "shadow.jsonl"
    rows = sh.new_rows(closes(), last_logged="2027-01-08", costs=COSTS)
    sh.append_rows(log, rows[:2])
    sh.append_rows(log, rows[2:])
    assert len(log.read_text(encoding="utf-8").splitlines()) == len(rows) == 4
    assert sh.load_rows(log) == json.loads(json.dumps(rows))
    assert sh.last_logged_day(sh.load_rows(log)) == "2027-01-10"
    assert sh.last_logged_day(sh.load_rows(tmp_path / "missing.jsonl")) is None


def test_run_once_is_idempotent(tmp_path):
    log = tmp_path / "shadow.jsonl"
    c = closes()
    assert sh.run_once(log, lambda: c, COSTS) == 2          # first run: latest day, 2 symbols
    assert sh.run_once(log, lambda: c, COSTS) == 0
    later = closes(end="2027-01-12")
    assert sh.run_once(log, lambda: later, COSTS) == 4
    assert len(sh.load_rows(log)) == 6


def test_report_pools_symbols_per_day_and_compares_with_buy_and_hold():
    rows = sh.new_rows(closes(n=400), last_logged="2026-07-01", costs=COSTS)
    rep = sh.report(rows, COSTS)
    assert rep["days"] == 193 and rep["symbols"] == 2
    assert rep["net_total"] == pytest.approx(sum(r["net"] for r in rows) / 2)
    # one symbol up 0.4 %/day, one down: buy and hold nets about the funding cost only
    assert rep["buy_and_hold_net"] < 0 < rep["net_total"]
    assert rep["positive_symbols"] == 2 and rep["enough_days"] is True
    assert sh.report(rows[:20], COSTS)["enough_days"] is False
    assert sh.report([], COSTS) == {"days": 0}


def test_the_script_cannot_place_orders_or_read_credentials():
    """No engine / exchange import, no key lookup: the module only reads public klines."""
    mods = set()
    for node in ast.walk(ast.parse(SRC)):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add(node.module or "")
    assert not [m for m in mods if m.split(".")[0] in ("engine", "exchange", "ccxt", "backend")]
    for word in ("API_KEY", "SECRET", "create_order", "environ"):
        assert word not in SRC
