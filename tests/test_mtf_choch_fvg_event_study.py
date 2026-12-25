"""1h bias -> 15m zone -> 5m/3m CHoCH -> FVG retracement event study
(pre-registered spec docs/research/2026-12-24-mtf-choch-fvg-spec.md)."""
import numpy as np
import pytest

from engine.smc_v2 import luxalgo as lx
from tools import choch_ob_event_study as es
from tools import mtf_choch_fvg_event_study as ms

M5 = 300_000
CFG = {"backtest": {"commission_pct": 0.07, "funding_pct_per_8h": 0.01,
                    "entry_slip_pct": 0.02, "sl_slip_pct": 0.10, "exit_slip_pct": 0.05}}


def bars(rows, tf_ms=M5):
    a = np.array(rows, dtype=float)
    return es.Bars(o=a[:, 0], h=a[:, 1], l=a[:, 2], c=a[:, 3],
                   open_ms=np.arange(len(a), dtype=np.int64) * tf_ms, tf_ms=tf_ms)


def flat(n, px=100.0, rng=0.1):
    return [(px, px + rng, px - rng, px)] * n


def brk(direction, idx, pivot_idx, kind="CHoCH", internal=True):
    return lx.LuxBreak(kind, direction, 1.0, pivot_idx, idx, "", internal, None)


def zones(*z):
    """(top, bot, known_ms, mit_ms, bull, kind)"""
    return ms.Zones(*(np.array([x[i] for x in z], dtype=t)
                      for i, t in enumerate((float, float, np.int64, np.int64, bool, object))))


NEVER = ms.NEVER


# ---- §1.1-§1.3 events ------------------------------------------------------------

def test_events_keep_only_choch_in_the_1h_direction_with_the_pre_break_extreme():
    rows = flat(20)
    rows[12] = (100, 100.1, 98.0, 99.0)      # the low before the bullish CHoCH
    rows[14] = (99, 99.2, 98.5, 99.0)
    b = bars(rows)
    h1_close, h1_dirs = np.array([0], dtype=np.int64), [lx.BULL]
    breaks = [brk(lx.BULL, 16, 10), brk(lx.BEAR, 17, 11), brk(lx.BULL, 18, 10, kind="BOS")]
    ev, counts = ms.ltf_events(breaks, b, h1_close, h1_dirs, first_t=0)
    assert [(e.direction, e.t, e.ext_idx, e.ext) for e in ev] == [("LONG", 16, 12, 98.0)]
    assert counts == {"choch": 2, "not_aligned": 1, "duplicate": 0, "events": 1}


def test_events_short_uses_the_highest_high_and_dedupes_on_the_extreme():
    rows = flat(20)
    rows[9] = (100, 103.0, 99.9, 100)
    b = bars(rows)
    h1 = (np.array([0], dtype=np.int64), [lx.BEAR])
    breaks = [brk(lx.BEAR, 12, 8), brk(lx.BEAR, 15, 9)]
    ev, counts = ms.ltf_events(breaks, b, *h1, first_t=0)
    assert [(e.direction, e.t, e.ext_idx, e.ext) for e in ev] == [("SHORT", 12, 9, 103.0)]
    assert counts["duplicate"] == 1


def test_events_need_a_1h_break_closed_by_the_trigger_close_and_respect_first_t():
    b = bars(flat(20))
    late = (np.array([17 * M5 + 1], dtype=np.int64), [lx.BULL])
    assert ms.ltf_events([brk(lx.BULL, 16, 10)], b, *late, first_t=0)[0] == []
    on_time = (np.array([17 * M5], dtype=np.int64), [lx.BULL])
    assert len(ms.ltf_events([brk(lx.BULL, 16, 10)], b, *on_time, first_t=0)[0]) == 1
    assert ms.ltf_events([brk(lx.BULL, 16, 10)], b, *on_time, first_t=17)[0] == []


# ---- §1.4 15m zone ---------------------------------------------------------------

Z = (99.0, 97.5, 1000, NEVER, True, "OB")


