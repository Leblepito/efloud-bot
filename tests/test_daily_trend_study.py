"""Daily trend following (pre-registered spec docs/research/2026-12-25-daily-trend-spec.md)."""
import numpy as np
import pandas as pd
import pytest

from tools import daily_trend_study as ds
from tools import six_strategy_study as ss

COSTS = ss.Costs(0.0012, 0.0003)


def test_tsmom_is_the_sign_of_the_k_day_return():
    c = np.array([10, 11, 12, 13, 12, 9, 8, 14], dtype=float)
    assert list(ds.tsmom_pos(c, k=3)) == [0, 0, 0, 1, 1, -1, -1, 1]


def _closes(cols, start="2020-10-01"):
    n = len(next(iter(cols.values())))
    return pd.DataFrame(cols, index=pd.date_range(start, periods=n, freq="D"))


def test_daily_net_charges_turnover_and_funding_every_day():
    closes = _closes({"A/USDT": [100.0, 110.0, 121.0, 121.0]})
    pos = np.array([[1.0], [1.0], [0.0], [0.0]])
    out = ds.daily_net(pos, closes, COSTS)
    # indexed by the day whose return is earned (the bar's open day)
    assert list(out["net"].index) == list(closes.index)
    assert list(out["gross"]) == pytest.approx([0, 0.10, 0.10, 0])
    assert list(out["net"]) == pytest.approx([-0.0012, 0.10 - 0.0003, 0.10 - 0.0003 - 0.0012, 0])
    assert list(out["per_symbol"]["A"]) == pytest.approx(list(out["net"]))


def test_daily_net_averages_symbols_to_unit_gross_exposure():
    closes = _closes({"A/USDT": [100.0, 110.0], "B/USDT": [100.0, 90.0]})
    out = ds.daily_net(np.array([[1.0, -1.0], [1.0, -1.0]]), closes, ss.Costs(0.0, 0.0))
    assert out["gross"].iloc[1] == pytest.approx(0.10)


def _stats(a_net, b_net, per_symbol=None, entries=60):
    a = pd.Series(a_net, index=pd.date_range("2021-01-01", periods=len(a_net), freq="D"))
    b = pd.Series(b_net, index=pd.date_range("2025-06-01", periods=len(b_net), freq="D"))
    per = per_symbol or {f"S{i}": 0.1 for i in range(10)}
    return ds.pregate(a, b, entries, per)


def test_gate_passes_a_steady_winner_and_names_six_criteria():
    rng = np.random.default_rng(1)
    g = _stats(0.002 + rng.normal(0, 0.01, 365), 0.002 + rng.normal(0, 0.01, 372))
    assert g["verdict"] == "PASS"
    assert list(g["criteria"]) == ["net_a_and_b", "bootstrap_lb", "sharpe",
                                   "positive_quarters", "entries", "positive_symbols"]


def test_gate_fails_when_one_window_loses_or_symbols_are_concentrated():
    rng = np.random.default_rng(1)
    win, lose = 0.004 + rng.normal(0, 0.01, 365), -0.0005 + rng.normal(0, 0.001, 372)
    g = _stats(win, lose)
    assert not g["criteria"]["net_a_and_b"]["passed"] and g["verdict"] == "FAIL"
    ok = 0.002 + rng.normal(0, 0.01, 365)
    per = {f"S{i}": (1.0 if i < 5 else -0.1) for i in range(10)}
    g2 = _stats(ok, ok[:360], per_symbol=per)
    assert [k for k, c in g2["criteria"].items() if not c["passed"]] == ["positive_symbols"]
    g3 = _stats(ok, ok[:360], entries=49)
    assert [k for k, c in g3["criteria"].items() if not c["passed"]] == ["entries"]


def test_run_study_reports_both_variants_three_windows_and_buy_and_hold():
    rng = np.random.default_rng(5)
    idx = pd.date_range("2020-07-01", "2026-06-07", freq="D")
    closes = pd.DataFrame({f"{s}/USDT": 100 * np.exp(np.cumsum(rng.normal(0, 0.03, len(idx))))
                           for s in "ABCDEFGHIJ"}, index=idx)
    rep = ds.run_study(closes, COSTS)
    assert list(rep["variants"]) == ["D1", "D2"]
    d1 = rep["variants"]["D1"]
    assert d1["windows"]["A"]["days"] == 365 and d1["windows"]["B"]["days"] == 372
    assert d1["windows"]["seen"]["days"] == 1247
    assert d1["gate"]["days"] == 737 and len(d1["per_symbol_net_gate"]) == 10
    assert d1["windows"]["A"]["net_total"] <= d1["windows"]["A"]["gross_total"]
    assert set(rep["buy_and_hold"]) == {"A", "B", "seen"}
    assert rep["family_verdict"].startswith(("PASS", "CLOSED"))


def test_run_study_never_reads_bars_after_the_gate_end():
    idx = pd.date_range("2020-07-01", "2026-07-31", freq="D")
    c = pd.DataFrame({f"{s}/USDT": np.linspace(100, 200, len(idx)) for s in "ABCDEFGHIJ"}, index=idx)
    spiked = c.copy()
    spiked.loc["2026-06-08":] *= 5
    assert ds.run_study(c, COSTS)["variants"] == ds.run_study(spiked, COSTS)["variants"]


# ---- holdout read (docs/research/2026-12-25-daily-trend-holdout-spec.md) -----------

def _long_history(drift):
    idx = pd.date_range("2020-07-01", "2026-12-31", freq="D")
    return pd.DataFrame({f"{s}/USDT": 100 * np.exp(drift * np.arange(len(idx)))
                         for s in "ABCDEFGHIJ"}, index=idx)


def test_holdout_is_absent_by_default_and_spans_2026_06_08_to_12_05():
    c = _long_history(-0.002)
    assert "holdout" not in ds.run_study(c, COSTS)
    h = ds.run_study(c, COSTS, open_holdout=True)["holdout"]
    assert h["buy_and_hold"]["days"] == 181
    assert h["variants"]["D1"]["summary"]["days"] == 181
    # a steady downtrend: the short side nets above zero, beats buy and hold, on all symbols
    assert h["variants"]["D1"]["verdict"] == "STANDS" and h["verdict"].startswith("STANDS")


def test_holdout_closes_the_family_when_the_rule_does_not_beat_buy_and_hold():
    h = ds.run_study(_long_history(0.002), COSTS, open_holdout=True)["holdout"]
    # steady uptrend: the rule is long like buy and hold but pays turnover, so it cannot beat it
    d1 = h["variants"]["D1"]
    assert d1["criteria"]["net_positive"]["passed"]
    assert not d1["criteria"]["beats_buy_and_hold"]["passed"]
    assert h["verdict"].startswith("CLOSED")


def test_holdout_read_ignores_bars_after_its_end_and_keeps_the_gate_result():
    c = _long_history(-0.002)
    spiked = c.copy()
    spiked.loc["2026-12-06":] *= 5
    a, b = ds.run_study(c, COSTS, open_holdout=True), ds.run_study(spiked, COSTS, open_holdout=True)
    assert a == b
    assert a["variants"] == ds.run_study(c, COSTS)["variants"]
