import math

import numpy as np
import pytest

from hilstation.analysis.spc import capability, first_pass_yield, imr_chart, pareto, sigma_within_mr

DATA = [9, 10, 11, 10, 9, 10, 11, 10]  # MRbar = 1, mean = 10, s = sqrt(4/7)


def test_capability_hand_computed_reference():
    c = capability(DATA, 7.0, 13.0)
    sw = 1.0 / 1.128
    so = math.sqrt(4 / 7)
    assert c.mean == pytest.approx(10.0)
    assert c.sigma_within == pytest.approx(sw)
    assert c.sigma_overall == pytest.approx(so)
    assert c.cp == pytest.approx(6 / (6 * sw))
    assert c.cpk == pytest.approx(3 / (3 * sw))
    assert c.pp == pytest.approx(6 / (6 * so))
    assert c.ppk == pytest.approx(3 / (3 * so))
    assert c.n_out_of_spec == 0


def test_off_centre_and_one_sided():
    c = capability(DATA, 8.0, 13.0)
    assert c.cpk == pytest.approx((10 - 8) / (3 / 1.128))  # lower side governs
    up = capability(DATA, None, 12.0)
    assert up.cp is None and up.cpk == pytest.approx(2 / (3 / 1.128))
    lo = capability(DATA, 9.5, None)
    assert lo.n_out_of_spec == 2


def test_capability_normal_sample_large_n():
    rng = np.random.default_rng(1)
    x = rng.normal(5.0, 0.1, 20000)
    c = capability(x, 4.4, 5.6)  # +-6 sigma -> Cp = Cpk = 2
    assert c.cpk == pytest.approx(2.0, rel=0.03)
    assert c.ppk == pytest.approx(2.0, rel=0.03)


def test_capability_errors():
    with pytest.raises(ValueError):
        capability([1.0], 0, 2)
    with pytest.raises(ValueError):
        capability([1.0, 2.0], None, None)
    assert capability([1.0, 1.0, 2.0, None, float("nan")], 0, 3).n == 3


def test_imr_chart_limits():
    ch = imr_chart(DATA + [20])
    mr_bar = np.mean(np.abs(np.diff(DATA + [20])))
    assert ch.mr_bar == pytest.approx(mr_bar)
    assert ch.ucl == pytest.approx(ch.center + 2.66 * mr_bar, rel=1e-3)
    assert ch.mr_ucl == pytest.approx(3.267 * mr_bar)
    assert list(ch.out_of_control) == [8]  # 20 > UCL = 11.11 + 2.66 * 2.125


def test_sigma_within_and_yield_and_pareto():
    assert sigma_within_mr([1, 1, 1]) == 0
    assert math.isnan(sigma_within_mr([1]))
    assert first_pass_yield(["PASS", "FAIL", "PASS", "PASS"]) == 0.75
    p = pareto(["b", "a", "b", "c", "b", "a"])
    assert p[0] == ("b", 3, 50.0)
    assert p[1][0] == "a" and p[-1][2] == pytest.approx(100.0)
