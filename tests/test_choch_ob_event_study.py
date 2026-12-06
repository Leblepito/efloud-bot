"""CHoCH -> OB retest -> FVG target event study (pre-registered spec
docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md): pure simulation helpers."""
import json
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backtest.costs import CostModel, trade_net_r
from backtest.slippage import SlippageConfig
from engine.smc_v2 import luxalgo as lx
from tools import choch_ob_event_study as es

M15 = 15 * 60_000
CFG = {"backtest": {"commission_pct": 0.07, "funding_pct_per_8h": 0.01,
                    "entry_slip_pct": 0.02, "sl_slip_pct": 0.10, "exit_slip_pct": 0.05}}


def bars(rows, tf_ms=M15, t0=0):
    """rows: (open, high, low, close) tuples."""
    a = np.array(rows, dtype=float)
    return es.Bars(o=a[:, 0], h=a[:, 1], l=a[:, 2], c=a[:, 3],
                   open_ms=t0 + np.arange(len(a), dtype=np.int64) * tf_ms, tf_ms=tf_ms)


def flat(n, px=100.0, rng=0.2):
    return [(px, px + rng, px - rng, px)] * n


def ev(direction="LONG", t=6, ob_idx=2, top=105.0, bot=100.0, internal=False):
    return es.Event(direction=direction, t=t, ob_idx=ob_idx, ob_top=top, ob_bot=bot,
                    internal=internal)


def fv(top, bot, idx, bias="BULL", mit=-1):
    return lx.LuxFVG(top=top, bot=bot, idx=idx, bias=bias, mitigated_idx=mit)


# ---- §1.2 displacement ------------------------------------------------------

def _disp_bars(body_bar=4, body=1.5):
    rows = flat(10)
    rows[body_bar] = (100.0, 100.0 + body + 0.1, 99.9, 100.0 + body)
    return bars(rows)


def test_displacement_valid_with_big_body_and_same_bias_fvg():
    b = _disp_bars()
    fvgs = es.Fvgs.from_lux([fv(102, 101, 4, "BULL")])
    assert es.has_displacement(ev(), b, np.ones(10), fvgs)


def test_displacement_body_equal_to_atr_counts():
    b = _disp_bars(body=1.0)
    assert es.has_displacement(ev(), b, np.ones(10), es.Fvgs.from_lux([fv(102, 101, 4)]))


@pytest.mark.parametrize("body_bar,fvg,atr_nan", [
    (2, fv(102, 101, 4), False),            # big body only AT ob.idx (outside (ob.idx, t])
    (7, fv(102, 101, 4), False),            # big body after t
    (4, fv(102, 101, 4, "BEAR"), False),    # FVG against the break direction
    (4, fv(102, 101, 6), False),            # f.idx = t  (needs f.idx <= t-1)
    (4, fv(102, 101, 2), False),            # f.idx = ob.idx (needs ob.idx < f.idx)
    (4, fv(102, 101, 4), True),             # ATR undefined -> no displacement
])
def test_displacement_invalid(body_bar, fvg, atr_nan):
    b = _disp_bars(body_bar=body_bar)
    atr = np.ones(10)
    if atr_nan:
        atr[:] = np.nan
    assert not es.has_displacement(ev(), b, atr, es.Fvgs.from_lux([fvg]))


def test_displacement_short_needs_bear_fvg():
    rows = flat(10)
    rows[4] = (100.0, 100.1, 98.4, 98.5)
    b = bars(rows)
    e = ev("SHORT")
    assert es.has_displacement(e, b, np.ones(10), es.Fvgs.from_lux([fv(99, 98, 5, "BEAR")]))
    assert not es.has_displacement(e, b, np.ones(10), es.Fvgs.from_lux([fv(99, 98, 5, "BULL")]))


