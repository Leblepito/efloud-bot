# Portfolio trend (Dilim 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Answer once, by a rule fixed in advance, whether a 30-coin trend portfolio earns money after costs.

**Architecture:** One pure module computes daily NET returns from price panels (`simulate`). One tool builds those panels from the public Binance archive. One tool applies the pre-registered windows and pass rule. Nothing imports `engine/` or `exchange/`.

**Erratum (before any run):** the symbol filter in Task 2 below dropped JUP and SYRUP (names end in "UP") and
non-Latin names. `tools/binance_archive_panel.py` in the repo is corrected, with tests; only the exclusion file removes symbols.

**Tech Stack:** Python 3.11, pandas, numpy, pyarrow (already in `requirements.txt`), pytest.

## Global Constraints

- Spec: `docs/superpowers/specs/2026-12-24-portfolio-trend-design.md`. Its section 8 must be approved before Task 4.
- Months 2026-06 and later are the sealed holdout and are never downloaded.
- No parameter in `backtest/portfolio_trend.py` changes after Task 4 is committed. k = 1.
- Panels live in `cache/` (gitignored). The repo is public: no raw data, no secrets.
- `engine/`, `exchange/`, `configs/` stay untouched.
- The code below was run on synthetic panels while planning (22 tests passed). It has not been run on real returns.

---

### Task 1: Portfolio simulator

**Files:**
- Create: `backtest/portfolio_trend.py`
- Test: `tests/backtest/test_portfolio_trend.py`

**Interfaces:**
- Consumes: four same-shaped daily DataFrames (UTC day × symbol): `open_`, `close`, `quote_volume`, `funding`.
- Produces: `simulate(open_, close, quote_volume, funding, cost_per_leg=COST_PER_LEG) -> Result(net, by_symbol, weights)`, `sharpe(net) -> float`, `block_bootstrap_lb(net, level=0.05) -> float`, constants `COST_PER_LEG`, `YEAR`.

- [ ] **Step 1: Write the failing test** (`tests/backtest/test_portfolio_trend.py`)

