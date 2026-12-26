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
    format_report,
    load_spec,
    main,
    run_gate,
    variant_count,
)

START = pd.Timestamp("2026-01-01")
END = pd.Timestamp("2026-06-30")          # 180 days
CUT = "2026-05-01"
SYMS = [f"S{i}/USDT" for i in range(10)]
SPEC = {"family": "F", "oos_start": CUT, "variants_tried": 1}   # regime_prices: see btc_prices


def _write_prices(path, close, start="2025-11-01"):
    """BTC daily close CSV; ``close`` maps a day number to a price."""
    days = pd.date_range(start, "2026-08-01")
    pd.DataFrame({"date": days.strftime("%Y-%m-%d"),
                  "close": [close(i) for i in range(len(days))]}).to_csv(path, index=False)
    return str(path)


@pytest.fixture(autouse=True, scope="module")
def btc_prices(tmp_path_factory):
    """Prices that rise and fall by 30 % every 120 days: many up and down days."""
    SPEC["regime_prices"] = _write_prices(
        tmp_path_factory.mktemp("btc") / "btc.csv",
        lambda i: 100 * (1 + 0.3 * np.sin(2 * np.pi * i / 120)))




def _trade(sym, opened, r, risk_usd=10.0, direction="LONG"):
    """entry 100, stop 1 away -> size = $ risk; pnl = r * $ risk (NET)."""
    sign = 1.0 if direction == "LONG" else -1.0
    return {"symbol": sym, "direction": direction, "entry": 100.0,
            "sl": 100.0 - sign * 1.0, "exit": 100.0 + sign * r,
            "size": float(risk_usd), "pnl": r * float(risk_usd),
            "sim_opened_at": str(pd.Timestamp(opened))}


def _edge_set(n=300, win_usd=10.0, loss_usd=10.0):
    """+0.5R/trade, PF 2 in R, every symbol positive, half LONG, spread over 180 days."""
    step = (END - START) / n
    out = []
    for i in range(n):
        r = 2.0 if i % 4 in (0, 3) else -1.0
        out.append(_trade(SYMS[i % 10], START + i * step, r,
                          win_usd if r > 0 else loss_usd,
                          direction="SHORT" if i % 2 else "LONG"))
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
    spec = dict(SPEC)
    with pytest.raises(GateError, match="gross"):
        run_gate(spec, [_result(_edge_set(), 0.0)], [_result(_baseline())])


def test_commission_sensitivity_recomputes_r_at_005_and_007():
    """A run recorded at 0.05 %/leg is re-costed at 0.07: pnl drops by
    0.02 % * size * (entry + exit) per trade and the verdict uses every rate."""
    spec = dict(SPEC)
    out = run_gate(spec, [_result(_edge_set(), 0.05)], [_result(_baseline(), 0.05)])
    rates = {r["commission_pct"]: r for r in out["by_commission"]}
    assert set(rates) == {0.05, 0.07}
    d = rates[0.05]["info"]["mean_net_r"] - rates[0.07]["info"]["mean_net_r"]
    assert d == pytest.approx(np.mean([0.02 / 100 * x["size"] * (x["entry"] + x["exit"])
                                       / (abs(x["entry"] - x["sl"]) * x["size"])
                                       for x in _edge_set()]))
    assert d > 0
    assert [rates[p]["verdict"] for p in (0.05, 0.07)] == ["GO", "GO"]
    assert out["verdict"] == "GO"


def test_cli_exit_codes(tmp_path):
    spec = _write(tmp_path, "spec.json",
                  dict(SPEC))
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
    spec = dict(SPEC)
    other = _result(_baseline())
    other["provenance"]["window"]["end"] = "2026-07-15"
    out = run_gate(spec, [_result(_edge_set())], [other])
    assert all(r["criteria"]["same_window"]["passed"] is False
               for r in out["by_commission"])
    assert out["verdict"] == "NO-GO"


# ------------------------------------- review: cost comparability + double count

def _split_by_symbol(trades, **kw):
    return [_result([t for t in trades if t["symbol"] == s], **kw) for s in SYMS]


@pytest.mark.parametrize("funding", [0.0, None, "missing"])
def test_run_without_funding_is_not_gate_evidence(funding):
    """Probe: funding_pct_per_8h = 0.0 in the candidate returned GO."""
    cand = _result(_edge_set())
    if funding == "missing":
        del cand["funding_pct_per_8h"]
    else:
        cand["funding_pct_per_8h"] = funding
    with pytest.raises(GateError, match="funding"):
        run_gate(SPEC, [cand], [_result(_baseline())])


