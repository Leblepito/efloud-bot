"""Break-close entry (no adverse selection) -> FVG target event study (pre-registered spec
docs/research/2026-12-06-break-close-entry-spec.md; shared rules from
docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md, implemented in
tools/choch_ob_event_study.py and tools/htf_aligned_event_study.py and reused here)."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.smc_v2 import luxalgo as lx
from tools import break_close_event_study as bs
from tools import choch_ob_event_study as es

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


# ---- spec §0 / §2 constants --------------------------------------------------

def test_family_constants_pin_the_preregistration():
    assert bs.FAMILY == "break-close-ob-fvg_1h-4h_10sym_IS-2021-03-01_2023-08-31"
    assert (REPO / bs.SPEC_PATH).is_file() and (REPO / bs.SHARED_SPEC_PATH).is_file()
    assert bs.SPEC_PATH == "docs/research/2026-12-06-break-close-entry-spec.md"
    assert (bs.ENTRY_TF, bs.BIAS_TF, bs.ENTRY_TF_MS, bs.BIAS_TF_MS) == ("1h", "4h", H1, H4)
    assert bs.VARIANTS == ("F1", "F2", "F3") and bs.VARIANTS_K == 3
    assert bs.TRIGGER_KINDS == ("CHoCH", "BOS")
    assert bs.ALIGNED_ONLY == ("F1", "F3") and bs.FIXED_TARGET_R == {"F3": 2.0}
    assert bs.MIN_TRADES == 100
    assert bs.BOOTSTRAP_LEVEL == pytest.approx(0.05 / 3)
    assert (bs.IS_START, bs.IS_END, bs.SEEN_END) == ("2021-03-01", "2023-08-31", "2026-06-08")
    assert bs.HOLDOUT_START == "2026-06-08"
    assert (es.ATR_LEN, es.TIMEOUT_BARS, es.CONTROL_LOOKBACK_BARS, es.MIN_RR,
            es.SL_BUFFER) == (14, 192, 672, 1.8, 0.002)


def test_docstring_usage_uses_generic_paths():
    doc = bs.__doc__
    assert "--cache-dir cache/ohlcv" in doc and "--out out/" in doc
    assert "--start 2021-03-01 --end 2023-08-31" in doc
    for bad in ("C:", "/tmp", "Users", "utkuc", "\\\\"):
        assert bad not in doc


# ---- §1.2 entry at the break close, §1.4 exits from t+1 -----------------------

def _ctx(close6=102.0, fvgs=((107.0, 106.0),), htf_close=None, htf_dir="BULL", n=400,
         rows=None):
    """1h bars: displacement at bar 4, BULL FVG(s) idx 3, break bar t=6 closes at close6;
    LONG OB [100, 101] -> SL 99.8."""
    rows = list(rows) if rows is not None else flat(n)
    rows[4] = (102.0, 103.6, 101.9, 103.5)
    o6, h6, l6, _ = rows[6]
    rows[6] = (o6, max(h6, close6), min(l6, close6), close6)
    b = bars(rows)
    close = int(b.open_ms[6]) + H1 if htf_close is None else htf_close
    f = [lx.LuxFVG(top, bot, 3, "BULL") for top, bot in fvgs]
    return es.Ctx(symbol="X", bars=b, atr=np.ones(len(rows)), fvgs=es.Fvgs.from_lux(f),
                  htf_close_ms=np.array([close], dtype=np.int64), htf_dirs=[htf_dir],
                  low_pivots=[], high_pivots=[], swing_length=10, models=es.cost_models(CFG))


def _ev(kind="CHoCH", internal=False):
    return es.Event(direction="LONG", t=6, ob_idx=2, ob_top=101.0, ob_bot=100.0,
                    internal=internal, kind=kind)


SL = 100.0 * (1 - 0.002)
D = 102.0 - SL


def test_entry_is_close_of_break_bar_and_exits_start_at_t_plus_1():
    rows = flat(400)
    rows[6] = (102.0, 110.0, 99.0, 102.0)        # break bar spans SL and TP: never an exit
    rows[9] = (102.0, 106.2, 101.9, 106.1)       # TP 106 at bar 9
    ctx = _ctx(rows=rows)
    for v in ("F1", "F2"):
        r = bs.event_row(_ev(), v, ctx)
        assert r["status"] == "filled" and r["variant"] == v
        assert r["entry"] == 102.0 and r["sl"] == pytest.approx(SL)
        assert r["tp"] == 106.0 and r["tp2"] is None
        assert r["fill_idx"] == 6 and r["fill_ms"] == 7 * H1   # entry bar close
        assert r["reason"] == "TP" and r["exit_idx"] == 9
        assert r["gross_r"] == pytest.approx(4.0 / D)
        assert r["target_r"] == pytest.approx(4.0 / D)
        assert "maker_r" not in r


def test_same_bar_sl_and_tp_after_entry_is_sl():
    rows = flat(400)
    rows[8] = (102.0, 106.5, 99.7, 102.0)
    r = bs.event_row(_ev(), "F1", _ctx(rows=rows))
    assert r["reason"] == "SL" and r["exit_idx"] == 8
    assert r["gross_r"] == pytest.approx(-1.0)


def test_timeout_after_192_bars_from_entry_bar():
    r = bs.event_row(_ev(), "F1", _ctx())
    assert r["reason"] == "TIMEOUT" and r["exit_idx"] == 6 + 192


def test_unresolved_when_data_ends_before_exit():
    r = bs.event_row(_ev(), "F1", _ctx(n=50))
    assert r["status"] == "filled" and r["reason"] == "UNRESOLVED" and r["gross_r"] is None


def test_signed_risk():
    assert bs.signed_risk("LONG", 102.0, 99.8) == pytest.approx(2.2)
    assert bs.signed_risk("LONG", 99.7, 99.8) < 0
    assert bs.signed_risk("SHORT", 100.0, 101.0) == pytest.approx(1.0)
    assert bs.signed_risk("SHORT", 101.5, 101.0) < 0


def test_invalid_geometry_when_close_is_at_or_beyond_stop():
    for close in (99.7, SL):
        ctx = _ctx(close6=close)
        for v in bs.VARIANTS:
            r = bs.event_row(_ev(), v, ctx)
            assert r["status"] == "invalid_geometry" and "fill_idx" not in r


def test_invalid_ob_without_displacement():
    ctx = _ctx()
    ctx = es.Ctx(**{**ctx.__dict__, "atr": np.full(400, 10.0)})
    assert {bs.event_row(_ev(), v, ctx)["status"] for v in bs.VARIANTS} == {"invalid_ob"}


# ---- §1.3 FVG target relative to E, §2 F3 fixed 2.0R ----------------------------

def test_fvg_target_is_measured_from_entry_not_ob_edge():
    """104 is >= 1.8R from the OB edge (101, risk 1.2) but not from E (102, risk 2.2)."""
    ctx = _ctx(fvgs=((104.5, 104.0),))
    assert bs.event_row(_ev(), "F1", ctx)["status"] == "no_target"
    assert bs.event_row(_ev(), "F2", ctx)["status"] == "no_target"


def _fv(*bots):
    return es.Fvgs.from_lux([lx.LuxFVG(b + 0.1, b, 3, "BULL") for b in bots])


def test_fvg_target_boundary_at_1_8_d():
    """entry 100, d 2.5 -> 1.8 d = 4.5 exactly: 104.5 qualifies (inclusive), 104.4 does not."""
    assert bs.target(_ev(), "F1", 100.0, 2.5, _fv(104.5)) == 104.5
    assert bs.target(_ev(), "F1", 100.0, 2.5, _fv(104.4, 105.0)) == 105.0
    assert bs.target(_ev(), "F1", 100.0, 2.5, _fv(104.4)) is None


def test_fvg_target_ignores_fvgs_unknown_or_mitigated_at_t():
    late = [lx.LuxFVG(107.0, 106.0, 6, "BULL"), lx.LuxFVG(108.0, 107.5, 3, "BULL", 5),
            lx.LuxFVG(105.0, 104.0, 3, "BULL")]
    f = es.Fvgs.from_lux(late)
    assert bs.target(_ev(), "F1", 102.0, D, f) is None


def test_f3_fixed_two_r_target_without_fvg():
    rows = flat(400)
    rows[12] = (102.0, 102.0 + 2 * D + 0.01, 101.9, 102.0)
    ctx = _ctx(fvgs=((102.5, 102.4),), rows=rows)
    assert bs.event_row(_ev(), "F1", ctx)["status"] == "no_target"
    r = bs.event_row(_ev(), "F3", ctx)
    assert r["status"] == "filled" and r["tp"] == pytest.approx(102.0 + 2 * D)
    assert r["target_r"] == pytest.approx(2.0) and r["reason"] == "TP"
    assert r["exit_idx"] == 12 and r["gross_r"] == pytest.approx(2.0)


def test_f3_short_target_is_below_entry():
    ev = es.Event(direction="SHORT", t=6, ob_idx=2, ob_top=104.0, ob_bot=103.0,
                  internal=False, kind="BOS")
    assert bs.target(ev, "F3", 102.0, 2.0, es.Fvgs.from_lux([])) == pytest.approx(98.0)


# ---- §2 alignment: F1/F3 4h-aligned, F2 every break ------------------------------

def test_f2_keeps_counter_trend_and_htf_none_events():
    rows = flat(400)
    rows[12] = (102.0, 106.5, 101.9, 102.0)
    counter = _ctx(htf_dir="BEAR", rows=rows)
    late = _ctx(htf_close=int(bars(flat(10)).open_ms[6]) + H1 + 1, rows=rows)
    for ctx, tag in ((counter, "counter"), (late, "none")):
        for v in ("F1", "F3"):
            r = bs.event_row(_ev(kind="BOS"), v, ctx)
            assert r["status"] == "not_aligned" and r["tags"]["htf"] == tag
        r = bs.event_row(_ev(kind="BOS"), "F2", ctx)
        assert r["status"] == "filled" and r["tags"]["htf"] == tag
        assert r["tags"]["break_kind"] == "BOS"


def test_aligned_f1_and_f2_rows_are_identical_but_for_variant():
    ctx = _ctx()
    f1, f2 = bs.event_row(_ev(), "F1", ctx), bs.event_row(_ev(), "F2", ctx)
    assert f1["tags"]["htf"] == "aligned" and {**f1, "variant": "F2"} == f2


def test_trigger_events_are_choch_and_bos_with_one_dedupe():
    def brk(kind, d, idx, ob):
        return lx.LuxBreak(kind, d, 1.0, 0, idx, "", False, ob)

    ob = lx.LuxOrderBlock(105, 100, 3, "", "BULL", False, 8)
    brks = [brk("BOS", "BULL", 5, ob), brk("CHoCH", "BULL", 8, ob),
            brk("CHoCH", "BEAR", 9, None)]
    ev, c = bs.trigger_events(brks, 0)
    assert [(e.t, e.kind) for e in ev] == [(5, "BOS")]
    assert c == {"breaks": 3, "no_ob": 1, "duplicate": 1, "events": 1, "by_kind": {"BOS": 1}}


# ---- §6 OB-distance tag -------------------------------------------------------------

def test_ob_distance_is_in_r_from_entry_to_proximal_edge():
    assert bs.ob_dist_r(_ev(), 102.0, 2.2) == pytest.approx(1.0 / 2.2)
    short = es.Event("SHORT", 6, 2, 104.0, 103.0, False)
    assert bs.ob_dist_r(short, 101.0, 2.0) == pytest.approx(1.0)
    assert [bs.ob_dist_bucket(x) for x in (-0.1, 0.0, 0.49, 0.5, 1.0, 1.99, 2.0, 9.0)] == \
        ["<0", "0-0.5", "0-0.5", "0.5-1", "1-2", "1-2", ">=2", ">=2"]
    r = bs.event_row(_ev(), "F1", _ctx())
    assert r["ob_dist_r"] == pytest.approx(1.0 / D) and r["tags"]["ob_dist"] == "0-0.5"


# ---- §3 per-variant control at the entry bar ----------------------------------------

def test_controls_market_at_close_672_bars_before_entry_bar_same_risk_and_r():
    rows_ = flat(800, 50.0, 0.1)
    rows_[29] = (50, 51.2, 49.8, 51.0)
    b = bars(rows_)
    fills = [{"symbol": "X", "variant": v, "status": "filled", "direction": "LONG",
              "fill_idx": fi, "entry": 100.0, "sl": 99.0, "tp": 102.0}
             for v, fi in (("F1", 700), ("F2", 700), ("F2", 750), ("F3", 600))]
    fills.append({"symbol": "X", "variant": "F1", "status": "no_target"})
    ctrl, skipped = bs.variant_controls(fills, b, es.cost_models(CFG))
    assert [len(ctrl[v]) for v in bs.VARIANTS] == [1, 2, 0]
    assert skipped == {"F1": 0, "F2": 0, "F3": 1}
    c = ctrl["F1"][0]
    assert c["variant"] == "CONTROL_F1" and c["fill_idx"] == 28 and c["fill_ms"] == 29 * H1
    assert c["entry"] == 50.0 and c["sl"] == pytest.approx(49.5)
    assert c["tp"] == pytest.approx(51.0) and c["target_r"] == pytest.approx(2.0)
    assert c["reason"] == "TP" and c["exit_idx"] == 29 and "maker_r" not in c


def test_control_anchor_is_the_entry_bar_of_a_real_row():
    rows = flat(800)
    ev = es.Event("LONG", 700, 696, 101.0, 100.0, False)
    rows[698] = (102.0, 103.6, 101.9, 103.5)
    b = bars(rows)
    ctx = es.Ctx("X", b, np.ones(800), es.Fvgs.from_lux([lx.LuxFVG(107, 106, 697, "BULL")]),
                 np.array([0], dtype=np.int64), ["BULL"], [], [], 10, es.cost_models(CFG))
    r = bs.event_row(ev, "F1", ctx)
    assert r["status"] == "filled" and r["fill_idx"] == 700
    ctrl, _ = bs.variant_controls([r], b, ctx.models)
    assert ctrl["F1"][0]["fill_idx"] == 700 - 672 and ctrl["F1"][0]["a_fill_idx"] == 700


# ---- §4 pre-gate ----------------------------------------------------------------------

def _res(gross, nsym=10, variant="F1"):
    tags = {k: "x" for k in bs.TAG_KEYS}
    return [{"symbol": f"S{i % nsym}", "variant": variant, "status": "filled",
             "reason": "TP" if g > 0 else "SL", "fill_idx": i, "exit_idx": i,
             "gross_r": g, "net_r": g - 0.3, "net05_r": g - 0.25,
             "mfe_r": 1.0, "mae_r": 0.5, "tags": tags, "fill_ms": (i % 300) * DAY}
            for i, g in enumerate(gross)]


def _good(n):
    return [1.5 if (i // 10) % 2 == 0 else -0.5 for i in range(n)]


def test_pregate_requires_100_resolved_and_excludes_unresolved():
    ctrl = _res([0.0] * 30)
    assert bs.pregate(_res(_good(100)), ctrl, SYMS)["criteria"]["n"]["passed"]
    rows = _res(_good(99)) + [{"symbol": "S0", "variant": "F1", "status": "filled",
                               "reason": "UNRESOLVED", "gross_r": None, "fill_ms": 0}] * 5
    pg = bs.pregate(rows, ctrl, SYMS)
    assert pg["criteria"]["n"]["value"] == 99 and not pg["criteria"]["n"]["passed"]
    assert pg["verdict"] == "FAIL"


def test_bootstrap_level_is_alpha_over_three(monkeypatch):
    seen = []

    def spy(opened, r, level, samples, seed):
        seen.append((level, samples, seed))
        return 0.1

    monkeypatch.setattr(es, "day_bootstrap_lb", spy)
    res = bs.pregate(_res(_good(120)), _res([0.0] * 30), SYMS)
    bs.summarize(_res(_good(120)))
    assert [s[0] for s in seen] == [pytest.approx(0.05 / 3)] * 2
    assert seen[0][1:] == (es.BOOTSTRAP_SAMPLES, es.BOOTSTRAP_SEED)
    assert "0.05/3" in res["criteria"]["bootstrap_lb"]["rule"]


def test_summarize_has_no_maker_line_and_finite_pf():
    m = bs.summarize(_res([1.0] * 10))
    assert m["pf_gross"] == 999.0 and "mean_maker_net_r" not in m
    assert {"mean_net_r", "mean_net05_r"} <= set(m)
    json.dumps(m, allow_nan=False)


def test_build_report_criterion_4_uses_each_variants_own_control():
    rows = _res(_good(120), variant="F1") + _res(_good(120), variant="F2") + \
        _res(_good(120), variant="F3")
    ctrl = {"F1": _res([0.0] * 30), "F2": _res([0.9] * 30), "F3": []}
    counts = {"breaks": 0, "no_ob": 0, "duplicate": 0, "events": 120, "by_kind": {}}
    rep = bs.build_report({}, rows, ctrl, {v: 0 for v in bs.VARIANTS}, counts, SYMS)
    pg = {v: rep["variants"][v]["pregate"]["criteria"]["beats_control"] for v in bs.VARIANTS}
    assert pg["F1"]["passed"] and not pg["F2"]["passed"] and not pg["F3"]["passed"]
    assert rep["family_verdict"] == "PASS"
    json.dumps(rep, allow_nan=False)


# ---- §0 window guards -------------------------------------------------------------------

def test_window_guard_seen_gap_and_holdout():
    ms = es.parse_date_ms
    bs.check_window(ms("2023-08-31"), open_holdout=False)
    bs.check_window(ms("2022-01-01"), open_holdout=False)
    for end in ("2023-08-31T01:00", "2024-06-01", "2026-06-08"):
        for oh in (False, True):
            with pytest.raises(bs.SeenPeriodError):
                bs.check_window(ms(end), open_holdout=oh)
    with pytest.raises(es.HoldoutError):
        bs.check_window(ms("2026-06-09"), open_holdout=False)
    bs.check_window(ms("2026-12-05"), open_holdout=True)


@pytest.mark.parametrize("end", ["2024-01-01", "2026-06-08", "2026-06-09"])
def test_cli_refuses_guarded_end_before_reading_anything(tmp_path, capsys, end):
    rc = bs.main(["run", "--config", str(tmp_path / "missing.yaml"), "--cache-dir",
                  str(tmp_path), "--start", "2021-03-01", "--end", end,
                  "--out", str(tmp_path / "o")])
    assert rc == 3 and "refused" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


# ---- end-to-end on synthetic 1h / 4h data -----------------------------------------------

LUX = {"smc_v2": {"luxalgo": {"swing_length": 10, "internal_length": 5, "atr_length": 20}}}
START = "2021-02-15"


def _walk(n=4000, seed=3):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.008, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.006, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.006, n))
    idx = pd.date_range("2021-01-01", periods=n, freq="1h")
    df1 = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1.0}, index=idx)
    df4 = df1.resample("4h").agg({"open": "first", "high": "max", "low": "min",
                                  "close": "last", "volume": "sum"})
    return df1, df4


def _study(end, df1=None, df4=None):
    if df1 is None:
        df1, df4 = _walk()
    return bs.study_symbol("X/USDT", df1, df4, {**CFG, **LUX}, es.parse_date_ms(START),
                           es.parse_date_ms(end))


def test_study_symbol_entries_are_break_closes_and_variants_are_consistent():
    df1, df4 = _walk()
    end = es.parse_date_ms("2021-06-10")
    out = _study("2021-06-10", df1, df4)
    close = df1["close"].to_numpy()
    key = (lambda r: (r["break_ms"], r["ob_idx"], r["direction"]))
    by = {v: {key(r): r for r in out["rows"] if r["variant"] == v} for v in bs.VARIANTS}
    assert len(by["F1"]) == len(by["F2"]) == len(by["F3"]) == out["counts"]["events"]
    filled2 = [r for r in by["F2"].values() if r["status"] == "filled"]
    assert filled2 and {r["tags"]["htf"] for r in filled2} - {"aligned"}
    for r in (x for x in out["rows"] if x["status"] == "filled"):
        assert r["entry"] == close[r["fill_idx"]]
        assert r["fill_ms"] == r["break_ms"] + H1
        assert es.parse_date_ms(START) <= r["break_ms"] < end
        assert r["exit_close_ms"] is None or r["fill_idx"] < r["exit_idx"]
        assert r["exit_close_ms"] is None or r["exit_close_ms"] <= end
    for k, r in by["F1"].items():
        if r["status"] == "filled":
            assert r["tags"]["htf"] == "aligned" and {**r, "variant": "F2"} == by["F2"][k]
    for k, r in by["F3"].items():
        base = by["F2"][k]
        if base["status"] in ("invalid_ob", "invalid_geometry"):
            assert r["status"] == base["status"]
        elif r["status"] == "filled":
            assert r["tags"]["htf"] == "aligned" and r["target_r"] == pytest.approx(2.0)
    for v in bs.VARIANTS:
        for c in out["controls"][v]:
            assert c["fill_idx"] == c["a_fill_idx"] - 672


def test_report_funnel_tags_and_json_are_complete(tmp_path):
    out = _study("2021-06-10")
    rep = bs.build_report({"symbols": ["X/USDT"]}, out["rows"], out["controls"],
                          out["control_skipped"], out["counts"], ["X/USDT"])
    assert set(rep["variants"]) == set(bs.VARIANTS)
    for v, x in rep["variants"].items():
        f = x["funnel"]
        assert f["events"] == f["invalid_ob"] + f["invalid_geometry"] + f["not_aligned"] + \
            f["no_target"] + f["filled"]
        assert f["not_aligned"] == f["not_aligned_counter"] + f["not_aligned_none"]
        if v == "F2":
            assert f["not_aligned"] == 0
        assert {"ob_dist", "break_kind", "htf"} <= set(x["tags"])
        assert "mean_maker_net_r" not in x["metrics"]
    assert rep["variants"]["F3"]["funnel"]["no_target"] == 0
    bs.write_report(rep, tmp_path / "r")
    text = (tmp_path / "r.json").read_text(encoding="utf-8")
    assert "Infinity" not in text and "NaN" not in text and "maker" not in text
    md = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert md.startswith("# Break-close entry") and "maker" not in md


def _final(rows):
    return {(r["variant"], r["break_ms"], r["ob_idx"], r["direction"]): r for r in rows
            if r.get("reason") != "UNRESOLVED"}


def test_prefix_invariance_resolved_rows_do_not_change_with_later_end():
    df1, df4 = _walk()
    early, late = _study("2021-04-20", df1, df4), _study("2021-06-10", df1, df4)
    a, b = _final(early["rows"]), _final(late["rows"])
    assert a and any(r["status"] == "filled" for r in a.values())
    for k, r in a.items():
        assert b[k] == r
    for v in bs.VARIANTS:
        late_c = {c["a_fill_idx"]: c for c in late["controls"][v]}
        for c in early["controls"][v]:
            if c["reason"] != "UNRESOLVED":
                assert late_c[c["a_fill_idx"]] == c


def test_data_after_end_is_never_read():
    df1, df4 = _walk()
    end = "2021-04-20"
    cut = pd.Timestamp(end)
    p1, p4 = df1.copy(), df4.copy()
    p1.loc[p1.index >= cut, ["open", "high", "low", "close"]] = 1e9
    p4.loc[p4.index >= cut, ["open", "high", "low", "close"]] = 1e9
    assert _study(end, p1, p4) == _study(end, df1, df4)