```python
import numpy as np
import pandas as pd
import pytest

from backtest import portfolio_trend as pt


def _panel(days=500, n=35, drift=0.0, seed=1, start="2022-01-01"):
    idx = pd.date_range(start, periods=days, freq="D")
    cols = [f"S{i:02d}" for i in range(n)]
    r = np.random.default_rng(seed).normal(0, 0.04, (days, n)) + drift * np.where(np.arange(n) % 2, 1, -1)
    close = pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), idx, cols)
    open_ = close.shift(1).fillna(100.0)
    vol = pd.DataFrame(np.tile(np.arange(n, 0, -1) * 1e6, (days, 1)), idx, cols)
    return open_, close, vol, pd.DataFrame(0.0, idx, cols)


def test_future_prices_do_not_change_past_returns():
    o, c, v, f = _panel()
    cut = 400
    o2, c2, v2 = o.copy(), c.copy(), v.copy()
    o2.iloc[cut:] *= 3; c2.iloc[cut:] *= 5; v2.iloc[cut:] = v2.iloc[cut:, ::-1].to_numpy()
    a, b = pt.simulate(o, c, v, f), pt.simulate(o2, c2, v2, f)
    pd.testing.assert_series_equal(a.net.iloc[:cut], b.net.iloc[:cut])
    assert (a.net.iloc[:cut] != 0).any()


def test_universe_is_top_30_by_past_volume_and_needs_history():
    _, c, v, _ = _panel()
    c.iloc[:300, 0] = np.nan                      # most liquid symbol lists late
    u = pt.universe(c, v)
    assert not u.iloc[350, 0] and u.iloc[-1, 0]
    assert u.iloc[-1].sum() == 30 and not u.iloc[-1, 30:].any()


def test_membership_changes_only_on_the_first_of_a_month():
    _, c, v, _ = _panel()
    v.iloc[250:] = v.iloc[250:, ::-1].to_numpy()
    u = pt.universe(c, v)
    changed = u.index[(u != u.shift(1)).any(axis=1)][1:]
    assert len(changed) and (changed.day == 1).all()


def test_fewer_than_20_symbols_stays_in_cash():
    o, c, v, f = _panel(n=19)
    assert (pt.simulate(o, c, v, f).net == 0).all()


def test_gross_exposure_is_capped_and_risk_is_near_target():
    r = pt.simulate(*_panel(days=900))
    assert r.weights.abs().sum(axis=1).max() <= pt.MAX_GROSS + 1e-9
    live = r.net[r.weights.abs().sum(axis=1) > 0]
    assert 0.12 < live.std() * np.sqrt(365) < 0.30


def test_trending_market_earns_and_noise_pays_costs():
    assert pt.sharpe(pt.simulate(*_panel(drift=0.01)).net) > 2
    o, c, v, f = _panel(days=900)
    assert pt.simulate(o, c, v, f).net.sum() < pt.simulate(o, c, v, f, cost_per_leg=0.0).net.sum()


def test_long_pays_positive_funding_and_short_receives_it():
    o, c, v, f = _panel(drift=0.01)
    base, paid = pt.simulate(o, c, v, f), pt.simulate(o, c, v, f + 0.0003)
    diff = paid.by_symbol - base.by_symbol
    pd.testing.assert_frame_equal(diff, -base.weights * 0.0003, check_exact=False, atol=1e-12)


def test_symbol_that_stops_trading_is_closed_with_cost_and_never_nan():
    o, c, v, f = _panel(drift=0.01)
    for x in (o, c, v):
        x.iloc[400:, 1] = np.nan
    r = pt.simulate(o, c, v, f)
    assert r.net.notna().all() and (r.weights.iloc[400:, 1] == 0).all()
    exit_cost = r.by_symbol.iloc[400, 1]
    assert exit_cost == pytest.approx(-abs(r.weights.iloc[399, 1]) * pt.COST_PER_LEG, rel=0.2)


def test_holding_a_constant_weight_costs_money_when_prices_move():
    r = pt.simulate(*_panel(drift=0.01))
    free = pt.simulate(*_panel(drift=0.01), cost_per_leg=0.0)
    midweek = (r.weights.index.dayofweek == 3) & (r.weights.abs().sum(axis=1) > 0)
    assert ((free.net - r.net)[midweek] > 0).all()


def test_split_by_symbol_adds_up():
    r = pt.simulate(*_panel())
    pd.testing.assert_series_equal(r.by_symbol.sum(axis=1), r.net)


def test_bootstrap_bound_has_the_stated_error_rate():
    rng = np.random.default_rng(0)
    hits = sum(pt.block_bootstrap_lb(pd.Series(rng.normal(0, 0.01, 1620)), samples=1000, seed=i) > 0
               for i in range(400))
    assert 0.02 <= hits / 400 <= 0.09
```

- [ ] **Step 2: Run it and see it fail**

Run: `python -m pytest --import-mode=importlib -q tests/backtest/test_portfolio_trend.py`
Expected: collection error, `backtest.portfolio_trend` cannot be imported.

- [ ] **Step 3: Write the implementation** (`backtest/portfolio_trend.py`)