def test_funding_must_match_across_all_results():
    base = _result(_baseline())
    base["funding_pct_per_8h"] = 0.02
    with pytest.raises(GateError, match="funding"):
        run_gate(SPEC, [_result(_edge_set())], [base])


def test_slippage_must_match_between_arms():
    """Probe: a baseline run at another slippage than the candidate returned GO."""
    base = _result(_baseline())
    base["slippage"] = {"entry_slip_pct": 0.0}
    with pytest.raises(GateError, match="slippage"):
        run_gate(SPEC, [_result(_edge_set())], [base])


def test_slippage_must_match_within_an_arm():
    cand = _split_by_symbol(_edge_set())
    cand[3]["slippage"] = {"entry_slip_pct": 0.05}
    with pytest.raises(GateError, match="slippage"):
        run_gate(SPEC, cand, [_result(_baseline())])


def test_same_result_twice_in_an_arm_is_rejected():
    """Probe: one 60-trade file passed twice as --candidate gave n_trades = 120,
    passed n >= 100 and printed 'ADR as written: GO'."""
    one = _result(_edge_set(n=60))
    with pytest.raises(GateError, match="more than one result file"):
        run_gate(SPEC, [one, one], [_result(_baseline())])


def test_symbol_in_two_baseline_files_is_rejected():
    base = _result(_baseline())
    with pytest.raises(GateError, match="more than one result file"):
        run_gate(SPEC, [_result(_edge_set())], [base, base])


def test_same_symbol_in_both_arms_is_allowed():
    out = run_gate(SPEC, _split_by_symbol(_edge_set()), [_result(_baseline())])
    assert out["verdict"] == "GO"


# ------------------------------------------- review: input errors exit 3, not 1

def test_tz_aware_cut_is_naive_utc():
    """Probe: oos_start '2026-05-01T00:00:00Z' raised TypeError (exit 1)."""
    aware = run_gate({**SPEC, "oos_start": "2026-05-01T00:00:00Z"},
                     [_result(_edge_set())], [_result(_baseline())])
    naive = run_gate(SPEC, [_result(_edge_set())], [_result(_baseline())])
    assert aware["oos_start"] == naive["oos_start"] == "2026-05-01 00:00:00"
    assert aware["by_commission"][0]["info"] == naive["by_commission"][0]["info"]
    shifted = run_gate({**SPEC, "oos_start": "2026-05-01T03:00:00+03:00"},
                       [_result(_edge_set())], [_result(_baseline())])
    assert shifted["oos_start"] == "2026-05-01 00:00:00"


def test_cli_tz_aware_cut_does_not_exit_no_go(tmp_path):
    spec = _write(tmp_path, "spec.json", {**SPEC, "oos_start": "2026-05-01T00:00:00Z"})
    cand = [_write(tmp_path, f"c{i}.json", r)
            for i, r in enumerate(_split_by_symbol(_edge_set()))]
    base = _write(tmp_path, "b.json", _result(_baseline()))
    assert main(["--spec", str(spec), "--baseline", str(base),
                 "--candidate", *map(str, cand)]) == EXIT_GO


@pytest.mark.parametrize("opened", [None, "missing"])
def test_trade_without_entry_time_is_an_error(opened):
    """Probe: a trade with no sim_opened_at counted in n_trades and the symbol
    sums but in neither IS nor OOS (n = 300, n_is + n_oos = 299)."""
    bad = _trade(SYMS[0], "2026-02-01", 1.0)
    if opened == "missing":
        del bad["sim_opened_at"]
    else:
        bad["sim_opened_at"] = opened
    with pytest.raises(GateError, match="sim_opened_at"):
        _eval(_edge_set() + [bad])


def test_cli_missing_entry_time_exits_3(tmp_path):
    spec = _write(tmp_path, "spec.json", SPEC)
    trades = _edge_set()
    trades[0] = dict(trades[0], sim_opened_at=None)
    cand = _write(tmp_path, "c.json", _result(trades))
    base = _write(tmp_path, "b.json", _result(_baseline()))
    assert main(["--spec", str(spec), "--baseline", str(base),
                 "--candidate", str(cand)]) == EXIT_ERROR


def test_report_shows_dirty_tree():
    cand = _result(_edge_set())
    cand["provenance"]["git"]["dirty"] = True
    out = run_gate(SPEC, [cand], [_result(_baseline())])
    assert out["git_sha"] == ["abc", "abc+dirty"]