def test_invalid_ob_rows_for_every_variant():
    b = bars(flat(300))
    ctx = es.Ctx(symbol="X", bars=b, atr=np.ones(300), fvgs=es.Fvgs.from_lux([]),
                 htf_close_ms=np.array([], dtype=np.int64), htf_dirs=[],
                 low_pivots=[], high_pivots=[], swing_length=50,
                 models=es.cost_models(CFG))
    rows = es.event_rows(ev(t=10), ctx)
    assert [r["variant"] for r in rows] == list(es.VARIANTS)
    assert {r["status"] for r in rows} == {"invalid_ob"}


# ---- §1.5 targets -----------------------------------------------------------

def test_long_target_causal_nearest_qualifying_either_bias():
    t = 10
    fvgs = es.Fvgs.from_lux([
        fv(101.5, 101.0, 3),                  # 1.0 < 1.8 d
        fv(102.0, 101.85, 10),                # f.idx + 1 = 11 > t: not yet known
        fv(102.0, 101.90, 5, mit=10),         # mitigated AT t
        fv(102.5, 101.95, 5, mit=11),         # mitigated after t -> live
        fv(103.0, 102.00, 3, "BEAR"),         # opposite bias allowed
        fv(100.0, 99.00, 3),                  # below entry
    ])
    assert es.fvg_targets("LONG", 100.0, 1.0, fvgs, t) == (101.95, 102.0)


def test_target_next_is_strictly_beyond_tp1():
    fvgs = es.Fvgs.from_lux([fv(103, 102, 3), fv(104, 102, 4), fv(106, 105, 4, "BEAR")])
    assert es.fvg_targets("LONG", 100.0, 1.0, fvgs, 10) == (102.0, 105.0)


def test_no_target_when_nothing_qualifies():
    fvgs = es.Fvgs.from_lux([fv(101.5, 101.0, 3), fv(103, 102, 3, mit=4)])
    assert es.fvg_targets("LONG", 100.0, 1.0, fvgs, 10) == (None, None)
    assert es.fvg_targets("LONG", 100.0, 1.0, es.Fvgs.from_lux([]), 10) == (None, None)


def test_short_target_mirror_uses_top_descending():
    fvgs = es.Fvgs.from_lux([fv(98.5, 98.0, 3, "BEAR"), fv(98.1, 97.5, 3),
                             fv(97.0, 96.0, 3, "BEAR"), fv(101, 100.5, 3)])
    assert es.fvg_targets("SHORT", 100.0, 1.0, fvgs, 10) == (98.1, 97.0)


# ---- §1.3 / §2 prices -------------------------------------------------------

def test_stop_and_entry_prices():
    lo, sh = ev("LONG"), ev("SHORT")
    assert es.stop_price(lo) == pytest.approx(100.0 * 0.998)
    assert es.stop_price(sh) == pytest.approx(105.0 * 1.002)
    assert [es.entry_price(lo, v) for v in "ABCD"] == [105.0, 102.5, 105.0, 105.0]
    assert [es.entry_price(sh, v) for v in "ABCD"] == [100.0, 102.5, 100.0, 100.0]


# ---- §1.6 fill --------------------------------------------------------------

def test_fill_at_first_touch_inside_window():
    b = bars(flat(1, 102) + [(102, 103, 101, 102), (101, 101, 99.5, 100.5)] + flat(60, 102))
    assert es.simulate_fill("LONG", 100.0, 104.0, b, 0) == ("filled", 2)


def test_ran_away_when_target_touched_before_fill():
    b = bars(flat(1, 102) + [(102, 104, 101, 103)] + flat(60, 100))
    assert es.simulate_fill("LONG", 100.0, 104.0, b, 0) == ("ran_away", 1)


def test_same_bar_entry_and_target_cancels():
    b = bars(flat(1, 102) + [(102, 104.5, 99, 103)] + flat(60, 100))
    assert es.simulate_fill("LONG", 100.0, 104.0, b, 0) == ("ran_away", 1)