```python
"""Portfolio-level time-series trend on daily bars (offline research, Dilim 2).

All frames are indexed by UTC day (rows) and symbol (columns). Row ``t`` of
``open_`` is the first price of day t; ``close`` its last. Weights decided on
the close of day t are held from the open of t+1, so nothing looks ahead.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

LOOKBACKS = (20, 60, 120)
VOL_DAYS = 60
TARGET_VOL = 0.20
MAX_GROSS = 2.0
UNIVERSE_SIZE = 30
MIN_SYMBOLS = 20
MIN_HISTORY = 121
COST_PER_LEG = 0.0012          # 0.07 % commission + 0.05 % slippage
YEAR = 365


@dataclass(frozen=True)
class Result:
    net: pd.Series             # daily NET return on equity
    by_symbol: pd.DataFrame    # the same return split by symbol
    weights: pd.DataFrame      # weights held during each day


def universe(close: pd.DataFrame, quote_volume: pd.DataFrame) -> pd.DataFrame:
    """Boolean eligibility per day, fixed on the first day of each month from data
    up to the day before: top 30 by 30-day median volume with a full history."""
    ready = close.notna().rolling(MIN_HISTORY).sum().eq(MIN_HISTORY)
    volume = quote_volume.rolling(30).median().where(ready)
    top = (volume.rank(axis=1, ascending=False, method="first") <= UNIVERSE_SIZE).shift(1)
    first = ~close.index.to_period("M").duplicated()
    picked = top.astype(float).where(pd.Series(first, close.index), axis=0).ffill()
    return picked.fillna(0.0).astype(bool)


def target_weights(close: pd.DataFrame, eligible: pd.DataFrame) -> pd.DataFrame:
    """Weights decided on each Sunday close; other days repeat the last decision."""
    ret = close.pct_change(fill_method=None)
    signal = sum(np.sign(close / close.shift(n) - 1) for n in LOOKBACKS) / len(LOOKBACKS)
    out = pd.DataFrame(np.nan, close.index, close.columns)
    for day in close.index[close.index.dayofweek == 6]:
        past = ret.loc[:day].tail(VOL_DAYS)
        # membership of the NEXT day, already fixed from data up to `day`
        nxt = day + pd.Timedelta(days=1)
        row = eligible.loc[nxt] if nxt in eligible.index else eligible.loc[day]
        ok = row & signal.loc[day].notna() & past.notna().all() & (past.std() > 0)
        names = ok.index[ok]
        w = pd.Series(0.0, close.columns)
        if len(names) >= MIN_SYMBOLS:
            raw = signal.loc[day, names] / past[names].std()
            vol = float((past[names] @ raw).std()) * np.sqrt(YEAR)
            if vol > 0:
                raw = raw * TARGET_VOL / vol
                w[names] = raw * min(1.0, MAX_GROSS / raw.abs().sum())
        out.loc[day] = w
    return out.ffill().fillna(0.0)


def simulate(open_: pd.DataFrame, close: pd.DataFrame, quote_volume: pd.DataFrame,
             funding: pd.DataFrame, cost_per_leg: float = COST_PER_LEG) -> Result:
    """Daily NET returns. ``funding`` is the sum of the day's funding rates (a
    long pays a positive rate). Trades at the open; a symbol whose data ends is
    closed at its last close, with cost."""
    held = target_weights(close, universe(close, quote_volume)).shift(1).fillna(0.0)
    alive = open_.notna() & close.notna()
    held = held.where(alive, 0.0)
    prev = close.shift(1)
    gap = (open_ / prev - 1).fillna(0.0)
    intraday = (close / open_ - 1).fillna(0.0)
    # weights drift with prices during the day; going back to target is a trade too
    grown = held * (1 + intraday)
    equity = 1 + (held * intraday).sum(axis=1)
    before = grown.div(equity, axis=0).shift(1).fillna(0.0)
    cost = (held - before).abs() * cost_per_leg
    by_symbol = (before * gap + held * intraday - cost
                 - held * funding.reindex_like(held).fillna(0.0))
    return Result(by_symbol.sum(axis=1), by_symbol, held)


def sharpe(net: pd.Series) -> float:
    return float(net.mean() / net.std() * np.sqrt(YEAR))


def block_bootstrap_lb(net: pd.Series, level: float = 0.05, block: int = 28,
                       samples: int = 10_000, seed: int = 20261224) -> float:
    """Lower ``level`` quantile of the mean daily return, circular 28-day blocks."""
    x, n = net.to_numpy(), len(net)
    csum = np.concatenate([[0.0], np.cumsum(np.concatenate([x, x[:block]]))])
    starts = np.random.default_rng(seed).integers(0, n, size=(samples, n // block))
    return float(np.quantile((csum[starts + block] - csum[starts]).mean(axis=1) / block, level))
```

- [ ] **Step 4: Run it and see it pass**

Run: `python -m pytest --import-mode=importlib -q tests/backtest/test_portfolio_trend.py`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add backtest/portfolio_trend.py tests/backtest/test_portfolio_trend.py
git commit -m "feat(backtest): portfolio trend simulator [claude-code]"
```

### Task 2: Archive panels

**Files:**
- Create: `tools/binance_archive_panel.py`
- Test: `tests/test_binance_archive_panel.py`

**Interfaces:**
- Consumes: the public archive and `docs/research/portfolio_trend_excluded.txt` (Task 4).
- Produces: `cache/archive_panel/<market>_<start>_<end>/{open,close,quote_volume,funding}.parquet`, the input shape of Task 1.

- [ ] **Step 1: Write the failing test** (`tests/test_binance_archive_panel.py`)

```python
import hashlib
import io
import zipfile

import pytest

from tools import binance_archive_panel as ap

DAY = 1640995200000            # 2022-01-01


def _archive(files, corrupt=False):
    store = {}
    for key, text in files.items():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x.csv", text)
        body = buf.getvalue()
        digest = "0" * 64 if corrupt else hashlib.sha256(body).hexdigest()
        store[f"{ap.HOST}/{key}"] = body
        store[f"{ap.HOST}/{key}.CHECKSUM"] = f"{digest}  x.zip".encode()
    return store.get