# ------------ overfit safeguards ported from u2Algo-Trade (spec 2026-12-24) ------------
# Its two holdout openings refuted two "champions" that had passed search and
# validation (-0.50R, -0.85R), so these checks only ever make the gate stricter.

def _shift(trades, delta):
    """Same trades, every NET R moved by ``delta`` (risk is $10 per trade)."""
    return [dict(t, pnl=t["pnl"] + delta * 10.0) for t in trades]


def _safe(res, name):
    return res["safeguards"][name]


def test_paired_bootstrap_cancels_trades_both_arms_share():
    """The candidate is the baseline plus exactly 0.1R on every trade. Shared noise
    cancels when both arms are scored on the same weeks, so the bound is 0.1R."""
    base = _edge_set()
    got = _safe(_eval(_shift(base, 0.1), base=base), "oos_paired_baseline_lb")
    assert got["value"] == pytest.approx(0.1)
    assert got["passed"] is True


def test_better_mean_from_one_lucky_week_does_not_beat_baseline():
    """The OOS mean is higher (ADR criterion passes) but one week carries it all."""
    base = _edge_set()
    lucky = [dict(t, pnl=t["pnl"] + 30.0)
             if "2026-05-11" <= t["sim_opened_at"][:10] <= "2026-05-17" else dict(t, pnl=t["pnl"] - 0.5)
             for t in base]
    res = _eval(lucky, base=base)
    assert res["criteria"]["beats_baseline_oos_mean_net_r"]["passed"] is True
    assert _safe(res, "oos_paired_baseline_lb")["passed"] is False
    assert res["verdict"] == "NO-GO"


def test_paired_bound_fails_closed_without_oos_trades_in_an_arm():
    before_cut = [t for t in _baseline() if t["sim_opened_at"] < CUT]
    got = _safe(_eval(_edge_set(), base=before_cut), "oos_paired_baseline_lb")
    assert got["value"] is None and got["passed"] is False


def _without_is_losers(trades, n):
    losers = [i for i, t in enumerate(trades) if t["pnl"] < 0 and t["sim_opened_at"] < CUT]
    drop = set(losers[:n])
    return [t for i, t in enumerate(trades) if i not in drop]


@pytest.mark.parametrize("removed, passed", [(0, True), (1, False), (29, False), (30, True)])
def test_small_subset_cut_of_the_baseline_is_not_promoted(removed, passed):
    """Dropping a few in-sample losers looks like an edge by construction."""
    base = _edge_set()
    cand = _shift(_without_is_losers(base, removed), 0.1)
    assert _safe(_eval(cand, base=base), "not_small_subset_cut")["passed"] is passed


def test_new_setup_family_is_not_a_subset_cut():
    base = [dict(t, sim_opened_at=str(pd.Timestamp(t["sim_opened_at"]) + pd.Timedelta("1min")))
            for t in _edge_set(n=20)]                 # removes < 30, but adds hundreds
    assert _safe(_eval(_edge_set(), base=base), "not_small_subset_cut")["passed"] is True


def test_oos_months_are_reported():
    """Walk-forward style read-out: a mean carried by one month is visible."""
    trades = [t for t in _edge_set() if t["sim_opened_at"] < CUT]
    trades += [_trade(SYMS[0], "2026-05-03", 2.0), _trade(SYMS[1], "2026-05-20", -1.0),
               _trade(SYMS[2], "2026-06-02", 1.5)]
    assert _eval(trades)["info"]["oos_by_month"] == {
        "2026-05": {"n": 2, "mean_net_r": pytest.approx(0.5)},
        "2026-06": {"n": 1, "mean_net_r": pytest.approx(1.5)}}


def _holdout_spec(tmp_path, rows, **kw):
    p = tmp_path / "holdout.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return {**SPEC, "holdout_start": "2026-05-01", "holdout_ledger": str(p), **kw}


def _opening(family, start="2026-05-01"):
    return {"family": family, "holdout_start": start, "opened_at": "2026-07-01", "reason": "gate"}


def _gate(spec):
    return run_gate(spec, [_result(_edge_set())], [_result(_baseline())])


def test_reading_a_holdout_that_was_not_opened_is_an_error(tmp_path):
    with pytest.raises(GateError, match="holdout"):
        _gate(_holdout_spec(tmp_path, [_opening("OTHER")]))


def test_holdout_start_needs_a_ledger():
    with pytest.raises(GateError, match="holdout_ledger"):
        _gate({**SPEC, "holdout_start": "2026-05-01"})