@pytest.mark.parametrize("zone, ext, expected", [
    (Z, 98.0, "OB"),
    (Z, 97.4, None),                                   # below the zone
    (Z, 99.1, None),                                   # did not reach the zone
    ((99.0, 97.5, 5001, NEVER, True, "OB"), 98.0, None),   # known only after the extreme bar opened
    ((99.0, 97.5, 1000, 9000, True, "OB"), 98.0, None),    # mitigated by the decision
    ((99.0, 97.5, 1000, 9001, True, "OB"), 98.0, "OB"),    # mitigated later
    ((99.0, 97.5, 1000, NEVER, False, "OB"), 98.0, None),  # bearish zone for a LONG
])
def test_zone_must_hold_the_extreme_be_known_before_it_and_be_live(zone, ext, expected):
    assert ms.zone_kind("LONG", ext, 5000, 9000, zones(zone)) == expected


def test_zone_kind_reports_both_and_handles_short():
    z = zones((99.0, 97.5, 0, NEVER, False, "OB"), (98.5, 98.0, 0, NEVER, False, "FVG"))
    assert ms.zone_kind("SHORT", 98.2, 5000, 9000, z) == "OB+FVG"
    assert ms.zone_kind("SHORT", 98.8, 5000, 9000, z) == "OB"


# ---- §1.5 entry FVG --------------------------------------------------------------

def fv(*f):
    """(top, bot, idx, mitigated_idx, bull)"""
    return es.Fvgs(*(np.array([x[i] for x in f], dtype=t)
                     for i, t in enumerate((float, float, np.int64, np.int64, bool))))


def test_entry_fvg_is_the_newest_live_one_between_the_extreme_and_the_break():
    f = fv((99.0, 98.8, 11, -1, True),     # at/before the extreme bar: no
           (99.4, 99.2, 13, -1, True),
           (99.8, 99.6, 15, -1, True),     # newest in (12, 16]
           (99.9, 99.7, 17, -1, True),     # after the break bar: no
           (99.5, 99.3, 14, -1, False))    # bearish
    assert ms.entry_fvg("LONG", 12, 16, f) == (99.8, 99.6)


def test_entry_fvg_skips_one_mitigated_by_the_decision_bar():
    f = fv((99.4, 99.2, 13, -1, True), (99.8, 99.6, 15, 17, True))
    assert ms.entry_fvg("LONG", 12, 16, f) == (99.4, 99.2)
    f = fv((99.8, 99.6, 15, 18, True))
    assert ms.entry_fvg("LONG", 12, 16, f) == (99.8, 99.6)
    assert ms.entry_fvg("SHORT", 12, 16, f) is None


# ---- §1.6-§1.8 plan --------------------------------------------------------------

def test_plan_long_and_short_fixed_two_r():
    assert ms.plan("LONG", ext=98.0, fvg=(99.8, 99.6)) == pytest.approx(
        (99.8, 98.0 * 0.998, 99.8 + 2 * (99.8 - 98.0 * 0.998)))
    assert ms.plan("SHORT", ext=103.0, fvg=(101.4, 101.0)) == pytest.approx(
        (101.0, 103.0 * 1.002, 101.0 - 2 * (103.0 * 1.002 - 101.0)))


def test_liquidity_target_is_the_nearest_known_untaken_pivot_at_least_1_8r_away():
    piv = ms.Pivots(price=np.array([101.0, 102.0, 103.0, 104.0]),
                    known_ms=np.array([0, 0, 0, 9001], dtype=np.int64),
                    taken_ms=np.array([NEVER, 5000, NEVER, NEVER], dtype=np.int64))
    # entry 100, risk 1: 101 is under 1.8R, 102 was taken, 104 is not known yet
    assert ms.liquidity_target("LONG", 100.0, 1.0, piv, 9000) == 103.0
    assert ms.liquidity_target("LONG", 100.0, 2.0, piv, 9000) is None
    low = ms.Pivots(price=np.array([99.0, 97.0]), known_ms=np.zeros(2, dtype=np.int64),
                    taken_ms=np.full(2, NEVER, dtype=np.int64))
    assert ms.liquidity_target("SHORT", 100.0, 1.0, low, 9000) == 97.0


def test_pivot_table_marks_known_and_taken_times():
    rows = flat(8, 100.0)
    rows[5] = (100, 101.5, 99.9, 100)       # takes the 101.0 high pivot
    b = bars(rows, tf_ms=900_000)
    p = ms.pivot_table([(1, 101.0), (2, 102.0)], b, swing_length=2, high=True)
    assert list(p.known_ms) == [4 * 900_000, 5 * 900_000]
    assert list(p.taken_ms) == [6 * 900_000, NEVER]