K = "data/futures/um/monthly/klines/AUSDT/1d/AUSDT-1d-2022-01.zip"
F = "data/futures/um/monthly/fundingRate/AUSDT/AUSDT-fundingRate-2022-01.zip"
ROW = f"{DAY},10,12,9,11,5,{DAY + 1},55,1,1,1,0\n"
FUND = ("calc_time,funding_interval_hours,last_funding_rate\n"
        f"{DAY + 3},8,0.0001\n{DAY + 28800005},8,-0.0003\n")


def test_reads_one_month_and_sums_the_days_funding():
    d = ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW, F: FUND}))
    assert d.loc["2022-01-01"].tolist() == pytest.approx([10, 11, 55, -0.0002])


def test_header_row_and_microsecond_stamps_are_understood():
    key = "data/spot/monthly/klines/AUSDT/1d/AUSDT-1d-2022-01.zip"
    text = "open_time,o,h,l,c,v,ct,q,n,a,b,i\n" + ROW.replace(str(DAY), str(DAY * 1000), 1)
    d = ap.symbol_month("spot", "AUSDT", "2022-01", _archive({key: text}))
    assert str(d.index[0].date()) == "2022-01-01" and d.funding.eq(0).all()


def test_missing_month_is_none_but_missing_funding_is_an_error():
    assert ap.symbol_month("futures", "AUSDT", "2022-01", _archive({})) is None
    with pytest.raises(ValueError, match="funding"):
        ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW}))


def test_corrupt_download_is_rejected():
    with pytest.raises(ValueError, match="checksum"):
        ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW, F: FUND}, corrupt=True))


def test_holdout_months_are_refused(capsys):
    assert ap.main(["--market", "futures", "--start", "2026-01", "--end", "2026-06"]) == 3