def test_window_that_ends_before_the_holdout_needs_no_opening(tmp_path):
    out = _gate(_holdout_spec(tmp_path, [], holdout_start="2026-06-30"))
    assert out["holdout_openings"] == 0 and out["k"] == 1


def test_every_family_that_opened_the_holdout_counts_in_k(tmp_path):
    """Three families read the same holdout: each verdict on it is one of three tries.
    A repeated row is not a new try and another holdout does not count."""
    rows = [_opening("A"), _opening("B"), _opening("F"), _opening("F"),
            _opening("C", start="2025-01-01")]
    out = _gate(_holdout_spec(tmp_path, rows))
    assert out["holdout_openings"] == 3 and out["k"] == 3
    assert _gate(_holdout_spec(tmp_path, rows, variants_tried=5))["k"] == 5


# --- review of the safeguards: crash, invalid JSON and rules no test pinned ---

def test_candidate_without_trades_is_a_no_go_not_a_crash():
    """A crash writes no --json, so an older GO file would stay in place."""
    res = _eval([])
    assert res["verdict"] == "NO-GO"
    assert res["info"]["oos_by_month"] == {}


def _one_week(trades):
    return [t for t in trades if t["sim_opened_at"] < CUT
            or "2026-05-11" <= t["sim_opened_at"][:10] <= "2026-05-17"]


@pytest.mark.parametrize("cand", [_edge_set(), _one_week(_edge_set())],
                         ids=["baseline_in_one_week", "both_arms_in_one_week"])
def test_paired_bound_is_undefined_when_an_arm_sits_in_one_week(cand):
    """Draws without that week cannot be scored, and a single week has no spread to
    resample: no bound, no pass, and no -Infinity in the JSON report."""
    res = _eval(cand, base=_one_week(_baseline()))
    got = _safe(res, "oos_paired_baseline_lb")
    assert got["value"] is None and got["passed"] is False
    json.dumps(res["safeguards"], allow_nan=False)


def test_paired_bound_is_corrected_for_the_number_of_variants():
    one, ten = (_safe(_eval(_edge_set(), k=k), "oos_paired_baseline_lb")["value"] for k in (1, 10))
    assert ten < one


@pytest.mark.parametrize("new, passed", [(10, False), (11, True)])
def test_subset_cut_tolerates_five_percent_new_trades(new, passed):
    """200 IS trades, 10 removed: 10 new of 200 is still a cut, 11 of 201 is not."""
    base = _edge_set()
    added = [_trade("NEW/USDT", START + pd.Timedelta(hours=i), 1.0) for i in range(new)]
    cand = _without_is_losers(base, 10) + added
    assert _safe(_eval(cand, base=base), "not_small_subset_cut")["passed"] is passed


@pytest.mark.parametrize("change", [{"symbol": "X/USDT"}, {"direction": "SHORT"}])
def test_subset_cut_matches_symbol_and_direction_not_only_time(change):
    base = _edge_set()
    cand = [dict(t, **change) for t in _without_is_losers(base, 5)]
    assert _safe(_eval(cand, base=base), "not_small_subset_cut")["passed"] is True


def test_baseline_window_that_reads_an_unopened_holdout_is_an_error(tmp_path):
    early = _result(_edge_set())
    early["provenance"]["window"]["end"] = "2026-04-30"
    with pytest.raises(GateError, match="holdout"):
        run_gate(_holdout_spec(tmp_path, []), [early], [_result(_baseline())])


# ----------------------------------------- both directions (M13)

def _with_shorts(n_short):
    """The GO fixture with only its first n_short SHORT trades kept short."""
    left, out = n_short, []
    for t in _edge_set():
        short = t["direction"] == "SHORT" and left > 0
        left -= short
        move = t["exit"] - t["entry"]
        r = -move if t["direction"] == "SHORT" else move
        out.append(_trade(t["symbol"], t["sim_opened_at"], r,
                          direction="SHORT" if short else "LONG"))
    return out


@pytest.mark.parametrize("n_short, verdict", [(0, "NO-GO"), (29, "NO-GO"), (30, "GO")])
def test_go_needs_30_trades_in_each_direction(n_short, verdict):
    out = _eval(_with_shorts(n_short))
    assert out["verdict"] == verdict
    assert out["verdict_adr_as_written"] == "GO"
    assert out["safeguards"]["n_trades_per_direction"]["passed"] is (verdict == "GO")
    assert out["safeguards"]["n_trades_per_direction"]["value"] == n_short


# ----------------------------------------- concentration (report only, no verdict)

def _one_per(sym, month, r):
    return _trade(sym, f"2026-{month:02d}-10", r)