def test_fill_window_is_48_bars():
    last_in = bars(flat(1 + 47, 102) + [(102, 102, 99.9, 101)] + flat(10, 102))
    assert es.simulate_fill("LONG", 100.0, 104.0, last_in, 0) == ("filled", 48)
    too_late = bars(flat(1 + 48, 102) + [(102, 102, 99.9, 101)] + flat(10, 102))
    assert es.simulate_fill("LONG", 100.0, 104.0, too_late, 0) == ("expired", -1)


def test_pending_when_data_ends_inside_fill_window():
    assert es.simulate_fill("LONG", 100.0, 104.0, bars(flat(20, 102)), 0) == ("pending", -1)


def test_short_fill_mirror():
    b = bars(flat(1, 98) + [(98, 100.2, 97.5, 99)] + flat(60, 98))
    assert es.simulate_fill("SHORT", 100.0, 96.0, b, 0) == ("filled", 1)


# ---- §1.7 exits -------------------------------------------------------------

def _exit_bars(*rows, n=260, px=100.5):
    base = flat(2, px)
    out = base + list(rows)
    return bars(out + flat(n - len(out), px, 0.1))


def test_fill_bar_counts_sl_only():
    b = _exit_bars((100.5, 103, 99.5, 101), (101, 102.5, 100.2, 102))
    ex = es.simulate_exit("LONG", 100.0, 99.0, 102.0, None, b, 2)
    assert (ex.reason, ex.idx, ex.legs) == ("TP", 3, ((102.0, 1.0, "TP"),))
    b = _exit_bars((100.5, 103, 98.9, 101))
    ex = es.simulate_exit("LONG", 100.0, 99.0, 102.0, None, b, 2)
    assert (ex.reason, ex.idx, ex.legs) == ("SL", 2, ((99.0, 1.0, "SL"),))


def test_sl_first_when_both_touched():
    b = _exit_bars((100.5, 101, 99.5, 100.5), (100.5, 102.5, 98.9, 100))
    ex = es.simulate_exit("LONG", 100.0, 99.0, 102.0, None, b, 2)
    assert (ex.reason, ex.idx) == ("SL", 3)


def test_timeout_after_192_bars_at_close_as_sl_leg():
    rows = flat(2 + 193, 100.5, 0.1)
    rows[2 + 192] = (100.4, 100.45, 100.25, 100.3)
    ex = es.simulate_exit("LONG", 100.0, 99.0, 102.0, None, bars(rows + flat(5)), 2)
    assert (ex.reason, ex.idx, ex.legs) == ("TIMEOUT", 194, ((100.3, 1.0, "SL"),))


def test_unresolved_when_data_ends_before_exit():
    assert es.simulate_exit("LONG", 100.0, 99.0, 102.0, None, bars(flat(150, 100.5, 0.1)), 2) \
        is None


def test_short_exit_mirror():
    b = _exit_bars((99.5, 100.5, 99.2, 99.6), (99.6, 99.8, 97.9, 98.2), px=99.5)
    ex = es.simulate_exit("SHORT", 100.0, 101.0, 98.0, None, b, 2)
    assert (ex.reason, ex.idx, ex.legs) == ("TP", 3, ((98.0, 1.0, "TP"),))


# ---- §2 variant D -----------------------------------------------------------

def _d(*rows):
    return es.simulate_exit("LONG", 100.0, 99.0, 102.0, 104.0, _exit_bars(*rows), 2)


def test_d_tp1_then_be():
    ex = _d((100.5, 100.8, 100.2, 100.5), (100.5, 102.2, 100.5, 102), (102, 102, 99.9, 100))
    assert (ex.reason, ex.idx, ex.legs) == ("BE", 4, ((102.0, 0.5, "TP"), (None, 0.5, "BE")))


def test_d_tp1_bar_touching_be_exits_rest_at_be():
    ex = _d((100.5, 100.8, 100.2, 100.5), (100.5, 102.2, 99.95, 102))
    assert (ex.reason, ex.idx) == ("BE", 3)