```

- [ ] **Step 2: Run it and see it fail**

Run: `python -m pytest --import-mode=importlib -q tests/test_binance_archive_panel.py`
Expected: collection error, `tools.binance_archive_panel` cannot be imported.

- [ ] **Step 3: Write the implementation** (`tools/binance_archive_panel.py`)

```python
"""Daily panels from the public Binance archive (offline research, Dilim 2).

    python tools/binance_archive_panel.py --market futures --start 2020-08 --end 2023-08

Writes open/close/quote_volume/funding parquet files under cache/archive_panel/.
Delisted symbols are included, because the archive keeps them. Each zip is checked
against its published SHA-256; a missing month stays NaN, any other error stops.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
KLINES = {"futures": "data/futures/um/monthly/klines/", "spot": "data/spot/monthly/klines/"}
FUNDING = "data/futures/um/monthly/fundingRate/"
LEVERAGED = re.compile(r"(UP|DOWN|BULL|BEAR)USDT$")


def fetch(url: str) -> bytes | None:
    """Body, or None when the archive has no such file."""
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == 3:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise


def read_zip(key: str, get=fetch) -> pd.DataFrame | None:
    body = get(f"{HOST}/{key}")
    if body is None:
        return None
    published = get(f"{HOST}/{key}.CHECKSUM")
    if published is None or published.split()[0].decode() != hashlib.sha256(body).hexdigest():
        raise ValueError(f"checksum mismatch: {key}")
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        text = z.read(z.namelist()[0]).decode()
    header = None if text[:1].isdigit() else 0
    return pd.read_csv(io.StringIO(text), header=header)


def utc_day(stamp: pd.Series) -> pd.DatetimeIndex:
    """Spot files switched from milliseconds to microseconds in 2025."""
    stamp = stamp.astype("int64")
    ms = stamp.where(stamp < 10**14, stamp // 1000)
    return pd.DatetimeIndex(pd.to_datetime(ms, unit="ms")).normalize()


def symbol_month(market: str, symbol: str, month: str, get=fetch) -> pd.DataFrame | None:
    """Daily open, close, quote_volume and summed funding of one symbol and month."""
    k = read_zip(f"{KLINES[market]}{symbol}/1d/{symbol}-1d-{month}.zip", get)
    if k is None:
        return None
    out = pd.DataFrame({"open": k.iloc[:, 1], "close": k.iloc[:, 4],
                        "quote_volume": k.iloc[:, 7]}).astype(float).set_index(utc_day(k.iloc[:, 0]))
    out["funding"] = 0.0
    if market == "futures":
        f = read_zip(f"{FUNDING}{symbol}/{symbol}-fundingRate-{month}.zip", get)
        if f is None:
            raise ValueError(f"no funding file for {symbol} {month}")
        paid = f.iloc[:, 2].astype(float).groupby(utc_day(f.iloc[:, 0])).sum()
        out["funding"] = paid.reindex(out.index).fillna(0.0)
    return out


def list_symbols(market: str, excluded: set[str], get=fetch) -> list[str]:
    root, marker, names = KLINES[market], "", []
    while True:
        xml = get(f"{HOST}?delimiter=/&prefix={root}&marker={marker}").decode()
        names += re.findall(r"<Prefix>" + re.escape(root) + r"([A-Z0-9]+USDT)/<", xml)
        if "<IsTruncated>true" not in xml:
            break
        marker = re.search(r"<NextMarker>([^<]+)", xml).group(1)
    return sorted(n for n in names if n not in excluded and not LEVERAGED.search(n))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--market", choices=sorted(KLINES), required=True)
    ap.add_argument("--start", required=True, help="YYYY-MM")
    ap.add_argument("--end", required=True, help="YYYY-MM, inclusive")
    ap.add_argument("--exclude", default="docs/research/portfolio_trend_excluded.txt")
    ap.add_argument("--out", default="cache/archive_panel")
    a = ap.parse_args(argv)
    if a.end > "2026-05":
        print("refused: 2026-06 and later is the sealed holdout", file=sys.stderr)
        return 3
    lines = Path(a.exclude).read_text(encoding="utf-8").splitlines()
    excluded = {x.split("#")[0].strip() for x in lines} - {""}
    symbols = list_symbols(a.market, excluded)
    months = [str(m) for m in pd.period_range(a.start, a.end, freq="M")]
    jobs = [(s, m) for s in symbols for m in months]
    with ThreadPoolExecutor(24) as pool:
        parts = list(pool.map(lambda j: symbol_month(a.market, *j), jobs))
    frames: dict[str, list] = {}
    for (symbol, _), part in zip(jobs, parts):
        if part is not None:
            frames.setdefault(symbol, []).append(part)
    merged = {s: pd.concat(p).sort_index() for s, p in frames.items()}
    days = pd.date_range(f"{a.start}-01", pd.Period(a.end, "M").end_time.normalize(), freq="D")
    out = Path(a.out) / f"{a.market}_{a.start}_{a.end}"
    out.mkdir(parents=True, exist_ok=True)
    for field in ("open", "close", "quote_volume", "funding"):
        pd.DataFrame({s: d[field] for s, d in merged.items()}).reindex(days).to_parquet(
            out / f"{field}.parquet")
    print(f"{len(merged)} symbols, {len(days)} days -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run it and see it pass**

Run: `python -m pytest --import-mode=importlib -q tests/test_binance_archive_panel.py`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add tools/binance_archive_panel.py tests/test_binance_archive_panel.py
git commit -m "feat(tools): daily panels from the Binance archive [claude-code]"
```

### Task 3: Study tool with the pre-registered rule

**Files:**
- Create: `tools/portfolio_trend_study.py`
- Test: `tests/test_portfolio_trend_study.py`

**Interfaces:**
- Consumes: `simulate`, `sharpe`, `block_bootstrap_lb` (Task 1); panel directories (Task 2).
- Produces: CLI stages `is` and `open`; exit 0 = PASS, 1 = FAIL, 3 = refused.

- [ ] **Step 1: Write the failing test** (`tests/test_portfolio_trend_study.py`)

```python
import json

import numpy as np
import pandas as pd
import pytest

from backtest import portfolio_trend as pt
from tools import portfolio_trend_study as st


def _write(root, name, first, last, drift, n=25, seed=3):
    idx = pd.date_range(first, last, freq="D")
    cols = [f"S{i:02d}" for i in range(n)]
    sign = np.where(np.arange(n) % 2, 1, -1)
    r = np.random.default_rng(seed).normal(0, 0.04, (len(idx), n)) + drift * sign
    close = pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), idx, cols)
    frames = {"open": close.shift(1).fillna(100.0), "close": close,
              "quote_volume": close * 0 + 1e6, "funding": close * 0}
    (root / name).mkdir(parents=True)
    for k, v in frames.items():
        v.to_parquet(root / name / f"{k}.parquet")


@pytest.fixture
def panels(tmp_path):
    def make(is_drift=0.01, spot=0.01, futures=0.01):
        _write(tmp_path, "futures_2020-08_2023-08", "2020-08-01", "2023-08-31", is_drift)
        _write(tmp_path, "spot_2018-12_2021-02", "2018-12-01", "2021-02-28", spot)
        _write(tmp_path, "futures_2023-03_2026-05", "2023-03-01", "2026-05-31", futures)
        return tmp_path
    return make


def _run(root, stage, *extra):
    out = root / f"{stage}.json"
    code = st.main([stage, "--panels", str(root), "--out", str(out), *extra])
    return code, json.loads(out.read_text()) if out.exists() else None


def test_trend_in_every_era_passes_both_stages(panels):
    root = panels()
    code, res = _run(root, "is")
    assert code == 0 and res["eras"]["base"]["futures_is"]["days"] == 913
    code, res = _run(root, "open", "--is-result", str(root / "is.json"))
    assert code == 0 and res["verdict"] == "PASS"
    assert res["eras"]["base"]["futures"]["days"] == 1004
    assert res["eras"]["double_cost"]["futures"]["mean_daily"] < res["eras"]["base"]["futures"]["mean_daily"]


def test_open_is_refused_without_a_passing_is_result(panels):
    root = panels()
    assert _run(root, "open") == (3, None)
    (root / "bad.json").write_text(json.dumps({"family": st.FAMILY, "verdict": "FAIL"}))
    assert _run(root, "open", "--is-result", str(root / "bad.json")) == (3, None)


def test_a_stage_runs_once(panels):
    root = panels()
    _run(root, "is")
    before = (root / "is.json").read_text()
    assert _run(root, "is")[0] == 3 and (root / "is.json").read_text() == before


def _result(values, start):
    idx = pd.date_range(start, periods=len(values), freq="D")
    by = pd.DataFrame({f"S{i}": np.asarray(values) / 5 for i in range(5)}, idx)
    return pt.Result(by.sum(axis=1), by, by * 0 + 0.2)


def test_an_era_that_loses_fails_even_if_the_pool_wins():
    rng = np.random.default_rng(0)
    good = _result(rng.normal(0.004, 0.01, 600), "2019-07-01")
    bad = _result(rng.normal(-0.0005, 0.001, 1000), "2023-09-01")
    res = st.verdict({"spot": good, "futures": bad})
    assert res["criteria"]["pooled_mean_lb95"]["passed"] is True
    assert res["verdict"] == "FAIL"


def test_profit_from_two_symbols_fails():
    r = _result(np.full(900, -0.0001), "2023-09-01")
    by = r.by_symbol.copy()
    by[["S0", "S1"]] += 0.002
    r = pt.Result(by.sum(axis=1), by, r.weights)
    res = st.verdict({"futures": r})
    assert res["criteria"]["pooled_mean_lb95"]["passed"] is True
    assert res["criteria"]["without_best_2_symbols_and_month"]["passed"] is False


def test_spot_era_pays_funding_on_both_sides(tmp_path):
    _write(tmp_path, "p", "2018-12-01", "2020-03-31", 0.01)
    p = st.load(tmp_path, "p")
    a, b = (st.score_era(p, "2019-07-01", "2020-03-31", s, pt.COST_PER_LEG) for s in (False, True))
    pd.testing.assert_frame_equal(a.by_symbol - b.by_symbol, a.weights.abs() * 0.0003, atol=1e-12)
```

- [ ] **Step 2: Run it and see it fail**

Run: `python -m pytest --import-mode=importlib -q tests/test_portfolio_trend_study.py`
Expected: collection error, `tools.portfolio_trend_study` cannot be imported.

- [ ] **Step 3: Write the implementation** (`tools/portfolio_trend_study.py`)

```python
"""Pre-registered portfolio trend study (Dilim 2). Research only, sends no orders.

    python tools/portfolio_trend_study.py is   --out docs/research/outputs/portfolio-trend/is.json
    python tools/portfolio_trend_study.py open --is-result <is.json> --out <open.json>