# ---- §1.9 fill -------------------------------------------------------------------

def test_fill_starts_after_the_decision_bar_and_target_first_cancels():
    rows = flat(12, 100.0)
    rows[3] = (100, 100.1, 99.0, 100)       # decision bar itself: ignored
    rows[6] = (100, 100.1, 99.4, 100)
    b = bars(rows)
    assert ms.simulate_fill("LONG", 99.5, 103.0, b, t1=3, window=5) == ("filled", 6)
    assert ms.simulate_fill("LONG", 99.5, 103.0, b, t1=3, window=2) == ("expired", -1)
    rows[5] = (100, 103.0, 99.9, 100)
    assert ms.simulate_fill("LONG", 99.5, 103.0, bars(rows), t1=3, window=5) == ("ran_away", 5)
    assert ms.simulate_fill("LONG", 99.0, 103.0, bars(flat(5)), t1=3, window=5) == ("pending", -1)


# ---- rows, control, gate ---------------------------------------------------------

def _ctx(rows, zone=Z, fvgs=None):
    b = bars(rows)
    piv = ms.Pivots(np.array([]), np.array([], dtype=np.int64), np.array([], dtype=np.int64))
    return ms.Ctx("S0", b, fvgs or fv((99.8, 99.6, 15, -1, True)), zones(zone), piv, piv,
                  es.cost_models(CFG), fill_bars=48, timeout_bars=192, control_bars=2016)


def test_variant_rows_fill_then_take_profit_and_d_ignores_the_zone():
    rows = flat(60, 100.5)
    rows[12] = (100, 100.1, 98.0, 99.0)
    rows[20] = (100.5, 100.6, 99.7, 100.4)          # fills the 99.8 limit
    rows[30] = (100.5, 104.0, 100.4, 103.9)         # 2R target = 99.8 + 2 * 1.996
    ev = ms.LtfEvent("LONG", 16, 12, 98.0, True)
    ctx = _ctx(rows)
    a = ms.variant_row(ev, "A", ctx)
    assert (a["status"], a["reason"], a["fill_idx"]) == ("filled", "TP", 20)
    assert a["gross_r"] == pytest.approx(2.0)
    assert a["tags"]["zone"] == "OB" and a["net_r"] < a["gross_r"]
    no_zone = _ctx(rows, zone=(97.0, 96.0, 1000, NEVER, True, "OB"))
    assert ms.variant_row(ev, "A", no_zone)["status"] == "no_zone"
    assert ms.variant_row(ev, "D", no_zone)["status"] == "filled"
    assert ms.variant_row(ev, "B", ctx)["status"] == "no_target"
    assert ms.variant_row(ev, "A", _ctx(rows, fvgs=fv((99.8, 99.6, 11, -1, True))))["status"] == "no_fvg"


def test_control_enters_at_the_close_a_week_earlier_with_the_same_geometry():
    rows = flat(2100, 100.0)
    a = {"symbol": "S0", "variant": "A", "direction": "LONG", "entry": 100.0, "sl": 99.0,
         "tp": 102.0, "fill_idx": 2050}
    b = bars(rows)
    c = ms.control_trade(a, b, es.cost_models(CFG), lookback=2016, timeout=10)
    assert (c["entry"], c["sl"], c["tp"], c["reason"]) == (100.0, 99.0, 102.0, "TIMEOUT")
    assert ms.control_trade({**a, "fill_idx": 2015}, b, es.cost_models(CFG), 2016, 10) is None


def test_pregate_adds_the_net_criterion():
    day = 86_400_000
    rows = [{"symbol": f"S{i % 10}", "gross_r": 0.5, "net_r": -0.1, "fill_ms": i * day}
            for i in range(250)]
    ctrl = [{"symbol": "S0", "gross_r": 0.0, "net_r": 0.0, "fill_ms": 0}]
    g = ms.pregate(rows, ctrl, [f"S{i}" for i in range(10)])
    assert g["verdict"] == "FAIL"
    assert [k for k, c in g["criteria"].items() if not c["passed"]] == ["mean_net_r"]
    ok = ms.pregate([{**r, "net_r": 0.1} for r in rows], ctrl, [f"S{i}" for i in range(10)])
    assert ok["verdict"] == "PASS"
