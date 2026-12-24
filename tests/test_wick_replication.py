"""Frozen wick recipe replication: costs, verdict and window (no network)."""
from types import SimpleNamespace as NS

import pytest

from tools import wick_replication as wr

DAY = 86_400_000
T0 = wr.ms("2021-02-01")


def trade(r=1.0, legs=((1.0, "maker"),), why="TP2", week=0, symbol="A", hours=0, entry=100.0, sl=98.0):
    t = T0 + week * 7 * DAY
    return NS(symbol=symbol, r=r, legs=legs, why=why, entry=entry, sl=sl, open_t=t, close_t=t + hours * 3_600_000)


def test_target_exit_pays_two_commissions_and_exit_slip():
    # 0.07 + 0.07 + 0.05 = 0.19 % of price, risk 2 %
    assert wr.cost_r(trade()) == pytest.approx(0.0019 / 0.02)


def test_stop_leg_pays_stop_slip():
    assert wr.cost_r(trade(legs=((0.5, "maker"), (0.5, "taker")), why="BE")) == pytest.approx(
        (0.0014 + 0.5 * 0.0005 + 0.5 * 0.0010) / 0.02)


def test_timed_exit_is_not_a_stop():
    assert wr.cost_r(trade(legs=((1.0, "taker"),), why="MAX_HOLD")) == pytest.approx(0.0019 / 0.02)


def test_funding_is_charged_per_8h_stamp():
    # held 00:00 -> 17:00 crosses 08:00 and 16:00
    assert wr.cost_r(trade(hours=17)) - wr.cost_r(trade()) == pytest.approx(2 * 0.0001 / 0.02)


def many(r, n=80):
    return [trade(r=r + (0.2 if i % 2 else -0.2), week=i, symbol="ABCDE"[i % 5]) for i in range(n)]


def test_clear_edge_passes_and_loss_fails():
    assert wr.verdict(many(0.5))["verdict"] == "PASS"
    assert wr.verdict(many(-0.1))["verdict"] == "FAIL"


def test_positive_but_noisy_is_weak():
    noisy = [trade(r=(3.0 if i % 4 == 0 else -0.8), week=i, symbol="ABCDE"[i % 5]) for i in range(80)]
    assert wr.verdict(noisy)["verdict"] == "WEAK"


def test_gain_from_two_symbols_is_not_a_pass():
    t = [trade(r=3.0 if i % 5 < 2 else -0.2, week=i, symbol="ABCDE"[i % 5]) for i in range(100)]
    out = wr.verdict(t)
    assert out["mean_net_r"] > 0 and out["lb95"] > 0 and out["verdict"] == "WEAK"


def test_few_trades_cannot_pass():
    assert wr.verdict(many(0.5, n=40))["verdict"] == "WEAK"


def test_no_trades_fails():
    assert wr.verdict([])["verdict"] == "FAIL"


def test_only_trades_opened_in_the_window_are_scored():
    lo, hi = wr.WINDOW
    ts = [NS(open_t=x) for x in (lo - 1, lo, hi - 1, hi)]
    assert [t.open_t for t in wr.in_window(ts, wr.WINDOW)] == [lo, hi - 1]


def test_existing_result_is_never_overwritten(tmp_path):
    out = tmp_path / "r.json"
    out.write_text("{}")
    assert wr.main(["run", "--cache", str(tmp_path), "--u2algo", str(tmp_path), "--out", str(out)]) == 3
    assert out.read_text() == "{}"


def test_months_before_listing_are_cached_empty_but_a_gap_stops(tmp_path, monkeypatch):
    def archive_with(months):
        def read_zip(key):
            m = key[-11:-4]
            return wr.pd.DataFrame([[wr.ms(m + "-01"), 1, 1, 1, 1, 1]]) if m in months else None
        return read_zip
    monkeypatch.setattr(wr.archive, "read_zip", archive_with({"2020-09", "2020-10"}))
    wr.fetch_series("A", "1d", ["2020-08", "2020-09", "2020-10"], tmp_path)
    assert [len(wr.pd.read_parquet(tmp_path / f"A/1d/2020-{m}.parquet")) for m in ("08", "09", "10")] == [0, 1, 1]
    monkeypatch.setattr(wr.archive, "read_zip", archive_with({"2020-08", "2020-10"}))
    with pytest.raises(ValueError, match="2020-09"):
        wr.fetch_series("B", "1d", ["2020-08", "2020-09", "2020-10"], tmp_path)