``open`` reads the two unread eras once. It refuses to run without a passing IS
result, and refuses to overwrite an existing output.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest import portfolio_trend as pt  # noqa: E402

FAMILY = "trend-portfolio-daily_top30_2026-12-24"
# era -> (panel directory, first day scored, last day scored); earlier days warm up
IS_ERA = {"futures_is": ("futures_2020-08_2023-08", "2021-03-01", "2023-08-30")}
OPEN_ERAS = {"spot": ("spot_2018-12_2021-02", "2019-07-01", "2021-02-28"),
             "futures": ("futures_2023-03_2026-05", "2023-09-01", "2026-05-31")}
SPOT_FUNDING_PER_DAY = 0.0003          # 0.01 % per 8h, always a cost


def score_era(panel: dict, start: str, end: str, spot: bool, cost: float) -> pt.Result:
    cut = {k: v.loc[:end] for k, v in panel.items()}
    r = pt.simulate(cut["open"], cut["close"], cut["quote_volume"], cut["funding"], cost)
    by_symbol = r.by_symbol
    if spot:                           # no real funding: charge both sides
        by_symbol = by_symbol - r.weights.abs() * SPOT_FUNDING_PER_DAY
    by_symbol = by_symbol.loc[start:end]
    return pt.Result(by_symbol.sum(axis=1), by_symbol, r.weights.loc[start:end])


