import pandas as pd
import pytest

from tools import strategy_ladder_study as st


def _panel(end):
    idx = pd.date_range("2023-08-01", end, freq="D")
    return {"close": pd.DataFrame({"A": 1.0}, idx)}


def test_days_after_the_development_window_are_refused():
    st.check_window(_panel("2023-08-31"))          # last archive month, cut before scoring
    with pytest.raises(SystemExit, match="sealed"):
        st.check_window(_panel("2023-09-01"))


def test_ladder_keeps_only_parts_that_pass_the_rule():
    table = {("a",): (0.5, 0.4, 0.6), ("a", "b"): (0.7, 0.5, 0.9), ("a", "b", "c"): (0.75, 0.6, 1.0)}
    log = []

    def run(parts):
        return dict(zip(("sharpe", "h1", "h2"), table[tuple(parts)]))

    got, _ = st.climb(["a"], ["b", "c"], lambda cur, x: cur + [x], run, log)
    assert got == ["a", "b"]
    assert [(x["step"], x["accepted"]) for x in log] == [("b", True), ("c", False)]


def test_start_prefers_a_signal_with_two_positive_halves():
    r = {"x": {"sharpe": 2.0, "h1": 4.0, "h2": -0.1}, "y": {"sharpe": 0.5, "h1": 0.4, "h2": 0.6}}
    assert st.pick_start(r) == "y"
    assert st.pick_start({"x": r["x"], "z": {"sharpe": 2.5, "h1": 6, "h2": -1}}) == "x"