def test_d_tp1_bar_touching_sl_is_full_sl():
    ex = _d((100.5, 100.8, 100.2, 100.5), (100.5, 102.2, 98.9, 102))
    assert (ex.reason, ex.idx, ex.legs) == ("SL", 3, ((99.0, 1.0, "SL"),))


def test_d_tp2_after_tp1_not_on_tp1_bar():
    ex = _d((100.5, 100.8, 100.2, 100.5), (100.5, 104.5, 100.5, 103), (103, 104.1, 102, 104))
    assert (ex.reason, ex.idx, ex.legs) == ("TP2", 4, ((102.0, 0.5, "TP"), (104.0, 0.5, "TP")))


def test_d_without_tp2_is_full_tp1():
    ex = es.simulate_exit("LONG", 100.0, 99.0, 102.0, None,
                          _exit_bars((100.5, 100.8, 100.2, 100.5), (100.5, 102.2, 99.95, 102)), 2)
    assert (ex.reason, ex.legs) == ("TP", ((102.0, 1.0, "TP"),))


def test_d_timeout_after_tp1_closes_rest_as_sl_leg():
    rows = flat(2 + 193, 101.0, 0.1)
    rows[3] = (101, 102.1, 100.9, 101.5)
    rows[2 + 192] = (101, 101.3, 100.9, 101.2)
    ex = es.simulate_exit("LONG", 100.0, 99.0, 102.0, 104.0, bars(rows + flat(3)), 2)
    assert (ex.reason, ex.legs) == ("TIMEOUT", ((102.0, 0.5, "TP"), (101.2, 0.5, "SL")))


# ---- §2 4h alignment (variant C + tag) ---------------------------------------

def _brk(direction, idx, internal):
    return lx.LuxBreak("BOS", direction, 1.0, 0, idx, "", internal, None)


def test_htf_swing_breaks_ignore_internal_and_use_close_time():
    H4 = 4 * 3_600_000
    b4 = bars(flat(10), tf_ms=H4)
    lux4 = SimpleNamespace(breaks=[_brk("BULL", 1, False), _brk("BEAR", 2, True),
                                   _brk("BEAR", 3, False)])
    close_ms, dirs = es.htf_swing_breaks(lux4, b4)
    assert list(close_ms) == [2 * H4, 4 * H4] and dirs == ["BULL", "BEAR"]


def test_htf_bias_last_swing_break_closed_by_break_bar_close():
    close_ms, dirs = np.array([10, 20, 30], dtype=np.int64), ["BULL", "BEAR", "BULL"]
    assert es.htf_bias(close_ms, dirs, 25) == "BEAR"
    assert es.htf_bias(close_ms, dirs, 20) == "BEAR"
    assert es.htf_bias(close_ms, dirs, 30) == "BULL"
    assert es.htf_bias(close_ms, dirs, 5) is None


def test_htf_tag():
    assert es.htf_tag("LONG", "BULL") == "aligned"
    assert es.htf_tag("SHORT", "BULL") == "counter"
    assert es.htf_tag("SHORT", None) == "none"


# ---- §3 control arm ---------------------------------------------------------

def test_control_enters_672_bars_before_fill_same_geometry():
    rows = flat(800, 50.0, 0.1)
    rows[28] = (50, 50.05, 48.0, 50.0)          # entry bar: its own range is not traded
    rows[29] = (50, 51.1, 49.8, 51.0)
    b = bars(rows)
    a = {"symbol": "X", "direction": "LONG", "fill_idx": 700, "entry": 100.0, "sl": 99.0,
         "tp": 102.0}
    c = es.control_trade(a, b, es.cost_models(CFG))
    assert c["fill_idx"] == 28 and c["entry"] == 50.0
    assert c["sl"] == pytest.approx(49.5) and c["tp"] == pytest.approx(51.0)
    assert c["reason"] == "TP" and c["exit_idx"] == 29
    assert c["gross_r"] == pytest.approx(2.0)


