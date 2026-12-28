from tools import funding_carry_study as st

GOOD = {"annual": 0.08, "h1_total": 0.05, "h2_total": 0.01, "lb": 1e-5, "max_drawdown": -0.04}


def test_every_criterion_is_required():
    assert st.verdict(GOOD, double_cost_total=0.01)["candidate"]
    for bad in ({"annual": 0.049}, {"h2_total": -0.001}, {"lb": 0.0}, {"max_drawdown": -0.11}):
        assert not st.verdict(GOOD | bad, double_cost_total=0.01)["candidate"]
    assert not st.verdict(GOOD, double_cost_total=0.0)["candidate"]


def test_sealed_window_opens_once_and_needs_a_f1_candidate(tmp_path, capsys):
    out, dev = tmp_path / "sealed.json", tmp_path / "dev.json"
    args = ["--open-sealed", "--dev-result", str(dev), "--out", str(out), "--panels", str(tmp_path)]
    dev.write_text('{"family": "%s", "variants": {"F1": {"candidate": false}}}' % st.FAMILY)
    assert st.main(args) == 3
    out.write_text("{}")
    dev.write_text('{"family": "%s", "variants": {"F1": {"candidate": true}}}' % st.FAMILY)
    assert st.main(args) == 3 and "once" in capsys.readouterr().err


def test_sealed_verdict_uses_the_four_fixed_criteria():
    good = {"annual": 0.05, "lb": 1e-6, "max_drawdown": -0.1}
    assert st.sealed_verdict(good, 0.01)["verdict"] == "PASS"
    for bad in ({"annual": 0.049}, {"lb": 0.0}, {"max_drawdown": -0.11}):
        assert st.sealed_verdict(good | bad, 0.01)["verdict"] == "FAIL"
    assert st.sealed_verdict(good, 0.0)["verdict"] == "FAIL"