def describe(r: pt.Result) -> dict:
    equity = (1 + r.net).cumprod()
    flat = r.net.std() == 0
    return {"days": len(r.net), "mean_daily": float(r.net.mean()),
            "sharpe": None if flat else pt.sharpe(r.net),
            "vol": float(r.net.std() * np.sqrt(pt.YEAR)),
            "max_drawdown": float((equity / equity.cummax() - 1).min()),
            "days_in_cash": int((r.weights.abs().sum(axis=1) == 0).sum()),
            "by_year": {str(y): float(g.sum()) for y, g in r.net.groupby(r.net.index.year)}}


def without_best(results: list[pt.Result]) -> float:
    """Total return left without the best 2 symbols and then the best month."""
    by_symbol = pd.concat([r.by_symbol for r in results]).fillna(0.0)
    rest = by_symbol.drop(columns=by_symbol.sum().nlargest(2).index).sum(axis=1)
    monthly = rest.groupby(rest.index.to_period("M")).sum()
    return float(monthly.sum() - monthly.max())


def verdict(results: dict[str, pt.Result]) -> dict:
    """GO only if every criterion passes (spec section 5)."""
    pooled = pd.concat([r.net for r in results.values()])
    lb = pt.block_bootstrap_lb(pooled)
    rest = without_best(list(results.values()))
    criteria = {"pooled_mean_lb95": {"value": lb, "passed": lb > 0},
                "without_best_2_symbols_and_month": {"value": rest, "passed": rest > 0}}
    for name, r in results.items():
        mean = float(r.net.mean())
        criteria[f"mean_{name}"] = {"value": mean, "passed": mean > 0}
    ok = all(c["passed"] for c in criteria.values())
    return {"criteria": criteria, "verdict": "PASS" if ok else "FAIL"}