def test_concentration_shows_the_mean_without_the_best_symbols_and_month():
    # OOS: A +8 R, B +4 R, C -1 R, D -1 R; June holds A, so it is the best month.
    trades = [_one_per("A", 6, 8.0), _one_per("B", 7, 4.0),
              _one_per("C", 7, -1.0), _one_per("D", 7, -1.0)]
    info = _eval(trades, cut="2026-06-01")["info"]["oos_concentration"]
    assert info["without_top2_symbols"] == pytest.approx(-1.0)
    assert info["without_best_month"] == pytest.approx(2 / 3)


def test_concentration_has_no_mean_when_nothing_is_left():
    info = _eval([_one_per("A", 6, 1.0)], cut="2026-06-01")["info"]["oos_concentration"]
    assert info == {"without_top2_symbols": None, "without_best_month": None}
    empty = _eval([_one_per("A", 6, 1.0)], cut="2026-07-01")["info"]["oos_concentration"]
    assert empty == {"without_top2_symbols": None, "without_best_month": None}


def test_concentration_is_printed_and_does_not_change_the_verdict():
    out = run_gate(dict(SPEC),
                   [_result(_edge_set())], [_result(_baseline())])
    assert out["verdict"] == "GO"
    assert "without top 2 symbols" in format_report(out)


# ----------------------------------------- market phase (spec 2026-12-26)

def _phase_gate(tmp_path, close, **kw):
    path = _write_prices(tmp_path / "p.csv", close, **kw)
    return run_gate({**SPEC, "regime_prices": path}, [_result(_edge_set())], [_result(_baseline())])


def _down_days(n):
    """Flat market, one steady rise and then n days that are more than 5 % below their
    close 30 days before."""
    first = (START - pd.Timestamp("2025-11-01")).days      # day number of the window start
    def close(i):
        if i < first:
            return 100.0
        if i < first + 60:
            return 110.0                                    # 30 up days, then flat
        return 100.0 if i < first + 60 + n else 110.0       # n down days (n <= 30)
    return close


@pytest.mark.parametrize("n, verdict", [(29, "NO-GO"), (30, "GO")])
def test_window_needs_30_up_and_30_down_days(tmp_path, n, verdict):
    out = _phase_gate(tmp_path, _down_days(n))
    assert out["market_phase"]["down_days"] == n
    assert out["market_phase"]["up_days"] >= 30
    assert out["verdict"] == verdict
    assert out["verdict_adr_as_written"] == "GO"


def test_a_change_of_exactly_5_percent_is_flat(tmp_path):
    out = _phase_gate(tmp_path, lambda i: 100.0 if i < 100 else 105.0)
    assert out["market_phase"]["up_days"] == 0


def test_report_splits_the_trades_by_phase_without_a_verdict(tmp_path):
    out = run_gate(dict(SPEC), [_result(_edge_set())], [_result(_baseline())])
    by_phase = out["market_phase"]["by_phase"]
    assert set(by_phase) <= {"up", "down", "flat"}
    assert sum(p["n"] for p in by_phase.values()) == 300
    text = format_report(out)
    assert "market_phase" in text and out["market_phase"]["prices_sha256"][:12] in text


def test_spec_needs_the_price_file():
    with pytest.raises(GateError, match="regime_prices"):
        run_gate({k: v for k, v in SPEC.items() if k != "regime_prices"},
                 [_result(_edge_set())], [_result(_baseline())])


def test_prices_must_cover_the_window_and_30_days_before(tmp_path):
    with pytest.raises(GateError, match="missing"):
        _phase_gate(tmp_path, lambda i: 100.0, start="2025-12-03")
    _phase_gate(tmp_path, lambda i: 100.0, start="2025-12-02")      # exactly enough


@pytest.mark.parametrize("bad", ["gap", "duplicate", "zero", "text"])
def test_unusable_prices_are_an_input_error(tmp_path, bad):
    path = tmp_path / "p.csv"
    _write_prices(path, lambda i: 100.0)
    lines = path.read_text().splitlines()
    k = next(i for i, line in enumerate(lines) if line.startswith("2026-03-01"))
    if bad == "gap":
        del lines[k]
    elif bad == "duplicate":
        lines.insert(k, lines[k])
    else:
        lines[k] = "2026-03-01," + ("0" if bad == "zero" else "x")
    path.write_text("\n".join(lines))
    with pytest.raises(GateError):
        run_gate({**SPEC, "regime_prices": str(path)}, [_result(_edge_set())], [_result(_baseline())])
