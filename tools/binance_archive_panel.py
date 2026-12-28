"""Daily panels from the public Binance archive (offline research, Dilim 2).

    python tools/binance_archive_panel.py --market futures --start 2020-08 --end 2023-08

Writes one parquet file per name in FIELDS files under cache/archive_panel/.
Delisted symbols are included, because the archive keeps them. Each zip is checked
against its published SHA-256; a missing month stays NaN, any other error stops.
Days without volume are dropped: the archive repeats a frozen price after a delisting.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
KLINES = {"futures": "data/futures/um/monthly/klines/", "spot": "data/spot/monthly/klines/"}
FIELDS = ("open", "high", "low", "close", "quote_volume", "taker_buy_quote", "funding")
FUNDING = "data/futures/um/monthly/fundingRate/"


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
        except (OSError, http.client.HTTPException):
            if attempt == 3:
                raise


def read_zip(key: str, get=fetch) -> pd.DataFrame | None:
    key = urllib.parse.quote(key)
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
    """Daily open, high, low, close, quote_volume and summed funding of one symbol and month.
    Funding is NaN where the archive has none (spot, and some futures months)."""
    k = read_zip(f"{KLINES[market]}{symbol}/1d/{symbol}-1d-{month}.zip", get)
    if k is None:
        return None
    # some monthly files lack days that the daily archive has
    have = {str(d.date()) for d in utc_day(k.iloc[:, 0])}
    daily = f"{KLINES[market].replace('/monthly/', '/daily/')}{symbol}/1d/{symbol}-1d-"
    absent = [d for d in pd.period_range(month, periods=pd.Period(month).days_in_month, freq="D")
              if str(d) not in have]
    found = [f for f in (read_zip(f"{daily}{d}.zip", get) for d in absent) if f is not None]
    k = pd.concat([f.set_axis(range(f.shape[1]), axis=1) for f in [k, *found]], ignore_index=True)
    out = pd.DataFrame({"open": k.iloc[:, 1], "high": k.iloc[:, 2],
                        "low": k.iloc[:, 3], "close": k.iloc[:, 4],
                        "quote_volume": k.iloc[:, 7], "taker_buy_quote": k.iloc[:, 10]}).astype(float).set_index(utc_day(k.iloc[:, 0]))
    out["funding"] = np.nan
    if market == "futures":
        f = read_zip(f"{FUNDING}{symbol}/{symbol}-fundingRate-{month}.zip", get)
        if f is not None:
            paid = f.iloc[:, 2].astype(float).groupby(utc_day(f.iloc[:, 0])).sum()
            out["funding"] = paid.reindex(out.index).fillna(0.0)
    return out[out.quote_volume > 0].sort_index()


def list_symbols(market: str, excluded: set[str], get=fetch) -> list[str]:
    root, marker, names = KLINES[market], "", []
    while True:
        xml = get(f"{HOST}?delimiter=/&prefix={root}&marker={urllib.parse.quote(marker)}").decode()
        names += re.findall(r"<Prefix>" + re.escape(root) + r"([^/<]+USDT)/<", xml)
        if "<IsTruncated>true" not in xml:
            break
        marker = re.search(r"<NextMarker>([^<]+)", xml).group(1)
    return sorted(n for n in names if n not in excluded)


def listed_months(market: str, symbol: str, start: str, end: str, get=fetch) -> list[str]:
    prefix = urllib.parse.quote(f"{KLINES[market]}{symbol}/1d/")
    xml = get(f"{HOST}?delimiter=/&prefix={prefix}").decode()
    return [m for m in re.findall(r"-1d-(\d{4}-\d\d)\.zip<", xml) if start <= m <= end]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--market", choices=sorted(KLINES), required=True)
    ap.add_argument("--start", required=True, help="YYYY-MM")
    ap.add_argument("--end", required=True, help="YYYY-MM, inclusive")
    ap.add_argument("--only", help="comma-separated symbols; default is every listed one")
    ap.add_argument("--exclude", default="docs/research/portfolio_trend_excluded.txt")
    ap.add_argument("--out", default="cache/archive_panel")
    ap.add_argument("--open-holdout", action="store_true",
                    help="only after an operator decision recorded in holdout_ledger.jsonl")
    a = ap.parse_args(argv)
    if a.end > "2026-05" and not a.open_holdout:
        print("refused: 2026-06 and later is the sealed holdout (--open-holdout)", file=sys.stderr)
        return 3
    lines = Path(a.exclude).read_text(encoding="utf-8").splitlines()
    excluded = {x.split("#")[0].strip() for x in lines} - {""}
    symbols = list_symbols(a.market, excluded)
    if a.only:
        symbols = [s for s in symbols if s in set(a.only.split(","))]
    with ThreadPoolExecutor(64) as pool:
        months = pool.map(lambda s: listed_months(a.market, s, a.start, a.end), symbols)
        jobs = [(s, m) for s, found in zip(symbols, months) for m in found]
        parts = list(pool.map(lambda j: symbol_month(a.market, *j), jobs))
    frames: dict[str, list] = {}
    for (symbol, _), part in zip(jobs, parts):
        if part is not None:
            frames.setdefault(symbol, []).append(part)
    merged = {s: pd.concat(p).sort_index() for s, p in frames.items()}
    days = pd.date_range(f"{a.start}-01", pd.Period(a.end, "M").end_time.normalize(), freq="D")
    out = Path(a.out) / f"{a.market}_{a.start}_{a.end}"
    out.mkdir(parents=True, exist_ok=True)
    for field in FIELDS:
        pd.DataFrame({s: d[field] for s, d in merged.items()}).reindex(days).to_parquet(
            out / f"{field}.parquet")
    print(f"{len(merged)} symbols, {len(days)} days -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