def test_control_skipped_before_data_start():
    a = {"symbol": "X", "direction": "LONG", "fill_idx": 600, "entry": 100.0, "sl": 99.0,
         "tp": 102.0}
    assert es.control_trade(a, bars(flat(800)), es.cost_models(CFG)) is None


def test_control_short_mirror():
    rows = flat(800, 50.0, 0.1)
    rows[29] = (50, 50.6, 49.5, 50.5)
    a = {"symbol": "X", "direction": "SHORT", "fill_idx": 700, "entry": 100.0, "sl": 101.0,
         "tp": 98.0}
    c = es.control_trade(a, bars(rows), es.cost_models(CFG))
    assert c["sl"] == pytest.approx(50.5) and c["tp"] == pytest.approx(49.0)
    assert c["reason"] == "SL" and c["gross_r"] == pytest.approx(-1.0)


# ---- §0 window / truncation / holdout ---------------------------------------

def test_date_only_end_is_that_utc_midnight():
    assert es.parse_date_ms("2026-06-08") == int(pd.Timestamp("2026-06-08", tz="UTC").value
                                                 // 1_000_000)


def test_holdout_guard():
    es.check_holdout(es.parse_date_ms("2026-06-08"), open_holdout=False)
    with pytest.raises(es.HoldoutError):
        es.check_holdout(es.parse_date_ms("2026-06-09"), open_holdout=False)
    with pytest.raises(es.HoldoutError):
        es.check_holdout(es.parse_date_ms("2026-06-08T00:15"), open_holdout=False)
    es.check_holdout(es.parse_date_ms("2026-12-05"), open_holdout=True)


def test_truncate_reads_no_bar_closing_after_end():
    idx = pd.date_range("2025-06-01", periods=10, freq="15min")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0}, index=idx)
    end = es.parse_date_ms("2025-06-01T01:15")
    out = es.truncate(df, end, M15)
    assert len(out) == 5 and out.index[-1] == pd.Timestamp("2025-06-01 01:00")
    h4 = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0},
                      index=pd.date_range("2025-06-01", periods=3, freq="4h"))
    assert len(es.truncate(h4, es.parse_date_ms("2025-06-01T06:00"), 4 * 3_600_000)) == 1


# ---- §4 costs / R -----------------------------------------------------------

def test_gross_net_and_maker_r():
    m = es.cost_models(CFG)
    legs = ((102.0, 1.0, "TP"),)
    r = es.trade_rs("LONG", 100.0, 99.0, legs, 0, 2 * M15, m)
    assert r["gross_r"] == pytest.approx(2.0)
    assert r["net_r"] < r["net05_r"] < r["gross_r"]
    ts = pd.Timestamp(2 * M15, unit="ms")
    full = trade_net_r("LONG", 100.0, 99.0, [(102.0, 1.0, "TP", ts)], pd.Timestamp(0, unit="ms"),
                       CostModel(0.07, 0.01, SlippageConfig(0.02, 0.10, 0.05)))
    assert r["net_r"] == pytest.approx(full)
    no_slip = trade_net_r("LONG", 100.0, 99.0, [(102.0, 1.0, "TP", ts)],
                          pd.Timestamp(0, unit="ms"),
                          CostModel(0.07, 0.01, SlippageConfig(0.0, 0.10, 0.05)))
    assert r["maker_r"] == pytest.approx(no_slip + (0.07 - 0.02) / 100 * 100.0 / 1.0)


def test_be_leg_and_alt_commission_model():
    m = es.cost_models(CFG)
    assert m["net05"].commission_pct == 0.05 and m["net"].commission_pct == 0.07
    assert m["gross"].commission_pct == 0.0 and m["gross"].slippage.sl_slip_pct == 0.0
    r = es.trade_rs("LONG", 100.0, 99.0, ((102.0, 0.5, "TP"), (None, 0.5, "BE")), 0, M15, m)
    assert r["gross_r"] == pytest.approx(1.0)


