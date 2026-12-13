"""Weibull MLE checked against independent references.

Reference values for the censored example were produced with the
`reliability` package (0.9.0), Fit_Weibull_2P(method="MLE"), and are
hard-coded so the test does not depend on that package.
"""

import math

import numpy as np
import pytest
from scipy import stats

from hilstation.analysis.weibull import fit_mle, median_ranks, mrr

FAIL = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100.0]
CENS = [110.0, 110.0, 110.0]

# reliability.Fitters.Fit_Weibull_2P(failures=FAIL, right_censored=CENS, CI=0.90)
REF = dict(alpha=85.97275824289997, beta=1.5573771909302514, alpha_lower=61.56171223873647,
           alpha_upper=120.06350848768771, beta_lower=0.9898828537777644,
           beta_upper=2.450212876779786, alpha_se=17.45691646710722, beta_se=0.42907125535601653,
           cov_alpha_beta=0.011190317579519138, loglik=-53.6831)


def test_censored_fit_matches_reference():
    f = fit_mle(FAIL, CENS, ci=0.90)
    assert f.eta == pytest.approx(REF["alpha"], rel=1e-5)
    assert f.beta == pytest.approx(REF["beta"], rel=1e-5)
    assert f.loglik == pytest.approx(REF["loglik"], abs=1e-3)
    assert f.eta_bounds() == pytest.approx((REF["alpha_lower"], REF["alpha_upper"]), rel=2e-3)
    assert f.beta_bounds() == pytest.approx((REF["beta_lower"], REF["beta_upper"]), rel=2e-3)
    # covariance on the log scale vs the reference's covariance of (alpha, beta)
    a, b = REF["alpha"], REF["beta"]
    assert math.sqrt(f.cov_log[0, 0]) == pytest.approx(REF["alpha_se"] / a, rel=3e-3)
    assert math.sqrt(f.cov_log[1, 1]) == pytest.approx(REF["beta_se"] / b, rel=3e-3)
    assert f.cov_log[0, 1] == pytest.approx(REF["cov_alpha_beta"] / (a * b), rel=2e-2)


def test_complete_data_matches_scipy():
    rng = np.random.default_rng(3)
    t = stats.weibull_min.rvs(2.2, scale=1500.0, size=40, random_state=rng)
    f = fit_mle(t)
    c, _, scale = stats.weibull_min.fit(t, floc=0)
    assert f.beta == pytest.approx(c, rel=1e-4)
    assert f.eta == pytest.approx(scale, rel=1e-4)


def test_b_life_formula_and_bounds_contain_estimate():
    f = fit_mle(FAIL, CENS, ci=0.90)
    b10 = f.eta * (-math.log(0.9)) ** (1 / f.beta)
    assert f.b_life(0.10) == pytest.approx(b10)
    assert float(f.cdf(b10)) == pytest.approx(0.10)
    lo, hi = f.b_life_bounds(0.10)
    assert lo < b10 < hi
    # B63.2 is eta, and its bounds equal eta's bounds (ln(-ln(1-p)) = 0)
    assert f.b_life(1 - math.exp(-1)) == pytest.approx(f.eta)
    assert f.b_life_bounds(1 - math.exp(-1)) == pytest.approx(f.eta_bounds(), rel=1e-9)


def test_parameter_recovery_large_sample_with_censoring():
    rng = np.random.default_rng(11)
    t = stats.weibull_min.rvs(3.0, scale=4000.0, size=3000, random_state=rng)
    end = 5000.0
    # units still running at the end of the test are suspended at t = end
    f = fit_mle(t[t <= end], np.full(int(np.sum(t > end)), end))
    assert f.beta == pytest.approx(3.0, rel=0.05)
    assert f.eta == pytest.approx(4000.0, rel=0.03)
    lo, hi = f.beta_bounds()
    assert lo < 3.0 < hi


def test_interval_censoring_converges_to_exact():
    exact = fit_mle(FAIL, CENS)
    narrow = fit_mle(intervals=[(t - 1e-3, t) for t in FAIL], right_censored=CENS)
    assert narrow.beta == pytest.approx(exact.beta, rel=1e-3)
    assert narrow.eta == pytest.approx(exact.eta, rel=1e-3)
    wide = fit_mle(intervals=[(t - 10, t) for t in FAIL], right_censored=CENS)
    assert wide.n_interval == 10 and wide.n_failures == 0
    # inspection data is less informative: wider bounds on beta
    assert np.diff(wide.beta_bounds()) > 0


def test_inputs_validated():
    with pytest.raises(ValueError):
        fit_mle([10.0])
    with pytest.raises(ValueError):
        fit_mle([10.0, -1.0])
    with pytest.raises(ValueError):
        fit_mle(intervals=[(5, 4), (1, 2)])


def test_median_ranks_bernard_and_johnson():
    t, F = median_ranks([3, 1, 2])
    assert list(t) == [1, 2, 3]
    assert F == pytest.approx([(i - 0.3) / 3.4 for i in (1, 2, 3)])
    # failure at 1, suspension at 2, failure at 3: adjusted rank of the 2nd failure is 2.5
    t, F = median_ranks([1, 3], [2])
    assert F == pytest.approx([(1 - 0.3) / 3.4, (2.5 - 0.3) / 3.4])


def test_mrr_on_exact_weibull_quantiles():
    n = 20
    F = (np.arange(1, n + 1) - 0.3) / (n + 0.4)
    t = 1000.0 * (-np.log(1 - F)) ** (1 / 2.5)
    b, e = mrr(t)
    assert b == pytest.approx(2.5, rel=1e-9) and e == pytest.approx(1000.0, rel=1e-9)