def load(root: Path, name: str) -> dict:
    return {f: pd.read_parquet(root / name / f"{f}.parquet")
            for f in ("open", "close", "quote_volume", "funding")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stage", choices=("is", "open"))
    ap.add_argument("--panels", default="cache/archive_panel")
    ap.add_argument("--is-result")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    out = Path(a.out)
    if out.exists():
        print(f"refused: {out} exists, a stage is run once", file=sys.stderr)
        return 3
    if a.stage == "open":
        seen = json.loads(Path(a.is_result).read_text(encoding="utf-8")) if a.is_result else {}
        if seen.get("family") != FAMILY or seen.get("verdict") != "PASS":
            print("refused: open needs a PASS from the is stage", file=sys.stderr)
            return 3
    eras = IS_ERA if a.stage == "is" else OPEN_ERAS
    runs = {}
    for label, cost in (("base", pt.COST_PER_LEG), ("double_cost", 2 * pt.COST_PER_LEG)):
        runs[label] = {era: score_era(load(Path(a.panels), d), s, e, era == "spot", cost)
                       for era, (d, s, e) in eras.items()}
    base = runs["base"]
    if a.stage == "is":
        mean = float(base["futures_is"].net.mean())
        res = {"criteria": {"mean_futures_is": {"value": mean, "passed": mean > 0}},
               "verdict": "PASS" if mean > 0 else "FAIL"}
    else:
        res = verdict(base)
    report = {"family": FAMILY, "stage": a.stage, "k": 1, **res,
              "eras": {label: {era: describe(r) for era, r in rs.items()}
                       for label, rs in runs.items()}}
    text = json.dumps(report, indent=2, allow_nan=False)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if res["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run it and see it pass**

Run: `python -m pytest --import-mode=importlib -q tests/test_portfolio_trend_study.py`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add tools/portfolio_trend_study.py tests/test_portfolio_trend_study.py
git commit -m "feat(tools): pre-registered portfolio trend study [claude-code]"
```

### Task 4: Freeze the pre-registration (needs operator approval of spec section 8)

**Files:**
- Create: `docs/research/portfolio_trend_excluded.txt`
- Modify: `docs/research/variant_ledger.jsonl` (append one line), the spec's status line, `TESTS.md`, `REGRESSION.md` if `python scripts/regression_ledger.py check` asks for it

- [ ] **Step 1: List every archive symbol by name only (no prices)**

```bash
python -c "
from tools import binance_archive_panel as ap
for m in ('futures', 'spot'):
    print(m, *ap.list_symbols(m, set()), sep='\n')
" > out/archive_symbols.txt
```

- [ ] **Step 2: Write the exclusion list.** One symbol per line, `#` starts a comment. Go through every name and exclude stablecoins, fiat, indices, stocks, ETFs, commodities and wrapped coins. Known from the 2026-12-24 listing, futures: AAPLUSDT, AMZNUSDT, BTCDOMUSDT, COINUSDT, CRCLUSDT, DEFIUSDT, FOOTBALLUSDT, BLUEBIRDUSDT, ALLUSDT, GOOGLUSDT, HOODUSDT, INTCUSDT, METAUSDT, MSFTUSDT, MSTRUSDT, NVDAUSDT, PAXGUSDT, PLTRUSDT, QQQUSDT, SPYUSDT, TSLAUSDT, USDBRLUSDT, USDCUSDT, XAGUSDT, XAUTUSDT, XAUUSDT, XPDUSDT, XPTUSDT. This list is a start, not complete. A name that cannot be identified stays in and is noted in the file.

- [ ] **Step 3: Append the ledger row**

```json
{"family": "trend-portfolio-daily_top30_2026-12-24", "variant": "P1", "registered_at": "<commit date>", "spec": "docs/superpowers/specs/2026-12-24-portfolio-trend-design.md", "desc": "top-30 daily time-series trend, mean sign of 20/60/120d return, inverse vol, 20% vol target, weekly"}
```

- [ ] **Step 4: Set the spec status to "ÖN KAYIT", run the full test suite, commit and push.** Expected: 0 failures. The push time proves the rule came before the results.

### Task 5: IS stage

- [ ] **Step 1: Download**

```bash
python tools/binance_archive_panel.py --market futures --start 2020-08 --end 2023-08
```

- [ ] **Step 2: Check the data without looking at returns.** LUNAUSDT must end in 2022-05. Each month must have at least 20 eligible symbols from 2021-03 on. Gaps inside a symbol's life are listed, not filled.

- [ ] **Step 3: Run**

```bash
python tools/portfolio_trend_study.py is --out docs/research/outputs/portfolio-trend/is.json
```

Expected: exit 0 or 1. A software bug found here may be fixed test-first and the stage repeated, with the reason in the result document. A change to the rule is not a bug fix.

- [ ] **Step 4: Recompute the daily returns independently.** A second, loop-based implementation written from the spec (not from the code) must agree to 1e-9 per day.

- [ ] **Step 5: On FAIL stop here:** write `docs/research/<date>-portfolio-trend-result.md`, close the family, leave the unread eras unopened.

### Task 6: Single opening (only after an IS PASS, and with the operator's go-ahead)

- [ ] **Step 1: Download both eras**

```bash
python tools/binance_archive_panel.py --market spot --start 2018-12 --end 2021-02
python tools/binance_archive_panel.py --market futures --start 2023-03 --end 2026-05
```

- [ ] **Step 2: Repeat the data checks of Task 5 Step 2, still without returns.**

- [ ] **Step 3: Run once**

```bash
python tools/portfolio_trend_study.py open --is-result docs/research/outputs/portfolio-trend/is.json --out docs/research/outputs/portfolio-trend/open.json
```

- [ ] **Step 4: Write the result document** with the verdict, all criteria, per-era numbers, double-cost numbers and the spec section 7 limits. Update `docs/research/DECISIONS.md` and the collab task. Follow spec section 6; a PASS does not permit live orders.
