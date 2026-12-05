"""bt-08 (audit 2026-12-05 H3 / H4 / M10 / M12 / M13): ADR-0011 gate in code.

H3 (MS-03): no code computed the ADR-0011 offline gate, and the free choices in
its wording (PF in R or in $, IS/OOS split fraction, split by entry or close
time, symbol positivity in R or $) flipped the verdict. ``scripts/edge_gate.py``
fixes each choice: PF and symbol positivity in NET R, pooled over symbols, split
by ENTRY time at a pre-registered cut DATE.

H4 / M13 (MS-04 / MS-09): at zero edge the gate as written passes ~5-10 % of
variants, ~40-60 % after 5-10 variants, and trades on one day are not
independent. The gate adds a day-clustered bootstrap lower bound of OOS mean
NET R at one-sided alpha / k (k = variants tried, M10 ledger).

M12 (MS-11): ``result.json`` carries ``mean_net_R``.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from backtest.metrics import aggregate_metrics, net_r
from scripts.edge_gate import (
    EXIT_ERROR,
    EXIT_GO,
    EXIT_NO_GO,
    GateError,
    evaluate,
    load_spec,
    main,
    run_gate,
    variant_count,
)

START = pd.Timestamp("2026-01-01")
END = pd.Timestamp("2026-06-30")          # 180 days
CUT = "2026-05-01"
SYMS = [f"S{i}/USDT" for i in range(10)]


def _trade(sym, opened, r, risk_usd=10.0, direction="LONG"):
    """entry 100, stop 1 away -> size = $ risk; pnl = r * $ risk (NET)."""
    sign = 1.0 if direction == "LONG" else -1.0
    return {"symbol": sym, "direction": direction, "entry": 100.0,
            "sl": 100.0 - sign * 1.0, "exit": 100.0 + sign * r,
            "size": float(risk_usd), "pnl": r * float(risk_usd),
            "sim_opened_at": str(pd.Timestamp(opened))}


def _edge_set(n=300, win_usd=10.0, loss_usd=10.0):
    """+0.5R/trade, PF 2 in R, every symbol positive, spread over 180 days."""
    step = (END - START) / n
    out = []
    for i in range(n):
        r = 2.0 if i % 4 in (0, 3) else -1.0
        out.append(_trade(SYMS[i % 10], START + i * step, r,
                          win_usd if r > 0 else loss_usd))
    return out


def _baseline(n=300):
    step = (END - START) / n
    return [_trade(SYMS[i % 10], START + i * step, -0.3) for i in range(n)]


def _eval(cand, base=None, cut=CUT, k=1, **kw):
    return evaluate(cand, _baseline() if base is None else base, oos_start=cut,
                    k=k, window_days=180, **kw)


# ------------------------------------------------------------- M12 mean_net_R

def test_net_r_is_net_pnl_over_initial_risk():
    t = {"entry": 100.0, "sl": 98.0, "size": 5.0, "pnl": 15.0}
    assert net_r(t) == pytest.approx(1.5)
    assert net_r({**t, "sl": 100.0}) is None   # zero risk: R undefined


def test_aggregate_metrics_reports_mean_net_r():
    trades = [{"entry": 100.0, "sl": 99.0, "size": 2.0, "pnl": 4.0},
              {"entry": 100.0, "sl": 99.0, "size": 1.0, "pnl": -1.0}]
    m = aggregate_metrics(trades, 1000.0, 1003.0, 1003.0)
    assert m["mean_net_R"] == pytest.approx((2.0 - 1.0) / 2)


# ------------------------------------------------------- H3 verdict-flip fixtures

def test_base_fixture_is_go():
    res = _eval(_edge_set())
    assert res["verdict_adr_as_written"] == "GO", res["criteria"]
    assert res["verdict"] == "GO", res["safeguards"]


def test_pf_is_measured_in_r_not_dollars():
    """Losers carry 2.5x the $ risk of winners: PF_R = 2.0 (GO), PF_$ = 0.8
    (a $-based gate says NO-GO). The gate measures R."""
    res = _eval(_edge_set(win_usd=10.0, loss_usd=25.0))
    assert res["criteria"]["oos_pf_r"]["value"] == pytest.approx(2.0)
    assert res["info"]["oos_pf_usd"] < 1.30
    assert res["verdict_adr_as_written"] == "GO"
    assert res["verdict"] == "GO"


def test_symbol_positivity_is_sum_of_r_not_dollars():
    """One symbol is positive in R but negative in $: 6/10 in R (pass),
    5/10 in $ (fail). The gate counts R."""
    trades = _edge_set()
    for i in range(4):                       # 4 symbols negative in R and $
        trades = [dict(t, pnl=-abs(t["pnl"]), exit=99.0)
                  if t["symbol"] == SYMS[i] else t for t in trades]
    s = SYMS[4]
    own = [t for t in trades if t["symbol"] == s]
    tweaked = []
    for j, t in enumerate(own):              # +0.5R mean, but losers are big in $
        r = 2.0 if j % 2 == 0 else -1.0
        tweaked.append(_trade(s, t["sim_opened_at"], r, 10.0 if r > 0 else 30.0))
    trades = [t for t in trades if t["symbol"] != s] + tweaked
    assert sum(t["pnl"] for t in tweaked) < 0 < sum(net_r(t) for t in tweaked)
    res = _eval(trades)
    c = res["criteria"]["symbols_positive_share"]
    assert c["value"] == pytest.approx(0.6)
    assert c["passed"] is True


def _two_cut_fixture():
    """Big winners sit between the 2/3 and the 0.70 point of the window."""
    span = END - START
    c23, c70 = START + span * 2 / 3, START + span * 0.70
    out = []
    for t in _edge_set():
        ts = pd.Timestamp(t["sim_opened_at"])
        if c23 <= ts < c70:
            out.append(_trade(t["symbol"], ts, 3.0))
        elif ts >= c70:
            r = 1.2 if (len(out) % 2 == 0) else -1.0
            out.append(_trade(t["symbol"], ts, r))
        else:
            out.append(t)
    return out, str(c23), str(c70)


def test_cut_is_the_registered_date_and_flips_the_verdict():
    """2/3 vs 0.70 split fraction flips the ADR verdict on this fixture; the
    gate uses exactly the registered cut date, never a fraction."""
    trades, c23, c70 = _two_cut_fixture()
    a = _eval(trades, cut=c23)
    b = _eval(trades, cut=c70)
    assert a["verdict_adr_as_written"] == "GO", a["criteria"]
    assert b["verdict_adr_as_written"] == "NO-GO"
    assert b["criteria"]["oos_pf_r"]["passed"] is False


def test_split_is_by_entry_time():
    """A trade opened before the cut and closed after it is IS."""
    trades = _edge_set()
    straddle = dict(_trade(SYMS[0], "2026-04-30 23:00", 2.0),
                    sim_closed_at="2026-05-02 00:00")
    res = _eval(trades + [straddle])
    base = _eval(trades)
    assert res["info"]["n_is"] == base["info"]["n_is"] + 1
    assert res["info"]["n_oos"] == base["info"]["n_oos"]


def test_beats_baseline_and_n_per_arm():
    res = _eval(_edge_set(), base=_edge_set())       # equal arms: not better
    assert res["criteria"]["beats_baseline_oos_mean_net_r"]["passed"] is False
    res = _eval(_edge_set(), base=[])                # no baseline arm: fail-closed
    assert res["criteria"]["baseline_n_trades"]["passed"] is False
    assert res["verdict"] == "NO-GO"


def test_small_window_symbols_and_n_fail():
    res = evaluate(_edge_set(n=90), _baseline(), oos_start=CUT, k=1, window_days=179)
    for name in ("window_days", "n_trades"):
        assert res["criteria"][name]["passed"] is False
    few = [t for t in _edge_set() if t["symbol"] in SYMS[:9]]
    assert _eval(few)["criteria"]["symbols"]["passed"] is False


def test_zero_risk_trade_is_an_error():
    bad = dict(_trade(SYMS[0], "2026-02-01", 1.0), sl=100.0)
    with pytest.raises(GateError, match="risk"):
        _eval(_edge_set() + [bad])


# -------------------------------------------- H4 / M13 statistical safeguards

def _zero_edge(rng, n=150):
    """E[R] = 0: +2R w.p. 1/3, -1R w.p. 2/3; 10 symbols over 180 days."""
    opened = START + pd.to_timedelta(np.sort(rng.uniform(0, 180, n)), unit="D")
    r = np.where(rng.random(n) < 1 / 3, 2.0, -1.0)
    return [_trade(SYMS[i % 10], opened[i], float(r[i])) for i in range(n)]


def test_zero_edge_family_false_pass_below_5pct_after_k_variants():
    """k = 5 zero-edge variants per family: the gate as written passes at least
    one in many families (audit: 36 % at N = 150); with the day-bootstrap lower
    bound at alpha / k the family-wise false GO rate stays below 5 %."""
    rng = np.random.default_rng(7)
    base = _baseline()
    k, families = 5, 300
    adr_fw = gate_fw = 0
    for _ in range(families):
        adr_any = gate_any = False
        for _ in range(k):
            res = evaluate(_zero_edge(rng), base, oos_start=CUT, k=k,
                           window_days=180, samples=2000)
            adr_any |= res["verdict_adr_as_written"] == "GO"
            gate_any |= res["verdict"] == "GO"
        adr_fw += adr_any
        gate_fw += gate_any
    assert adr_fw / families > 0.15          # the safeguard is needed
    assert gate_fw / families < 0.05


def test_bootstrap_is_clustered_by_entry_day():
    """Ten copies of each trade on the same day carry no new information: the
    clustered lower bound must not tighten, while an i.i.d. bound would."""
    rng = np.random.default_rng(3)
    one = _zero_edge(rng, n=60)
    ten = [dict(t, symbol=SYMS[j]) for t in one for j in range(10)]
    lb_one = _eval(one, k=1)["safeguards"]["oos_day_bootstrap_lb"]["value"]
    lb_ten = _eval(ten, k=1)["safeguards"]["oos_day_bootstrap_lb"]["value"]
    assert lb_ten == pytest.approx(lb_one, abs=0.08)


def test_k_correction_widens_the_bound():
    t = _edge_set()
    lb1 = _eval(t, k=1)["safeguards"]["oos_day_bootstrap_lb"]["value"]
    lb20 = _eval(t, k=20)["safeguards"]["oos_day_bootstrap_lb"]["value"]
    assert lb20 < lb1


# ------------------------------------------------------- M10 ledger + spec + CLI

def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(json.dumps(obj), encoding="utf-8")
    return p


def test_variant_count_takes_the_larger_of_spec_and_ledger(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    rows = [{"family": "F", "variant": f"v{i}"} for i in range(7)]
    rows += [{"family": "F", "variant": "v0"}, {"family": "G", "variant": "x"}]
    ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert variant_count({"family": "F", "variants_tried": 2, "ledger": str(ledger)}) == 7
    assert variant_count({"family": "F", "variants_tried": 9, "ledger": str(ledger)}) == 9


def test_spec_without_registered_cut_is_rejected(tmp_path):
    p = _write(tmp_path, "spec.json", {"family": "F", "variants_tried": 1})
    with pytest.raises(GateError, match="oos_start"):
        load_spec(p)


def _result(trades, commission_pct=0.07):
    return {"commission_pct": commission_pct, "funding_pct_per_8h": 0.01,
            "slippage": {"entry_slip_pct": 0.02}, "trades": trades,
            "provenance": {"window": {"start": str(START), "end": str(END)},
                           "git": {"sha": "abc", "dirty": False}}}


def test_gross_run_is_not_gate_evidence():
    spec = {"family": "F", "oos_start": CUT, "variants_tried": 1}
    with pytest.raises(GateError, match="gross"):
        run_gate(spec, [_result(_edge_set(), 0.0)], [_result(_baseline())])


def test_commission_sensitivity_recomputes_r_at_005_and_007():
    """A run recorded at 0.05 %/leg is re-costed at 0.07: pnl drops by
    0.02 % * size * (entry + exit) per trade and the verdict uses every rate."""
    spec = {"family": "F", "oos_start": CUT, "variants_tried": 1}
    out = run_gate(spec, [_result(_edge_set(), 0.05)], [_result(_baseline(), 0.05)])
    rates = {r["commission_pct"]: r for r in out["by_commission"]}
    assert set(rates) == {0.05, 0.07}
    t = _edge_set()[0]
    extra = 0.02 / 100 * t["size"] * (t["entry"] + t["exit"])
    d = rates[0.05]["info"]["mean_net_r"] - rates[0.07]["info"]["mean_net_r"]
    assert d == pytest.approx(np.mean([0.02 / 100 * x["size"] * (x["entry"] + x["exit"])
                                       / (abs(x["entry"] - x["sl"]) * x["size"])
                                       for x in _edge_set()]))
    assert extra > 0
    assert out["verdict"] == ("GO" if all(r["verdict"] == "GO" for r in rates.values())
                              else "NO-GO")


def test_cli_exit_codes(tmp_path):
    spec = _write(tmp_path, "spec.json",
                  {"family": "F", "oos_start": CUT, "variants_tried": 1})
    cand = [_write(tmp_path, f"c{i}.json",
                   _result([t for t in _edge_set() if t["symbol"] == s]))
            for i, s in enumerate(SYMS)]
    base = _write(tmp_path, "b.json", _result(_baseline()))
    out = tmp_path / "verdict.json"
    args = ["--spec", str(spec), "--baseline", str(base), "--json", str(out),
            "--candidate", *map(str, cand)]
    assert main(args) == EXIT_GO
    v = json.loads(out.read_text(encoding="utf-8"))
    assert v["verdict"] == "GO" and v["k"] == 1
    assert main(["--spec", str(spec), "--baseline", str(base),
                 "--candidate", str(cand[0])]) == EXIT_NO_GO
    assert main(["--spec", str(tmp_path / "missing.json"), "--baseline", str(base),
                 "--candidate", str(cand[0])]) == EXIT_ERROR


def test_windows_must_match_between_arms():
    spec = {"family": "F", "oos_start": CUT, "variants_tried": 1}
    other = _result(_baseline())
    other["provenance"]["window"]["end"] = "2026-07-15"
    out = run_gate(spec, [_result(_edge_set())], [other])
    assert all(r["criteria"]["same_window"]["passed"] is False
               for r in out["by_commission"])
    assert out["verdict"] == "NO-GO"
