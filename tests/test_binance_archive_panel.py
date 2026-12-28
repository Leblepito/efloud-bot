import hashlib
import http.client
import io
import zipfile

import pandas as pd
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
    assert d.loc["2022-01-01"].to_dict() == pytest.approx(
        {"open": 10, "high": 12, "low": 9, "close": 11, "quote_volume": 55,
         "taker_buy_quote": 1, "funding": -0.0002})


def test_header_row_and_microsecond_stamps_are_understood():
    key = "data/spot/monthly/klines/AUSDT/1d/AUSDT-1d-2022-01.zip"
    text = "open_time,o,h,l,c,v,ct,q,n,a,b,i\n" + ROW.replace(str(DAY), str(DAY * 1000), 1)
    d = ap.symbol_month("spot", "AUSDT", "2022-01", _archive({key: text}))
    assert str(d.index[0].date()) == "2022-01-01" and d.funding.isna().all()


def test_missing_month_is_none_and_missing_funding_is_unknown_not_zero():
    assert ap.symbol_month("futures", "AUSDT", "2022-01", _archive({})) is None
    d = ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW}))
    assert d.close.notna().all() and d.funding.isna().all()


def test_days_without_volume_are_not_trading_days():
    """The archive repeats a frozen price after a delisting (AGIX from 2025-07)."""
    frozen = ROW.replace(str(DAY), str(DAY + 86400000)).replace(",55,", ",0,")
    d = ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW + frozen, F: FUND}))
    assert [str(x.date()) for x in d.index] == ["2022-01-01"]


def test_corrupt_download_is_rejected():
    with pytest.raises(ValueError, match="checksum"):
        ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW, F: FUND}, corrupt=True))


def test_holdout_months_are_refused(capsys):
    assert ap.main(["--market", "futures", "--start", "2026-01", "--end", "2026-06"]) == 3


def test_only_the_exclusion_list_removes_symbols():
    """JUP ends in "UP" but is a coin; one contract has a Chinese name; dated
    contracts (BTCUSDT_210326) are not perpetuals."""
    root = "data/futures/um/monthly/klines/"
    names = ["JUPUSDT", "币安人生USDT", "TSLAUSDT", "BTCUSDT_210326", "BTCUSDC"]
    xml = "".join(f"<Prefix>{root}{n}/</Prefix>" for n in names) + "<IsTruncated>false"
    got = ap.list_symbols("futures", {"TSLAUSDT"}, lambda url: xml.encode())
    assert sorted(got) == sorted(["JUPUSDT", "币安人生USDT"])


def test_non_latin_names_are_quoted_in_the_url():
    seen = []
    ap.symbol_month("futures", "币安人生USDT", "2026-01", lambda url: seen.append(url))
    assert seen and all(url.isascii() for url in seen)


def test_only_listed_months_in_range_are_downloaded():
    keys = "".join(f"<Key>x/AUSDT-1d-{m}.zip</Key><Key>x/AUSDT-1d-{m}.zip.CHECKSUM</Key>"
                   for m in ("2021-12", "2022-01", "2022-03", "2022-04"))
    got = ap.listed_months("futures", "AUSDT", "2022-01", "2022-03", lambda url: keys.encode())
    assert got == ["2022-01", "2022-03"]


def test_days_missing_from_the_monthly_file_come_from_the_daily_archive():
    """The monthly files of 48 symbols lack 2022-02-26..28 and 2022-04-01..02."""
    second = ROW.replace(str(DAY), str(DAY + 86400000)).replace(",11,", ",13,", 1)
    daily = "data/futures/um/daily/klines/AUSDT/1d/AUSDT-1d-2022-01-02.zip"
    d = ap.symbol_month("futures", "AUSDT", "2022-01", _archive({K: ROW, F: FUND, daily: second}))
    assert d.close.tolist() == [11, 13]


def test_dropped_connection_is_retried(monkeypatch):
    calls = []

    def flaky(url, timeout):
        calls.append(url)
        if len(calls) < 3:
            raise http.client.RemoteDisconnected("closed")
        return io.BytesIO(b"ok")

    monkeypatch.setattr(ap.urllib.request, "urlopen", flaky)
    assert ap.fetch("https://x") == b"ok"


def test_only_the_named_symbols_can_be_downloaded(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(ap, "list_symbols", lambda *a: ["AUSDT", "BUSDT"])
    monkeypatch.setattr(ap, "listed_months", lambda market, s, *a: seen.append(s) or ["2022-01"])
    day = pd.DataFrame({f: [1.0] for f in ap.FIELDS}, pd.DatetimeIndex(["2022-01-01"]))
    monkeypatch.setattr(ap, "symbol_month", lambda *a: day)
    args = ["--market", "spot", "--start", "2022-01", "--end", "2022-01", "--out", str(tmp_path)]
    assert ap.main([*args, "--only", "BUSDT,ZUSDT"]) == 0
    assert seen == ["BUSDT"]


def test_holdout_months_need_the_explicit_flag(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(ap, "list_symbols", lambda *a, **k: seen.append(a) or [])
    args = ["--market", "futures", "--start", "2026-06", "--end", "2026-11", "--out", str(tmp_path)]
    assert ap.main(args) == 3 and not seen
    try:
        ap.main([*args, "--open-holdout"])
    except Exception:
        pass                                  # no symbols: only the gate matters here
    assert seen
