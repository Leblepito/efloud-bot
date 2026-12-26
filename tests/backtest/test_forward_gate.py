"""ADR-0011 step 2: one verdict on the first 100 shadow trades (spec 2026-12-26)."""
import hashlib
import json

import pandas as pd
import pytest

from scripts.edge_gate import GateError
from scripts.forward_gate import evaluate_forward, main

COST = {"commission_pct": 0.07, "funding_pct_per_8h": 0.01, "slippage": {"entry_slip_pct": 0.02}}
START = pd.Timestamp("2027-01-01")


def offline(mean=0.4, verdict="GO", family="F"):
    return {"verdict": verdict, "family": family,
            "cost": {"recorded_commission_pct": 0.07, "funding_pct_per_8h": [0.01],
                     "slippage": {"entry_slip_pct": 0.02}},
            "by_commission": [
                {"commission_pct": 0.05, "criteria": {"oos_mean_net_r": {"value": 9.9}}},
                {"commission_pct": 0.07, "criteria": {"oos_mean_net_r": {"value": mean}}}]}


def reg(**kw):
    return {"family": "F", "variant": "v1", "registered_at": "2026-12-30", "start": str(START), **kw}


def trade(i, r=0.2, **kw):
    opened = START + pd.Timedelta(hours=6 * i)
    return {"symbol": "BTC/USDT", "direction": "LONG", "opened_at": str(opened),
            "closed_at": str(opened + pd.Timedelta(hours=1)), "net_r": r, **kw}


def run(trades, off=None, registration=None, cost=COST):
    return evaluate_forward(registration or reg(), off or offline(), {"cost": cost, "trades": trades})


def test_waits_until_100_trades_are_opened_and_closed():
    out = run([trade(i) for i in range(99)])
    assert out["verdict"] == "WAIT" and out["n_closed"] == 99
    assert "mean_net_r" not in out          # no interim result to peek at
    still_open = [trade(i) for i in range(150)]
    still_open[99].update(closed_at=None, net_r=None)
    assert run(still_open)["verdict"] == "WAIT"


def test_passes_at_half_of_the_offline_mean_and_fails_below():
    assert run([trade(i, 0.2) for i in range(100)])["verdict"] == "PASS"
    assert run([trade(i, 0.1999) for i in range(100)])["verdict"] == "FAIL"


def test_later_trades_do_not_change_the_verdict():
    trades = [trade(i, 0.1) for i in range(100)] + [trade(i, 5.0) for i in range(100, 200)]
    out = run(trades)
    assert out["verdict"] == "FAIL" and out["mean_net_r"] == pytest.approx(0.1)


def test_the_sample_is_the_first_100_entries_whatever_the_order_of_the_file():
    trades = [trade(i, 1.0) for i in range(100)] + [trade(i, -9.0) for i in range(100, 120)]
    assert run(trades[::-1])["verdict"] == "PASS"


def test_trades_opened_before_the_start_are_left_out():
    early = [trade(-i, 9.0) for i in range(1, 51)]
    out = run(early + [trade(i) for i in range(60)])
    assert out["verdict"] == "WAIT" and out["n_closed"] == 60


@pytest.mark.parametrize("kw", [
    {"off": offline(verdict="NO-GO")},
    {"off": offline(family="G")},
    {"off": offline(mean=None)},
    {"cost": {**COST, "commission_pct": 0.05}},
    {"cost": {**COST, "slippage": {"entry_slip_pct": 0.0}}},
    {"registration": reg(registered_at="2027-01-02")},      # registered after the start
    {"registration": reg(variant=None)},
])
def test_incomparable_or_unregistered_input_is_an_error(kw):
    with pytest.raises(GateError):
        run([trade(i) for i in range(100)], **kw)


@pytest.mark.parametrize("bad", [
    {"net_r": None}, {"net_r": float("nan")}, {"net_r": "0.2"}, {"opened_at": None},
    {"closed_at": "2026-01-01"},
])
def test_a_broken_trade_is_an_error(bad):
    with pytest.raises(GateError):
        run([trade(0, **bad)] + [trade(i) for i in range(1, 100)])


def test_a_trade_listed_twice_is_an_error():
    with pytest.raises(GateError, match="twice"):
        run([trade(0), *(trade(i) for i in range(100))])


def test_cli_exit_codes_and_pinned_offline_verdict(tmp_path):
    def write(name, obj):
        (tmp_path / name).write_text(json.dumps(obj), encoding="utf-8")
        return str(tmp_path / name)
    verdict = write("offline.json", offline())
    sha = hashlib.sha256((tmp_path / "offline.json").read_bytes()).hexdigest()
    registration = write("reg.yaml", reg(offline_verdict=verdict, offline_verdict_sha256=sha))

    def cli(trades):
        return main(["--registration", registration,
                     "--trades", write("t.json", {"cost": COST, "trades": trades})])
    assert cli([trade(i) for i in range(100)]) == 0
    assert cli([trade(i, -1.0) for i in range(100)]) == 1
    assert cli([]) == 2
    assert cli([trade(0, net_r=None)]) == 3
    write("offline.json", offline(mean=0.01))       # changed after the registration
    assert cli([trade(i) for i in range(100)]) == 3
