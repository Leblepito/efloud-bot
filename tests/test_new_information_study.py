import hashlib
import io
import zipfile

import pytest

from tools import new_information_study as st

GOOD = {"sharpe": 1.0, "h1": 0.1, "h2": 0.1, "dsr": 0.9, "without_best": 0.01}


def test_every_criterion_is_required():
    assert st.verdict(GOOD, 0.01)["candidate"]
    for bad in ({"sharpe": 0.99}, {"h1": 0}, {"h2": -1}, {"dsr": 0.89}, {"without_best": 0}):
        assert not st.verdict(GOOD | bad, 0.01)["candidate"]
    assert not st.verdict(GOOD, 0.0)["candidate"]


def test_sunday_reading_is_the_last_row_of_the_day():
    text = ("create_time,symbol,sum_open_interest,x,y,z,count_long_short_ratio,t\n"
            "2022-06-05 23:50:00,A,5,1,1,1,3.0,1\n2022-06-05 23:55:00,A,7,1,1,1,4.0,1\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("m.csv", text)
    body = buf.getvalue()
    sha = hashlib.sha256(body).hexdigest().encode() + b"  m.zip"
    get = lambda url: sha if url.endswith("CHECKSUM") else body
    assert st.reading("A", "2022-06-05", get) == pytest.approx((7, 4.0))
    assert st.reading("A", "2022-06-05", lambda url: None) is None


def test_portfolio_is_the_plain_average_of_its_parts():
    import pandas as pd
    from backtest.strategy_ladder import Result
    idx = pd.date_range("2022-01-01", periods=2)
    part = lambda x: Result(pd.Series([0.0, x], idx), pd.DataFrame({"A": [0.0, x]}, idx), pd.Series([1.0, 0.0], idx))
    r = st.average([part(0.03), part(0.06), part(0.0)])
    assert r.net.tolist() == pytest.approx([0, 0.03])
    assert r.by_symbol["A"].tolist() == pytest.approx([0, 0.03]) and r.turnover.iloc[0] == 1


def test_size_curve_reports_ruin():
    import pandas as pd
    net = pd.Series([0.1, -0.2, 0.15], pd.date_range("2022-01-01", periods=3))
    got = st.size_curve(net, (1, 5))
    assert got["1"]["monthly"] is not None and got["5"]["monthly"] is None


def test_sealed_verdict_uses_the_three_fixed_criteria(tmp_path, capsys):
    good = {"lb95": 1e-6, "sharpe": 0.71, "without_best": 0.01}
    assert st.sealed_verdict(good, dev_sharpe=1.42)["verdict"] == "PASS"
    for bad in ({"lb95": 0.0}, {"sharpe": 0.70}, {"without_best": 0.0}):
        assert st.sealed_verdict(good | bad, dev_sharpe=1.42)["verdict"] == "FAIL"
    out = tmp_path / "sealed.json"
    out.write_text("{}")
    assert st.main(["open", "--out", str(out)]) == 3 and "once" in capsys.readouterr().err


def test_look_verdict_and_new_symbol_filter(tmp_path, capsys):
    assert st.look_verdict({"compounded": 0.01, "max_drawdown": -0.34}) == "STANDS"
    assert st.look_verdict({"compounded": 0.0, "max_drawdown": -0.1}) == "ELIMINATED"
    assert st.look_verdict({"compounded": 0.2, "max_drawdown": -0.35}) == "ELIMINATED"
    assert st.kept_columns(["OLD"], ["OLD", "CAP", "TSLA"], {"CAP"}) == ["CAP", "OLD"]
    out = tmp_path / "look.json"
    out.write_text("{}")
    assert st.main(["look", "--out", str(out)]) == 3 and "once" in capsys.readouterr().err
