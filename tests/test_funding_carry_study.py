from tools import funding_carry_study as st

GOOD = {"annual": 0.08, "h1_total": 0.05, "h2_total": 0.01, "lb": 1e-5, "max_drawdown": -0.04}


def test_every_criterion_is_required():
    assert st.verdict(GOOD, double_cost_total=0.01)["candidate"]
    for bad in ({"annual": 0.049}, {"h2_total": -0.001}, {"lb": 0.0}, {"max_drawdown": -0.11}):
        assert not st.verdict(GOOD | bad, double_cost_total=0.01)["candidate"]
    assert not st.verdict(GOOD, double_cost_total=0.0)["candidate"]
