"""Order-free forward record of the combined portfolio (docs/runbooks/portfolio-shadow.md)."""
import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts import portfolio_shadow as sh

DAY = 86_400_000


class FakeBinance:
    """Public endpoints over synthetic prices; ``today`` is still an open bar."""

    def __init__(self, days=300, coins=30):
        self.index = pd.date_range("2026-01-01", periods=days, freq="D")
        rng = np.random.default_rng(1)
        names = ["BTCUSDT", *[f"C{i:02d}USDT" for i in range(coins)], "NEWUSDT"]
        self.close = pd.DataFrame(100 * np.exp(rng.normal(0, 0.03, (days, len(names))).cumsum(0)), self.index, names)
        self.taker = pd.DataFrame(rng.uniform(300, 700, self.close.shape), self.index, names)
        self.listed = {"NEWUSDT": pd.Timestamp("2026-07-25")}
        self.hidden, self.calls = {}, []

    def __call__(self, path, **q):
        self.calls.append((path, q))
        if path == "exchangeInfo":
            row = lambda s, **k: {"symbol": s, "contractType": "PERPETUAL", "quoteAsset": "USDT",
                                  "status": "TRADING", "underlyingType": "COIN"} | k
            return {"symbols": [*map(row, self.close), row("TSLAUSDT", contractType="TRADIFI_PERPETUAL"),
                                row("BTCDOMUSDT", underlyingType="INDEX"), row("OLDUSDT", status="SETTLING")]}
        s, start, end = q["symbol"], pd.Timestamp(q["startTime"], unit="ms"), pd.Timestamp(q["endTime"], unit="ms")
        if path == "fundingRate":
            return [{"fundingTime": int(d.value // 10**6) + h * DAY // 3 + 5, "fundingRate": "0.0001"}
                    for d in pd.date_range(start, end, freq="D") for h in range(3)]
        out = []
        for d in self.index[(self.index >= start) & (self.index <= end)]:
            if d < self.listed.get(s, d) or self.hidden.get(s) == d:
                continue
            c = self.close.at[d, s]
            t = int(d.value // 10**6)
            out.append([t, str(c * .99), str(c * 1.02), str(c * .97), str(c), "1", t + DAY - 1, "1000", 9, "1",
                        str(self.taker.at[d, s]), "0"])
        return out


def test_only_crypto_perpetuals_that_trade_are_used():
    api = FakeBinance()
    names = sh.symbols(api)
    assert "NEWUSDT" in names and not {"TSLAUSDT", "BTCDOMUSDT", "OLDUSDT"} & set(names)


def test_first_run_stores_closed_days_only_and_scores_nothing(tmp_path):
    f = tmp_path / "panel.parquet"
    assert sh.update(f, FakeBinance(), today="2026-07-20") == sh.HISTORY
    m = sh.load(f)
    assert str(m["close"].index[-1].date()) == "2026-07-19"
    assert sh.report(m)["P1"]["days"] == 0


def test_missed_days_are_filled_and_a_second_run_changes_nothing(tmp_path):
    f, api = tmp_path / "panel.parquet", FakeBinance()
    sh.update(f, api, today="2026-07-20")
    assert sh.update(f, api, today="2026-09-01") == 43
    before = f.read_bytes()
    assert sh.update(f, api, today="2026-09-01") == 0 and f.read_bytes() == before


def test_daily_runs_and_one_late_run_give_the_same_result(tmp_path):
    api = FakeBinance()
    a, b = tmp_path / "a.parquet", tmp_path / "b.parquet"
    for day in pd.date_range("2026-07-20", "2026-09-05"):
        sh.update(a, api, today=str(day.date()))
    sh.update(b, api, today="2026-07-20")
    sh.update(b, api, today="2026-09-05")
    one, two = sh.report(sh.load(a)), sh.report(sh.load(b))
    assert one["P1"]["total"] == pytest.approx(two["P1"]["total"]) and one["P1"]["total"] != 0
    assert one["P1"]["days"] == 47


def test_new_coin_is_shorted_but_coins_listed_before_the_start_are_not(tmp_path):
    f, api = tmp_path / "p.parquet", FakeBinance()
    api.listed["C05USDT"] = pd.Timestamp("2026-07-10")
    sh.update(f, api, today="2026-07-20")
    sh.update(f, api, today="2026-08-01")
    n1 = sh.parts(sh.load(f))["N1"].by_symbol
    assert (n1["NEWUSDT"] != 0).any() and (n1["C05USDT"] == 0).all()


def test_a_hole_in_the_data_stops_the_run_and_keeps_the_file(tmp_path):
    f, api = tmp_path / "p.parquet", FakeBinance()
    sh.update(f, api, today="2026-07-20")
    before = f.read_bytes()
    api.hidden["C03USDT"] = pd.Timestamp("2026-07-21")
    with pytest.raises(RuntimeError, match="C03USDT"):
        sh.update(f, api, today="2026-07-23")
    assert f.read_bytes() == before


def test_funding_is_the_sum_of_the_day_and_only_asked_for_held_coins(tmp_path):
    f, api = tmp_path / "p.parquet", FakeBinance()
    sh.update(f, api, today="2026-07-20")
    api.calls.clear()
    sh.update(f, api, today="2026-08-10")
    asked = {q["symbol"] for p, q in api.calls if p == "fundingRate"}
    fund = sh.load(f)["funding"].loc["2026-07-20":]
    assert asked < set(api.close)
    assert fund[sorted(asked)].stack().dropna().unique() == pytest.approx([0.0003])


def test_an_old_trading_halt_does_not_block_the_first_run(tmp_path):
    f, api = tmp_path / "p.parquet", FakeBinance()
    api.hidden["C03USDT"] = pd.Timestamp("2026-05-01")
    assert sh.update(f, api, today="2026-07-20") == sh.HISTORY
    api.hidden["C03USDT"] = pd.Timestamp("2026-07-19")
    with pytest.raises(RuntimeError, match="C03USDT"):
        sh.update(tmp_path / "q.parquet", api, today="2026-07-20")


def test_script_cannot_trade():
    src = Path(sh.__file__).read_text(encoding="utf-8")
    roots = {(n.module if isinstance(n, ast.ImportFrom) else a.name).split(".")[0]
             for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.Import, ast.ImportFrom))
             for a in n.names}
    assert not roots & {"engine", "exchange", "ccxt", "binance", "requests"}
    assert "environ" not in src and "/order" not in src and "apiKey" not in src
