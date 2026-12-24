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