def test_cost_bucket_and_ex_ante_cost():
    assert [es.cost_bucket(x) for x in (0.05, 0.10, 0.15, 0.30, 0.9)] == \
        ["<0.10", "0.10-0.15", "0.15-0.30", ">=0.30", ">=0.30"]
    assert es.ex_ante_cost_r(100.0, 1.0, es.cost_models(CFG)["net"]) == \
        pytest.approx((2 * 0.07 + 0.02 + 0.10) / 100 * 100.0)


# ---- §6 tags ----------------------------------------------------------------

def test_sweep_tag_uses_last_confirmed_pivot():
    e = ev("LONG", t=120, ob_idx=100, top=96, bot=95)
    assert es.sweep_tag(e, [(20, 97.0), (60, 94.0)], [], 50)        # pivot 60 confirmed at 110
    assert not es.sweep_tag(e, [(40, 94.0)], [], 50)
    assert not es.sweep_tag(e, [], [], 50)
    s = ev("SHORT", t=120, ob_idx=100, top=106, bot=105)
    assert es.sweep_tag(s, [], [(30, 105.5)], 50)


def test_session_of():
    hour = 3_600_000
    assert [es.session_of(h * hour) for h in (0, 6, 7, 11, 12, 19, 20, 23)] == \
        ["asia", "asia", "london", "london", "ny", "ny", "late", "late"]


def test_excursions_in_r():
    b = bars([(100, 103, 99.5, 101), (101, 101.5, 99.2, 100), (100, 102, 99.8, 101)])
    assert es.excursions("LONG", 100.0, 1.0, b, 0, 2) == pytest.approx((2.0, 0.8))
    assert es.excursions("LONG", 100.0, 1.0, b, 0, 0) == pytest.approx((0.0, 0.5))


# ---- events -----------------------------------------------------------------

def _ob(top, bot, idx, bias="BULL"):
    return lx.LuxOrderBlock(top, bot, idx, "", bias, False, idx + 5)


def test_choch_events_dedupe_and_counts():
    ob = _ob(105, 100, 3)
    brks = [lx.LuxBreak("CHoCH", "BULL", 1, 0, 8, "", False, ob),
            lx.LuxBreak("CHoCH", "BULL", 1, 0, 9, "", True, _ob(105, 100, 3)),
            lx.LuxBreak("BOS", "BULL", 1, 0, 10, "", False, _ob(106, 101, 4)),
            lx.LuxBreak("CHoCH", "BEAR", 1, 0, 11, "", False, None),
            lx.LuxBreak("CHoCH", "BEAR", 1, 0, 12, "", True, _ob(107, 104, 10, "BEAR"))]
    events, counts = es.choch_events(brks)
    assert [(e.direction, e.t) for e in events] == [("LONG", 8), ("SHORT", 12)]
    assert counts == {"choch": 4, "no_ob": 1, "duplicate": 1, "events": 2}


def test_overlap_rate():
    rows = [{"symbol": "X", "fill_idx": 0, "exit_idx": 10},
            {"symbol": "X", "fill_idx": 5, "exit_idx": 15},
            {"symbol": "X", "fill_idx": 20, "exit_idx": 30},
            {"symbol": "Y", "fill_idx": 0, "exit_idx": 30}]
    assert es.overlap_rate(rows) == pytest.approx(0.5)
    assert es.overlap_rate([]) == 0.0


# ---- §5 pre-gate ------------------------------------------------------------

DAY = 86_400_000


def _rows(gross_list, days=None, nsym=10):
    out = []
    for i, g in enumerate(gross_list):
        d = (i % 300) if days is None else days[i]
        out.append({"symbol": f"S{i % nsym}", "gross_r": g, "fill_ms": d * DAY})
    return out


SYMS = [f"S{i}" for i in range(10)]


def _alt(n, hi=1.5, lo=-0.5):
    return [hi if i % 2 == 0 else lo for i in range(n)]


