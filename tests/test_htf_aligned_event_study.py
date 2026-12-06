"""1h entry / 4h bias aligned break -> OB retest -> FVG target event study (pre-registered spec
docs/research/2026-12-06-htf-aligned-ob-fvg-spec.md; shared rules from the closed family's spec
docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md, implemented in
tools/choch_ob_event_study.py and reused here)."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.smc_v2 import luxalgo as lx
from tools import choch_ob_event_study as es
from tools import htf_aligned_event_study as hs

H1 = 3_600_000
H4 = 4 * H1
DAY = 86_400_000
REPO = Path(__file__).resolve().parent.parent
CFG = {"backtest": {"commission_pct": 0.07, "funding_pct_per_8h": 0.01,
                    "entry_slip_pct": 0.02, "sl_slip_pct": 0.10, "exit_slip_pct": 0.05}}
SYMS = [f"S{i}" for i in range(10)]


def bars(rows, tf_ms=H1, t0=0):
    a = np.array(rows, dtype=float)
    return es.Bars(o=a[:, 0], h=a[:, 1], l=a[:, 2], c=a[:, 3],
                   open_ms=t0 + np.arange(len(a), dtype=np.int64) * tf_ms, tf_ms=tf_ms)


def flat(n, px=102.0, rng=0.2):
    return [(px, px + rng, px - rng, px)] * n


def brk(kind, direction, idx, ob=None, internal=False):
    return lx.LuxBreak(kind, direction, 1.0, 0, idx, "", internal, ob)


def obk(top, bot, idx, bias="BULL"):
    return lx.LuxOrderBlock(top, bot, idx, "", bias, False, idx + 5)


# ---- spec §0 / §1 / §2 constants --------------------------------------------

def test_family_constants_pin_the_preregistration():
    assert hs.FAMILY == "htf-aligned-ob-fvg_1h-4h_10sym_IS-2023-09-01_2025-05-14"
    assert (REPO / hs.SPEC_PATH).is_file() and (REPO / hs.SHARED_SPEC_PATH).is_file()
    assert (hs.ENTRY_TF, hs.BIAS_TF) == ("1h", "4h")
    assert (hs.ENTRY_TF_MS, hs.BIAS_TF_MS) == (H1, H4)
    assert hs.VARIANTS == ("E1", "E2", "E3") and hs.VARIANTS_K == 3
    assert hs.VARIANT_KINDS == {"E1": ("CHoCH",), "E2": ("CHoCH", "BOS"),
                                "E3": ("CHoCH", "BOS")}
    assert hs.MIN_TRADES == 100 and hs.MAX_COST_R == 0.15
    assert hs.BOOTSTRAP_LEVEL == pytest.approx(0.05 / 3)
    assert hs.HOLDOUT_START == "2026-06-08"
    assert (hs.IS_START, hs.IS_END) == ("2023-09-01", "2025-05-14")


def test_shared_bar_counts_are_entry_tf_bars():
    """Spec §1.1: ATR14 and every bar count are 1h bars (same numbers as the 15m family)."""
    assert (es.ATR_LEN, es.FILL_WINDOW_BARS, es.TIMEOUT_BARS, es.CONTROL_LOOKBACK_BARS) == \
        (14, 48, 192, 672)
    assert (es.MIN_RR, es.SL_BUFFER, es.MIN_GROSS_MEAN_R, es.MIN_POSITIVE_SYMBOLS) == \
        (1.8, 0.002, 0.25, 6)


def test_docstring_usage_uses_generic_paths():
    doc = hs.__doc__
    assert "--cache-dir cache/ohlcv" in doc and "--out out/" in doc
    assert "--start 2023-09-01 --end 2025-05-14" in doc
    for bad in ("C:", "/tmp", "Users", "utkuc", "\\\\"):
        assert bad not in doc


# ---- §2 triggers --------------------------------------------------------------

def test_trigger_events_e1_choch_only_e2_e3_add_bos_with_kind():
    brks = [brk("CHoCH", "BULL", 8, obk(105, 100, 3)),
            brk("BOS", "BULL", 9, obk(106, 101, 4)),
            brk("BOS", "BEAR", 10, None),
            brk("CHoCH", "BEAR", 11, obk(107, 104, 10, "BEAR"), internal=True)]
    e1, c1 = hs.trigger_events(brks, 0, "E1")
    assert [(e.t, e.kind) for e in e1] == [(8, "CHoCH"), (11, "CHoCH")]
    assert c1 == {"breaks": 2, "no_ob": 0, "duplicate": 0, "events": 2,
                  "by_kind": {"CHoCH": 2}}
    for v in ("E2", "E3"):
        e2, c2 = hs.trigger_events(brks, 0, v)
        assert [(e.t, e.kind) for e in e2] == [(8, "CHoCH"), (9, "BOS"), (11, "CHoCH")]
        assert c2 == {"breaks": 4, "no_ob": 1, "duplicate": 0, "events": 3,
                      "by_kind": {"BOS": 1, "CHoCH": 2}}


def test_trigger_events_respect_first_t_and_dedupe_within_trigger_set():
    ob = obk(105, 100, 3)
    brks = [brk("BOS", "BULL", 5, ob), brk("CHoCH", "BULL", 8, obk(105, 100, 3))]
    e1, _ = hs.trigger_events(brks, 0, "E1")
    e2, c2 = hs.trigger_events(brks, 0, "E2")
    assert [(e.t, e.kind) for e in e1] == [(8, "CHoCH")]
    assert [(e.t, e.kind) for e in e2] == [(5, "BOS")] and c2["duplicate"] == 1
    late, c = hs.trigger_events(brks, 6, "E2")
    assert late == [] and c["breaks"] == 1 and c["duplicate"] == 1


# ---- §1.2 alignment, §1.3 entry, §2 E3 cost filter ----------------------------

def _ctx(ob_bot=100.0, fvg=(105.0, 104.0), tp_high=104.2, htf_close=None, htf_dir="BULL",
         n=400):
    """1h bars: displacement at bar 4, BULL FVG idx 3, LONG limit at ob.top 101 fills at
    bar 7, target touched at bar 9."""
    rows = flat(n)
    rows[4] = (102.0, 103.6, 101.9, 103.5)
    rows[7] = (102.0, 102.2, 100.9, 101.5)
    rows[9] = (102.0, tp_high, 101.8, tp_high - 0.1)
    b = bars(rows)
    close = int(b.open_ms[6]) + H1 if htf_close is None else htf_close
    return es.Ctx(symbol="X", bars=b, atr=np.ones(n),
                  fvgs=es.Fvgs.from_lux([lx.LuxFVG(fvg[0], fvg[1], 3, "BULL")]),
                  htf_close_ms=np.array([close], dtype=np.int64), htf_dirs=[htf_dir],
                  low_pivots=[], high_pivots=[], swing_length=10, models=es.cost_models(CFG))


def _ev(bot=100.0, kind="CHoCH", direction="LONG"):
    return es.Event(direction=direction, t=6, ob_idx=2, ob_top=101.0, ob_bot=bot,
                    internal=False, kind=kind)


def test_aligned_event_fills_at_ob_near_edge_single_target():
    ctx = _ctx()
    for v in hs.VARIANTS[:2]:
        r = hs.event_row(_ev(), v, ctx)
        assert r["variant"] == v and r["status"] == "filled" and r["reason"] == "TP"
        assert r["entry"] == 101.0 and r["sl"] == pytest.approx(99.8)
        assert r["tp"] == 104.0 and r["tp2"] is None
        assert r["fill_idx"] == 7 and r["exit_idx"] == 9
        assert r["gross_r"] == pytest.approx(3.0 / 1.2)
        assert r["tags"]["htf"] == "aligned" and r["tags"]["break_kind"] == "CHoCH"


def test_alignment_uses_last_4h_swing_break_closed_by_1h_break_close():
    at_close = int(_ctx().bars.open_ms[6]) + H1
    assert hs.event_row(_ev(), "E1", _ctx(htf_close=at_close))["status"] == "filled"
    late = _ctx(htf_close=at_close + 1)
    for v in hs.VARIANTS:
        r = hs.event_row(_ev(), v, late)
        assert r["status"] == "not_aligned" and r["tags"]["htf"] == "none"


def test_counter_aligned_is_not_a_trade_for_every_variant():
    ctx = _ctx(htf_dir="BEAR")
    for v in hs.VARIANTS:
        r = hs.event_row(_ev(kind="BOS"), v, ctx)
        assert r["status"] == "not_aligned" and r["tags"]["htf"] == "counter"
        assert r["tags"]["break_kind"] == "BOS"


def test_invalid_ob_without_displacement():
    ctx = _ctx()
    ctx = es.Ctx(**{**ctx.__dict__, "atr": np.full(400, 10.0)})
    assert {hs.event_row(_ev(), v, ctx)["status"] for v in hs.VARIANTS} == {"invalid_ob"}


def test_cost_budget_boundary_is_inclusive():
    assert hs.within_cost_budget(0.15)
    assert hs.within_cost_budget(0.0999)
    assert not hs.within_cost_budget(0.15 + 1e-12)


def test_e3_drops_trades_over_cost_budget_after_target():
    ctx = _ctx()                                   # risk 1.2 -> est. cost 0.219 R
    e2, e3 = hs.event_row(_ev(), "E2", ctx), hs.event_row(_ev(), "E3", ctx)
    assert e2["status"] == "filled"
    assert e3["status"] == "cost_filtered" and e3["variant"] == "E3"
    expect = es.ex_ante_cost_r(101.0, 1.2, ctx.models["net"])
    assert e3["est_cost_r"] == pytest.approx(expect) and expect > hs.MAX_COST_R
    assert e3["tp"] == 104.0 and "fill_idx" not in e3 and "session" not in e3["tags"]


def test_e3_keeps_trades_within_cost_budget():
    ctx = _ctx(ob_bot=99.0, fvg=(106.0, 105.5), tp_high=105.6)   # risk 2.198 -> 0.119 R
    e2, e3 = hs.event_row(_ev(99.0), "E2", ctx), hs.event_row(_ev(99.0), "E3", ctx)
    assert e3["status"] == "filled" and e3["reason"] == "TP"
    assert {**e2, "variant": "E3"} == e3


def test_e3_no_target_is_not_counted_as_cost_filtered():
    ctx = _ctx(fvg=(102.5, 102.4))
    assert hs.event_row(_ev(), "E3", ctx)["status"] == "no_target"


# ---- §3 per-variant control ---------------------------------------------------

def test_controls_are_built_per_variant_672_1h_bars_back():
    rows_ = flat(800, 50.0, 0.1)
    rows_[29] = (50, 51.1, 49.8, 51.0)
    b = bars(rows_)
    fills = [{"symbol": "X", "variant": v, "status": "filled", "direction": "LONG",
              "fill_idx": fi, "entry": 100.0, "sl": 99.0, "tp": 102.0}
             for v, fi in (("E1", 700), ("E2", 700), ("E2", 750), ("E3", 600))]
    fills.append({"symbol": "X", "variant": "E1", "status": "no_target"})
    ctrl, skipped = hs.variant_controls(fills, b, es.cost_models(CFG))
    assert [len(ctrl[v]) for v in hs.VARIANTS] == [1, 2, 0]
    assert skipped == {"E1": 0, "E2": 0, "E3": 1}
    c = ctrl["E1"][0]
    assert c["variant"] == "CONTROL_E1" and c["fill_idx"] == 28
    assert c["fill_ms"] == 29 * H1 and c["reason"] == "TP"


def _res(gross, days=None, nsym=10, variant="E1"):
    tags = {k: "x" for k in hs.TAG_KEYS}
    return [{"symbol": f"S{i % nsym}", "variant": variant, "status": "filled",
             "reason": "TP" if g > 0 else "SL", "fill_idx": i, "exit_idx": i,
             "gross_r": g, "net_r": g - 0.3, "net05_r": g - 0.25, "maker_r": g - 0.2,
             "mfe_r": 1.0, "mae_r": 0.5, "tags": tags,
             "fill_ms": ((i % 300) if days is None else days[i]) * DAY}
            for i, g in enumerate(gross)]


def _good(n):
    return [1.5 if (i // 10) % 2 == 0 else -0.5 for i in range(n)]


def test_build_report_criterion_4_uses_each_variants_own_control():
    rows = _res(_good(120), variant="E1") + _res(_good(120), variant="E2") + \
        _res(_good(120), variant="E3")
    ctrl = {"E1": _res([0.0] * 30), "E2": _res([0.9] * 30), "E3": []}
    counts = {v: {"breaks": 0, "no_ob": 0, "duplicate": 0, "events": 120, "by_kind": {}}
              for v in hs.VARIANTS}
    rep = hs.build_report({}, rows, ctrl, {v: 0 for v in hs.VARIANTS}, counts, SYMS)
    pg = {v: rep["variants"][v]["pregate"]["criteria"]["beats_control"] for v in hs.VARIANTS}
    assert pg["E1"]["value"]["control"] == 0.0 and pg["E1"]["passed"]
    assert pg["E2"]["value"]["control"] == pytest.approx(0.9) and not pg["E2"]["passed"]
    assert pg["E3"]["value"]["control"] is None and not pg["E3"]["passed"]
    assert rep["variants"]["E1"]["pregate"]["verdict"] == "PASS"
    assert rep["family_verdict"] == "PASS"
    json.dumps(rep, allow_nan=False)


# ---- §5 pre-gate ---------------------------------------------------------------

def test_pregate_requires_100_resolved_trades():
    ctrl = _res([0.0] * 30)
    assert hs.pregate(_res(_good(100)), ctrl, SYMS)["criteria"]["n"]["passed"]
    few = hs.pregate(_res(_good(99)), ctrl, SYMS)
    assert not few["criteria"]["n"]["passed"] and few["verdict"] == "FAIL"
    assert "100" in few["criteria"]["n"]["rule"]


def test_pregate_excludes_unresolved():
    rows = _res(_good(99)) + [{"symbol": "S0", "variant": "E1", "status": "filled",
                               "reason": "UNRESOLVED", "gross_r": None, "fill_ms": 0}] * 5
    assert hs.pregate(rows, _res([0.0] * 30), SYMS)["criteria"]["n"]["value"] == 99


def test_bootstrap_level_is_alpha_over_three(monkeypatch):
    seen = []

    def spy(opened, r, level, samples, seed):
        seen.append((level, samples, seed))
        return 0.1

    monkeypatch.setattr(es, "day_bootstrap_lb", spy)
    res = hs.pregate(_res(_good(120)), _res([0.0] * 30), SYMS)
    hs.summarize(_res(_good(120)))
    assert [s[0] for s in seen] == [pytest.approx(0.05 / 3)] * 2
    assert seen[0][1:] == (es.BOOTSTRAP_SAMPLES, es.BOOTSTRAP_SEED)
    assert "0.05/3" in res["criteria"]["bootstrap_lb"]["rule"]


def test_summarize_profit_factor_sentinel_keeps_json_finite():
    m = hs.summarize(_res([1.0] * 10))
    assert m["pf_gross"] == 999.0
    json.dumps(m, allow_nan=False)


# ---- §0 window / holdout --------------------------------------------------------

def test_holdout_guard():
    hs.check_holdout(es.parse_date_ms("2026-06-08"), open_holdout=False)
    with pytest.raises(es.HoldoutError):
        hs.check_holdout(es.parse_date_ms("2026-06-08T01:00"), open_holdout=False)
    hs.check_holdout(es.parse_date_ms("2026-12-05"), open_holdout=True)


def test_cli_refuses_holdout_end_before_reading_anything(tmp_path, capsys):
    rc = hs.main(["run", "--config", str(tmp_path / "missing.yaml"), "--cache-dir",
                  str(tmp_path), "--start", "2023-09-01", "--end", "2026-06-09",
                  "--out", str(tmp_path / "o")])
    assert rc == 3 and "refused" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


# ---- end-to-end on synthetic 1h / 4h data ---------------------------------------

LUX = {"smc_v2": {"luxalgo": {"swing_length": 10, "internal_length": 5, "atr_length": 20}}}


def _walk(n=4000, seed=3):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.008, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.006, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.006, n))
    idx = pd.date_range("2025-01-01", periods=n, freq="1h")
    df1 = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1.0}, index=idx)
    df4 = df1.resample("4h").agg({"open": "first", "high": "max", "low": "min",
                                  "close": "last", "volume": "sum"})
    return df1, df4


START = "2025-02-15"


def _study(end, df1=None, df4=None):
    if df1 is None:
        df1, df4 = _walk()
    return hs.study_symbol("X/USDT", df1, df4, {**CFG, **LUX}, es.parse_date_ms(START),
                           es.parse_date_ms(end))


def test_study_symbol_runs_on_1h_bars_and_is_consistent():
    df1, df4 = _walk()
    end = es.parse_date_ms("2025-06-10")
    out = _study("2025-06-10", df1, df4)
    ctx = hs.build_ctx("X/USDT", df1, df4, {**CFG, **LUX}, end)
    assert ctx.bars.tf_ms == H1 and int(ctx.bars.open_ms[-1]) + H1 <= end
    np.testing.assert_allclose(ctx.atr, es.wilder_atr(ctx.bars), equal_nan=True)
    filled = [r for r in out["rows"] if r["status"] == "filled"]
    assert filled and any(r["gross_r"] is not None for r in filled)
    assert {r["tags"]["htf"] for r in filled} == {"aligned"}
    assert {r["tags"]["break_kind"] for r in out["rows"]} <= {"CHoCH", "BOS"}
    assert not any(r["tags"]["break_kind"] == "BOS" for r in out["rows"]
                   if r["variant"] == "E1")
    for v in hs.VARIANTS:
        vr = [r for r in out["rows"] if r["variant"] == v]
        assert len(vr) == out["counts"][v]["events"]
        for c in out["controls"][v]:
            a = next(r for r in vr if r["status"] == "filled"
                     and r["fill_idx"] == c["a_fill_idx"])
            assert c["fill_idx"] == a["fill_idx"] - 672
    for r in out["rows"]:
        assert es.parse_date_ms(START) <= r["break_ms"] < end
        if r.get("exit_close_ms") is not None:
            assert r["exit_close_ms"] <= end


def test_e3_trades_are_the_cost_budget_subset_of_e2():
    out = _study("2025-06-10")
    key = (lambda r: (r["break_ms"], r["ob_idx"], r["direction"]))
    e2 = {key(r): r for r in out["rows"] if r["variant"] == "E2"}
    for r in (x for x in out["rows"] if x["variant"] == "E3"):
        base = e2[key(r)]
        if r["status"] == "cost_filtered":
            assert base["status"] not in ("invalid_ob", "not_aligned", "no_target")
            assert r["est_cost_r"] > hs.MAX_COST_R
        else:
            assert {**base, "variant": "E3"} == r


def test_report_funnel_tags_and_json_are_complete(tmp_path):
    out = _study("2025-06-10")
    rep = hs.build_report({"symbols": ["X/USDT"]}, out["rows"], out["controls"],
                          out["control_skipped"], out["counts"], ["X/USDT"])
    assert set(rep["variants"]) == set(hs.VARIANTS)
    for v, x in rep["variants"].items():
        f = x["funnel"]
        assert f["events"] == f["invalid_ob"] + f["not_aligned"] + f["no_target"] + \
            f["cost_filtered"] + f["ran_away"] + f["expired"] + f["pending_at_end"] + \
            f["filled"]
        assert f["not_aligned"] == f["not_aligned_counter"] + f["not_aligned_none"]
        assert "break_kind" in x["tags"] and "control" in x
        assert (f["cost_filtered"] == 0) or v == "E3"
    hs.write_report(rep, tmp_path / "r")
    text = (tmp_path / "r.json").read_text(encoding="utf-8")
    assert "Infinity" not in text and "NaN" not in text
    assert json.loads(text)["variants"]["E2"]["funnel"]["by_kind"]
    assert (tmp_path / "r.md").read_text(encoding="utf-8").startswith("# 1h/4h aligned")


def _final(rows):
    return {(r["variant"], r["break_ms"], r["ob_idx"], r["direction"]): r for r in rows
            if r["status"] not in ("pending",) and r.get("reason") != "UNRESOLVED"}


def test_prefix_invariance_resolved_rows_do_not_change_with_later_end():
    df1, df4 = _walk()
    early, late = _study("2025-04-20", df1, df4), _study("2025-06-10", df1, df4)
    a, b = _final(early["rows"]), _final(late["rows"])
    assert a and any(r["status"] == "filled" for r in a.values())
    for k, r in a.items():
        assert b[k] == r
    for v in hs.VARIANTS:
        late_c = {c["a_fill_idx"]: c for c in late["controls"][v]}
        for c in early["controls"][v]:
            if c["reason"] != "UNRESOLVED":
                assert late_c[c["a_fill_idx"]] == c


def test_data_after_end_is_never_read():
    df1, df4 = _walk()
    end = "2025-04-20"
    cut = pd.Timestamp(end)
    p1, p4 = df1.copy(), df4.copy()
    p1.loc[p1.index >= cut, ["open", "high", "low", "close"]] = 1e9
    p4.loc[p4.index >= cut, ["open", "high", "low", "close"]] = 1e9
    assert _study(end, p1, p4) == _study(end, df1, df4)
