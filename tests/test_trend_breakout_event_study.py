"""Non-SMC Donchian trend breakout event study (pre-registered spec
docs/research/2026-12-06-trend-breakout-spec.md; shared simulation / cost / statistics
machinery from tools/choch_ob_event_study.py, reused here)."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tools import choch_ob_event_study as es
from tools import trend_breakout_event_study as ts

H4 = 4 * 3_600_000
DAY = 86_400_000
REPO = Path(__file__).resolve().parent.parent
CFG = {"backtest": {"commission_pct": 0.07, "funding_pct_per_8h": 0.01,
                    "entry_slip_pct": 0.02, "sl_slip_pct": 0.10, "exit_slip_pct": 0.05}}
SYMS = [f"S{i}" for i in range(10)]
MODELS = es.cost_models(CFG)


def bars(rows, tf_ms=DAY, t0=0):
    a = np.array(rows, dtype=float)
    return es.Bars(o=a[:, 0], h=a[:, 1], l=a[:, 2], c=a[:, 3],
                   open_ms=t0 + np.arange(len(a), dtype=np.int64) * tf_ms, tf_ms=tf_ms)


def flat(n, px=100.0, rng=0.5):
    return [(px, px + rng, px - rng, px)] * n


# ---- spec §0 / §2 constants ------------------------------------------------------------

def test_family_constants_pin_the_preregistration():
    assert ts.FAMILY == "trend-donchian-atr_10sym_IS-2021-03-01_2023-08-31"
    assert ts.SPEC_PATH == "docs/research/2026-12-06-trend-breakout-spec.md"
    assert (REPO / ts.SPEC_PATH).is_file()
    assert (ts.IS_START, ts.IS_END, ts.SEEN_END) == ("2021-03-01", "2023-08-31", "2026-06-08")
    assert ts.HOLDOUT_START == "2026-06-08"
    assert {v: (x.tf, x.tf_ms, x.channel, x.timeout) for v, x in ts.VARIANTS.items()} == {
        "T1": ("1d", DAY, 20, 40), "T2": ("1d", DAY, 55, 60), "T3": ("4h", H4, 120, 240)}
    assert ts.VARIANT_IDS == ("T1", "T2", "T3") and ts.VARIANTS_K == 3
    assert (ts.ATR_LEN, ts.SL_ATR_MULT, ts.TARGET_R) == (14, 2.0, 3.0)
    assert (ts.MIN_TRADES, ts.CONTROL_MARGIN_R, ts.SPEC_COMMISSION_PCT) == (100, 0.10, 0.07)
    assert (es.MIN_GROSS_MEAN_R, es.MIN_POSITIVE_SYMBOLS, es.ALT_COMMISSION_PCT) == \
        (0.25, 6, 0.05)
    assert ts.BOOTSTRAP_LEVEL == pytest.approx(0.05 / 3)


def test_docstring_usage_uses_generic_paths():
    doc = ts.__doc__
    assert "--cache-dir cache/ohlcv" in doc and "--out out/" in doc
    assert "--start 2021-03-01 --end 2023-08-31" in doc
    for bad in ("C:", "/tmp", "Users", "\\\\"):
        assert bad not in doc


def test_closed_tool_exit_timeout_default_is_unchanged():
    b = bars(flat(400))
    assert es.simulate_exit("LONG", 100.0, 90.0, 130.0, None, b, 5, fill_bar=False).idx == 197
    ex = es.simulate_exit("LONG", 100.0, 90.0, 130.0, None, b, 5, fill_bar=False,
                          timeout_bars=40)
    assert ex.reason == "TIMEOUT" and ex.idx == 45 and ex.legs == ((100.0, 1.0, "SL"),)


# ---- §1.1 causal Donchian breakout --------------------------------------------------------

def _chan(n=30, N=5):
    rows = flat(n)
    return rows, N


def test_channel_excludes_bar_t_and_needs_a_strict_break():
    rows, N = _chan()
    rows[20] = (100.0, 101.2, 99.5, 100.5)        # channel high of bar 22 (bars 17..21)
    rows[22] = (100.0, 101.5, 99.5, 101.3)        # 101.3 > 101.2 -> LONG
    rows[23] = (100.0, 102.0, 99.5, 101.5)        # 101.5 == max(h[18..22]) -> no signal
    rows[24] = (100.0, 99.6, 98.0, 99.4)          # 99.4 < min(l[19..23]) = 99.5 -> SHORT
    b = bars(rows)
    sig, ok = ts.signals(b, np.ones(len(rows)), N)
    assert sig[22] == 1 and sig[23] == 0 and sig[24] == -1
    assert ok[5] and not ok[4]                     # t - N .. t - 1 needs t >= N
    assert not sig[:22].any()


def test_bar_t_own_high_does_not_count_in_its_channel():
    rows, N = _chan()
    rows[22] = (100.0, 105.0, 99.5, 100.6)        # own high 105 is not in the channel
    sig, _ = ts.signals(bars(rows), np.ones(len(rows)), N)
    assert sig[22] == 1


def test_no_signal_without_atr_history_or_zero_atr():
    rows, N = _chan()
    rows[8] = (100.0, 101.0, 99.5, 100.9)
    atr = np.ones(len(rows))
    atr[8] = np.nan
    sig, ok = ts.signals(bars(rows), atr, N)
    assert sig[8] == 0 and not ok[8]
    atr[8] = 0.0
    sig, ok = ts.signals(bars(rows), atr, N)
    assert sig[8] == 0 and not ok[8]


# ---- §1.2-§1.5 trade geometry and exits ------------------------------------------------

def test_long_trade_geometry_and_tp_from_t_plus_1():
    rows = flat(200)
    rows[10] = (100.0, 200.0, 50.0, 100.0)        # entry bar spans SL and TP: never an exit
    rows[13] = (100.0, 106.1, 99.5, 106.0)        # TP = 100 + 3 x 2 x 1.0 = 106
    r = ts.open_trade("X", bars(rows), np.ones(200), 10, "LONG", "T1", MODELS)
    assert r["entry"] == 100.0 and r["sl"] == 98.0 and r["tp"] == 106.0
    assert r["target_r"] == pytest.approx(3.0) and r["fill_idx"] == 10
    assert r["fill_ms"] == 11 * DAY and r["signal_ms"] == 10 * DAY
    assert r["reason"] == "TP" and r["exit_idx"] == 13 and r["gross_r"] == pytest.approx(3.0)
    assert r["holding_bars"] == 3 and "maker_r" not in r
    assert r["net_r"] < r["net05_r"] < r["gross_r"]


def test_short_trade_geometry_and_same_bar_sl_first():
    rows = flat(200)
    rows[12] = (100.0, 104.5, 93.0, 100.0)        # SL 104 and TP 94 in one bar -> SL
    r = ts.open_trade("X", bars(rows), np.full(200, 2.0), 10, "SHORT", "T1", MODELS)
    assert r["sl"] == 104.0 and r["tp"] == 88.0
    rows[12] = (100.0, 104.5, 87.0, 100.0)
    r = ts.open_trade("X", bars(rows), np.full(200, 2.0), 10, "SHORT", "T1", MODELS)
    assert r["reason"] == "SL" and r["exit_idx"] == 12 and r["gross_r"] == pytest.approx(-1.0)


@pytest.mark.parametrize("vid,timeout", [("T1", 40), ("T2", 60), ("T3", 240)])
def test_timeout_per_variant_at_bar_close_as_sl_leg(vid, timeout):
    rows = flat(400)
    rows[10 + timeout] = (100.0, 100.5, 99.5, 100.4)
    tf = ts.VARIANTS[vid].tf_ms
    r = ts.open_trade("X", bars(rows, tf), np.ones(400), 10, "LONG", vid, MODELS)
    assert r["reason"] == "TIMEOUT" and r["exit_idx"] == 10 + timeout
    assert r["gross_r"] == pytest.approx(0.2) and r["holding_bars"] == timeout


def test_unresolved_when_data_ends_first():
    r = ts.open_trade("X", bars(flat(30)), np.ones(30), 10, "LONG", "T1", MODELS)
    assert r["reason"] == "UNRESOLVED" and r["gross_r"] is None and r["exit_idx"] is None


def test_tags_session_only_on_4h_and_year_from_entry_bar_open():
    t0 = es.parse_date_ms("2021-12-31")
    r1 = ts.open_trade("X", bars(flat(80), DAY, t0), np.ones(80), 0, "LONG", "T1", MODELS)
    assert r1["tags"]["year"] == 2021 and "session" not in r1["tags"]
    assert set(r1["tags"]) == {"direction", "control_match", "year", "exit_reason"}
    r3 = ts.open_trade("X", bars(flat(300), H4, t0), np.ones(300), 1, "SHORT", "T3", MODELS)
    assert r3["tags"]["session"] == es.session_of(t0 + 2 * H4) == "london"
    assert r3["tags"]["direction"] == "SHORT" and r3["tags"]["exit_reason"] == "TIMEOUT"


# ---- §1.6 one open trade per symbol per variant ---------------------------------------

def test_one_open_trade_signals_skipped_until_after_the_exit_bar():
    rows = flat(120)
    up = [(100.0 + i, 101.0 + i, 99.9 + i, 100.9 + i) for i in range(5)]
    rows[30:35] = up                               # LONG signals at 30..34
    rows[33] = (103.0, 104.0, 95.0, 103.9)         # bar 33: SL of the bar-30 trade (100.9-2)
    b = bars(rows)
    trades, ctrl, counts = ts.run_variant("X", b, np.ones(120), "T1", 0, MODELS)
    assert [r["fill_idx"] for r in trades] == [30, 34]
    assert trades[0]["exit_idx"] == 33
    assert counts["skipped_open"] == 3             # 31, 32 and the exit bar 33
    assert counts["signals"] == counts["skipped_open"] + len(trades)
    assert len(ctrl) == 2 and [c["fill_idx"] for c in ctrl] == [30, 34]


def test_unresolved_trade_blocks_all_later_signals_and_window_start():
    rows = flat(60)
    rows[30] = (100.0, 101.0, 99.9, 100.9)
    rows[40] = (100.0, 102.5, 99.9, 102.0)        # LONG; inside the bar-30 trade's SL / TP
    trades, _, counts = ts.run_variant("X", bars(rows), np.ones(60), "T1", 31, MODELS)
    assert [r["fill_idx"] for r in trades] == [40]
    trades, _, counts = ts.run_variant("X", bars(rows), np.ones(60), "T1", 0, MODELS)
    assert [r["fill_idx"] for r in trades] == [30] and trades[0]["reason"] == "UNRESOLVED"
    assert counts["skipped_open"] == 1 and counts["bars"] == 60 and counts["no_history"] == 20


# ---- §3 control arm ---------------------------------------------------------------------

def test_control_direction_is_sha256_first_byte_parity_of_entry_bar_open():
    for sym, ms in (("BTC/USDT", 0), ("ETH/USDT", 1_614_556_800_000), ("X", 7)):
        h = hashlib.sha256(f"{ts.FAMILY}|{sym}|{ms}".encode()).digest()[0]
        assert ts.control_direction(sym, ms) == ("LONG" if h % 2 == 0 else "SHORT")
    dirs = {ts.control_direction("X", k * DAY) for k in range(40)}
    assert dirs == {"LONG", "SHORT"}


def test_control_keeps_entry_bar_e_d_and_3r_with_its_own_direction():
    rows = flat(200)
    b = bars(rows)
    t = next(k for k in range(10, 200) if ts.control_direction("X", k * DAY) == "SHORT")
    r = ts.open_trade("X", b, np.ones(200), t, "LONG", "T1", MODELS)
    c = ts.control_trade(r, b, MODELS, "T1")
    assert r["tags"]["control_match"] is False
    assert c["variant"] == "CONTROL_T1" and c["direction"] == "SHORT"
    assert (c["fill_idx"], c["fill_ms"], c["entry"]) == (t, r["fill_ms"], r["entry"])
    assert c["sl"] == 102.0 and c["tp"] == 94.0 and c["target_r"] == pytest.approx(3.0)
    assert c["reason"] == "TIMEOUT" and c["exit_idx"] == t + 40 and "maker_r" not in c
    t2 = next(k for k in range(10, 200) if ts.control_direction("X", k * DAY) == "LONG")
    r2 = ts.open_trade("X", b, np.ones(200), t2, "LONG", "T1", MODELS)
    c2 = ts.control_trade(r2, b, MODELS, "T1")
    assert r2["tags"]["control_match"] is True
    assert {k: c2[k] for k in ("entry", "sl", "tp", "gross_r", "net_r")} == \
        {k: r2[k] for k in ("entry", "sl", "tp", "gross_r", "net_r")}


# ---- §4 costs ---------------------------------------------------------------------------

def test_costs_are_canonical_taker_entry_funding_from_entry_close():
    rows = flat(200)
    rows[13] = (100.0, 106.1, 99.5, 106.0)
    r = ts.open_trade("X", bars(rows), np.ones(200), 10, "LONG", "T1", MODELS)
    op, cl = pd.Timestamp(11 * DAY, unit="ms"), pd.Timestamp(14 * DAY, unit="ms")
    legs = [(106.0, 1.0, "TP", cl)]
    assert r["net_r"] == pytest.approx(es.trade_net_r("LONG", 100.0, 98.0, legs, op,
                                                      MODELS["net"]))
    assert r["net05_r"] == pytest.approx(es.trade_net_r("LONG", 100.0, 98.0, legs, op,
                                                        MODELS["net05"]))


def test_config_commission_must_be_the_spec_level():
    ts.check_costs(CFG)
    with pytest.raises(ts.ConfigError):
        ts.check_costs({"backtest": {**CFG["backtest"], "commission_pct": 0.05}})


# ---- §5 pre-gate --------------------------------------------------------------------------

def _res(gross, nsym=10, variant="T1", net_shift=-0.3):
    tags = {k: "x" for k in ts.TAG_KEYS_4H}
    return [{"symbol": f"S{i % nsym}", "variant": variant, "status": "filled",
             "reason": "TP" if g > 0 else "SL", "fill_idx": i, "exit_idx": i + 1,
             "holding_bars": 1, "gross_r": g, "net_r": g + net_shift,
             "net05_r": g + net_shift / 2, "mfe_r": 1.0, "mae_r": 0.5, "tags": tags,
             "fill_ms": (i % 300) * DAY} for i, g in enumerate(gross)]


def _good(n):
    return [1.5 if (i // 10) % 2 == 0 else -0.5 for i in range(n)]


def test_pregate_control_margin_is_point_10r():
    rows = _res(_good(120))                        # gross mean 0.5
    crit = ts.pregate(rows, _res([0.39] * 30), SYMS)["criteria"]["beats_control"]
    assert crit["passed"] and "+ 0.1" in crit["rule"]
    crit = ts.pregate(rows, _res([0.41] * 30), SYMS)["criteria"]["beats_control"]
    assert not crit["passed"]
    assert not ts.pregate(rows, [], SYMS)["criteria"]["beats_control"]["passed"]


def test_pregate_requires_positive_net_mean_at_config_commission():
    ctrl = _res([0.0] * 30)
    pg = ts.pregate(_res(_good(120), net_shift=-0.3), ctrl, SYMS)
    assert pg["criteria"]["net_mean_r"]["passed"] and pg["verdict"] == "PASS"
    pg = ts.pregate(_res(_good(120), net_shift=-0.5), ctrl, SYMS)
    assert pg["criteria"]["net_mean_r"]["value"] == pytest.approx(0.0)
    assert not pg["criteria"]["net_mean_r"]["passed"] and pg["verdict"] == "FAIL"


def test_pregate_n_excludes_unresolved_and_zero_trade_symbol_is_not_positive():
    ctrl = _res([0.0] * 30)
    rows = _res(_good(99)) + [{"symbol": "S0", "variant": "T1", "status": "filled",
                               "reason": "UNRESOLVED", "gross_r": None, "fill_ms": 0}] * 5
    pg = ts.pregate(rows, ctrl, SYMS)
    assert pg["criteria"]["n"]["value"] == 99 and pg["verdict"] == "FAIL"
    pg = ts.pregate(_res(_good(200), nsym=5), ctrl, SYMS)
    assert pg["criteria"]["positive_symbols"]["value"] == 5
    assert not pg["criteria"]["positive_symbols"]["passed"]
    assert set(pg["criteria"]) == {"mean_gross_r", "n", "positive_symbols", "beats_control",
                                   "bootstrap_lb", "net_mean_r"}


def test_bootstrap_level_is_alpha_over_three(monkeypatch):
    seen = []

    def spy(opened, r, level, samples, seed):
        seen.append((level, samples, seed))
        return 0.1

    monkeypatch.setattr(es, "day_bootstrap_lb", spy)
    ts.pregate(_res(_good(120)), _res([0.0] * 30), SYMS)
    ts.summarize(_res(_good(120)))
    assert [s[0] for s in seen] == [pytest.approx(0.05 / 3)] * 2
    assert seen[0][1:] == (es.BOOTSTRAP_SAMPLES, es.BOOTSTRAP_SEED)


def test_summarize_has_no_maker_line_and_finite_pf():
    m = ts.summarize(_res([1.0] * 10))
    assert m["pf_gross"] == 999.0 and "mean_maker_net_r" not in m
    json.dumps(m, allow_nan=False)


def test_holding_distribution():
    rows = [{**r, "holding_bars": h} for r, h in zip(_res([1.0] * 4), (1, 2, 3, 10))]
    h = ts.holding_distribution(rows)
    assert h["n"] == 4 and h["min"] == 1 and h["max"] == 10 and h["p50"] == 2.5
    assert ts.holding_distribution([]) == {"n": 0}


# ---- §0 window guards ---------------------------------------------------------------------

def test_window_guards():
    ms = es.parse_date_ms
    ts.check_window(ms("2021-03-01"), ms("2023-08-31"), open_holdout=False)
    ts.check_window(ms("2022-01-01"), ms("2022-06-01"), open_holdout=False)
    with pytest.raises(ts.WindowError):
        ts.check_window(ms("2021-02-28"), ms("2022-01-01"), open_holdout=False)
    with pytest.raises(ts.WindowError):
        ts.check_window(ms("2022-01-01"), ms("2022-01-01"), open_holdout=False)
    for end in ("2023-08-31T01:00", "2024-06-01", "2026-06-08"):
        for oh in (False, True):
            with pytest.raises(ts.SeenPeriodError):
                ts.check_window(ms("2021-03-01"), ms(end), open_holdout=oh)
    with pytest.raises(es.HoldoutError):
        ts.check_window(ms("2026-06-08"), ms("2026-06-09"), open_holdout=False)
    ts.check_window(ms("2026-06-08"), ms("2026-12-05"), open_holdout=True)
    with pytest.raises(ts.WindowError):        # holdout run may not read the unused period
        ts.check_window(ms("2026-06-07"), ms("2026-12-05"), open_holdout=True)


@pytest.mark.parametrize("start,end", [("2021-03-01", "2024-01-01"),
                                       ("2021-03-01", "2026-06-08"),
                                       ("2021-03-01", "2026-06-09"),
                                       ("2021-01-01", "2023-08-31")])
def test_cli_refuses_guarded_window_before_reading_anything(tmp_path, capsys, start, end):
    rc = ts.main(["run", "--config", str(tmp_path / "missing.yaml"), "--cache-dir",
                  str(tmp_path), "--start", start, "--end", end, "--out", str(tmp_path / "o")])
    assert rc == 3 and "refused" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


# ---- end-to-end on synthetic 4h / 1d data ----------------------------------------------

START = "2021-03-01"


def _walk(n=6 * 420, seed=5):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.01, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.01, n))
    idx = pd.date_range("2021-01-01", periods=n, freq="4h")
    d4 = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1.0}, index=idx)
    d1 = d4.resample("1D").agg({"open": "first", "high": "max", "low": "min",
                                "close": "last", "volume": "sum"})
    return {"1d": d1, "4h": d4}


def _study(end, frames=None):
    return ts.study_symbol("X/USDT", frames or _walk(), CFG, es.parse_date_ms(START),
                           es.parse_date_ms(end))


def test_study_symbol_trades_are_causal_breakouts_inside_the_window():
    frames = _walk()
    end = es.parse_date_ms("2022-01-20")
    out = _study("2022-01-20", frames)
    for vid, v in ts.VARIANTS.items():
        df = es.truncate(frames[v.tf], end, v.tf_ms)
        b = es.bars_from_df(df, v.tf_ms)
        rows = [r for r in out["rows"] if r["variant"] == vid]
        assert rows, vid
        for r in rows:
            t = r["fill_idx"]
            hh, ll = b.h[t - v.channel:t].max(), b.l[t - v.channel:t].min()
            assert (b.c[t] > hh) if r["direction"] == "LONG" else (b.c[t] < ll)
            assert r["entry"] == b.c[t] and r["fill_ms"] == b.open_ms[t] + v.tf_ms
            assert es.parse_date_ms(START) <= r["signal_ms"] < end
            assert r["exit_close_ms"] is None or r["exit_close_ms"] <= end
        spans = [(r["fill_idx"], r["exit_idx"] if r["exit_idx"] is not None else 10 ** 9)
                 for r in rows]
        assert all(a2 > b1 for (_, b1), (a2, _) in zip(spans, spans[1:]))
        assert len(out["controls"][vid]) == len(rows)
        c = out["counts"][vid]
        assert c["signals"] == c["skipped_open"] + len(rows)


def test_report_funnel_tags_and_json_are_complete(tmp_path):
    out = _study("2022-01-20")
    rep = ts.build_report({"symbols": ["X/USDT"]}, out["rows"], out["controls"],
                          out["counts"], ["X/USDT"])
    assert set(rep["variants"]) == set(ts.VARIANT_IDS)
    for v, x in rep["variants"].items():
        f = x["funnel"]
        assert f["signals"] == f["skipped_open"] + f["trades"]
        assert f["trades"] == f["long"] + f["short"] == sum(f["exits"].values())
        want = {"direction", "control_match", "year", "exit_reason"}
        assert set(x["tags"]) == (want | {"session"} if v == "T3" else want)
        assert "holding_bars" in x and "mean_maker_net_r" not in x["metrics"]
        assert set(x["pregate"]["criteria"]) >= {"beats_control", "net_mean_r"}
    ts.write_report(rep, tmp_path / "r")
    text = (tmp_path / "r.json").read_text(encoding="utf-8")
    assert "Infinity" not in text and "NaN" not in text and "maker" not in text
    md = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert md.startswith("# Donchian trend breakout") and "skipped_open" in md


def _final(rows):
    return {(r["variant"], r["fill_idx"]): r for r in rows if r.get("reason") != "UNRESOLVED"}


def test_prefix_invariance_resolved_rows_do_not_change_with_later_end():
    frames = _walk()
    early, late = _study("2021-10-01", frames), _study("2022-01-20", frames)
    a, b = _final(early["rows"]), _final(late["rows"])
    assert a and {k[0] for k in a} == set(ts.VARIANT_IDS)
    for k, r in a.items():
        assert b[k] == r
    for v in ts.VARIANT_IDS:
        late_c = {c["fill_idx"]: c for c in late["controls"][v]}
        for c in early["controls"][v]:
            if c["reason"] != "UNRESOLVED":
                assert late_c[c["fill_idx"]] == c


def test_data_after_end_is_never_read():
    frames = _walk()
    end = "2021-10-01"
    cut = pd.Timestamp(end)
    poisoned = {}
    for tf, df in frames.items():
        p = df.copy()
        p.loc[p.index >= cut, ["open", "high", "low", "close"]] = 1e9
        poisoned[tf] = p
    assert _study(end, poisoned) == _study(end, frames)