def test_pregate_pass():
    rows = _rows([1.5 if (i // 10) % 2 == 0 else -0.5 for i in range(260)])
    res = es.pregate(rows, _rows([0.0] * 50), SYMS)
    assert res["verdict"] == "PASS", res
    assert all(c["passed"] for c in res["criteria"].values()) and len(res["criteria"]) == 5


def test_pregate_fails_each_criterion():
    good = [1.5 if (i // 10) % 2 == 0 else -0.5 for i in range(260)]
    ctrl = _rows([0.0] * 50)
    low_mean = es.pregate(_rows([0.6 if (i // 10) % 2 == 0 else -0.2 for i in range(260)]),
                          ctrl, SYMS)
    assert not low_mean["criteria"]["mean_gross_r"]["passed"]
    few = es.pregate(_rows(good[:199]), ctrl, SYMS)
    assert not few["criteria"]["n"]["passed"] and few["verdict"] == "FAIL"
    sym = es.pregate(_rows(good, nsym=5), ctrl, SYMS)
    assert not sym["criteria"]["positive_symbols"]["passed"]
    beat = es.pregate(_rows(good), _rows([0.6] * 50), SYMS)
    assert not beat["criteria"]["beats_control"]["passed"]
    none_ctrl = es.pregate(_rows(good), [], SYMS)
    assert not none_ctrl["criteria"]["beats_control"]["passed"]
    two_days = [5.0] * 100 + [-4.0] * 110
    lb = es.pregate(_rows(two_days, days=[0] * 100 + [1] * 110), ctrl, SYMS)
    c = lb["criteria"]
    assert c["mean_gross_r"]["passed"] and c["n"]["passed"] and c["positive_symbols"]["passed"]
    assert not c["bootstrap_lb"]["passed"] and lb["verdict"] == "FAIL"


def test_family_verdict():
    assert es.family_verdict({"A": {"verdict": "FAIL"}, "B": {"verdict": "PASS"}}) == "PASS"
    assert es.family_verdict({"A": {"verdict": "FAIL"}}).startswith("CLOSED")


# ---- end-to-end on synthetic data -------------------------------------------

def _walk(n, seed, freq):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.003, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.003, n))
    idx = pd.date_range("2025-05-20", periods=n, freq=freq)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1.0}, index=idx)


def test_study_symbol_end_to_end_is_consistent_and_causal():
    df15 = _walk(4000, 1, "15min")
    df4 = df15.resample("4h").agg({"open": "first", "high": "max", "low": "min",
                                   "close": "last", "volume": "sum"})
    cfg = {**CFG, "smc_v2": {"luxalgo": {"swing_length": 10, "internal_length": 5,
                                         "atr_length": 20}}}
    start, end = es.parse_date_ms("2025-05-22"), es.parse_date_ms("2025-06-30")
    out = es.study_symbol("X/USDT", df15, df4, cfg, start, end)
    n_ev = out["counts"]["events"]
    assert n_ev > 0 and out["controls"]
    assert any(r["status"] == "filled" and r["gross_r"] is not None for r in out["rows"])
    for v in es.VARIANTS:
        vr = [r for r in out["rows"] if r["variant"] == v]
        assert len(vr) == n_ev
    for r in out["rows"]:
        assert r["break_ms"] >= start
        if r["status"] == "filled" and r["reason"] != "UNRESOLVED":
            assert r["exit_close_ms"] <= end and r["gross_r"] is not None
    rep = es.build_report({"symbols": ["X/USDT"]}, out["rows"], out["controls"],
                          out["counts"], ["X/USDT"])
    assert set(rep["variants"]) == set(es.VARIANTS) and "family_verdict" in rep
    for v, vr in rep["variants"].items():
        f = vr["funnel"]
        assert f["invalid_ob"] + f["valid_ob"] == n_ev
    json.dumps(rep, default=str)
    assert es.render_markdown(rep).startswith("# CHoCH")
