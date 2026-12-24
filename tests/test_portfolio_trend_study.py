import json

import numpy as np
import pandas as pd
import pytest

from backtest import portfolio_trend as pt
from tools import portfolio_trend_study as st


def _write(root, name, first, last, drift, n=25, seed=3):
    idx = pd.date_range(first, last, freq="D")
    cols = [f"S{i:02d}" for i in range(n)]
    sign = np.where(np.arange(n) % 2, 1, -1)
    r = np.random.default_rng(seed).normal(0, 0.04, (len(idx), n)) + drift * sign
    close = pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), idx, cols)
    frames = {"open": close.shift(1).fillna(100.0), "close": close,
              "quote_volume": close * 0 + 1e6, "funding": close * 0}
    (root / name).mkdir(parents=True)
    for k, v in frames.items():
        v.to_parquet(root / name / f"{k}.parquet")


@pytest.fixture
def panels(tmp_path):
    def make(is_drift=0.01, spot=0.01, futures=0.01):
        _write(tmp_path, "futures_2020-08_2023-08", "2020-08-01", "2023-08-31", is_drift)
        _write(tmp_path, "spot_2018-12_2021-02", "2018-12-01", "2021-02-28", spot)
        _write(tmp_path, "futures_2023-03_2026-05", "2023-03-01", "2026-05-31", futures)
        return tmp_path
    return make


def _run(root, stage, *extra):
    out = root / f"{stage}.json"
    code = st.main([stage, "--panels", str(root), "--out", str(out), *extra])
    return code, json.loads(out.read_text()) if out.exists() else None


def test_trend_in_every_era_passes_both_stages(panels):
    root = panels()
    code, res = _run(root, "is")
    assert code == 0 and res["eras"]["base"]["futures_is"]["days"] == 913
    code, res = _run(root, "open", "--is-result", str(root / "is.json"))
    assert code == 0 and res["verdict"] == "PASS"
    assert res["eras"]["base"]["futures"]["days"] == 1004
    assert res["eras"]["double_cost"]["futures"]["mean_daily"] < res["eras"]["base"]["futures"]["mean_daily"]


def test_open_is_refused_without_a_passing_is_result(panels):
    root = panels()
    assert _run(root, "open") == (3, None)
    (root / "bad.json").write_text(json.dumps({"family": st.FAMILY, "verdict": "FAIL"}))
    assert _run(root, "open", "--is-result", str(root / "bad.json")) == (3, None)


def test_a_stage_runs_once(panels):
    root = panels()
    _run(root, "is")
    before = (root / "is.json").read_text()
    assert _run(root, "is")[0] == 3 and (root / "is.json").read_text() == before


def _result(values, start):
    idx = pd.date_range(start, periods=len(values), freq="D")
    by = pd.DataFrame({f"S{i}": np.asarray(values) / 5 for i in range(5)}, idx)
    return pt.Result(by.sum(axis=1), by, by * 0 + 0.2)


def test_an_era_that_loses_fails_even_if_the_pool_wins():
    rng = np.random.default_rng(0)
    good = _result(rng.normal(0.004, 0.01, 600), "2019-07-01")
    bad = _result(rng.normal(-0.0005, 0.001, 1000), "2023-09-01")
    res = st.verdict({"spot": good, "futures": bad})
    assert res["criteria"]["pooled_mean_lb95"]["passed"] is True
    assert res["verdict"] == "FAIL"


def test_profit_from_two_symbols_fails():
    r = _result(np.full(900, -0.0001), "2023-09-01")
    by = r.by_symbol.copy()
    by[["S0", "S1"]] += 0.002
    r = pt.Result(by.sum(axis=1), by, r.weights)
    res = st.verdict({"futures": r})
    assert res["criteria"]["pooled_mean_lb95"]["passed"] is True
    assert res["criteria"]["without_best_2_symbols_and_month"]["passed"] is False


def test_spot_era_pays_funding_on_both_sides(tmp_path):
    _write(tmp_path, "p", "2018-12-01", "2020-03-31", 0.01)
    p = st.load(tmp_path, "p")
    a, b = (st.score_era(p, "2019-07-01", "2020-03-31", s, pt.COST_PER_LEG) for s in (False, True))
    pd.testing.assert_frame_equal(a.by_symbol - b.by_symbol, a.weights.abs() * 0.0003, atol=1e-12)
