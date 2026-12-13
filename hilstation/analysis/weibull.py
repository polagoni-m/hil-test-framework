"""Two-parameter Weibull analysis with censored data.

    F(t) = 1 - exp(-(t / eta)^beta)

Maximum-likelihood fit supporting exact failure times, right-censored units
(suspensions) and interval-censored failures (a unit found failed at an
inspection, known only to have failed between two inspections). Confidence
bounds are Fisher-matrix (Wald) bounds computed on the log scale, the usual
method in Weibull handbooks and in the ``reliability`` Python package:

    theta = (ln eta, ln beta),  Cov(theta) = inverse observed information
    eta bounds   = eta  * exp(+-z * sd(ln eta))
    beta bounds  = beta * exp(+-z * sd(ln beta))
    B_p life     t_p = eta * (-ln(1 - p))^(1/beta),
                 ln t_p = ln eta + ln(-ln(1 - p)) / beta, bounds via the delta method.

Also median-rank regression (Bernard's approximation, Johnson's adjusted
ranks for suspensions) for probability plots and starting values.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy import optimize, stats


@dataclass
class WeibullFit:
    beta: float
    eta: float
    cov_log: np.ndarray  # covariance of (ln eta, ln beta)
    loglik: float
    n_failures: int
    n_right: int
    n_interval: int
    ci: float = 0.95
    method: str = "MLE"
    extra: dict = field(default_factory=dict)

    @property
    def z(self) -> float:
        return float(stats.norm.ppf(0.5 + self.ci / 2.0))

    def beta_bounds(self) -> tuple[float, float]:
        s = math.sqrt(self.cov_log[1, 1])
        return self.beta * math.exp(-self.z * s), self.beta * math.exp(self.z * s)

    def eta_bounds(self) -> tuple[float, float]:
        s = math.sqrt(self.cov_log[0, 0])
        return self.eta * math.exp(-self.z * s), self.eta * math.exp(self.z * s)

    def b_life(self, p: float) -> float:
        """Time by which a fraction p (e.g. 0.10 for B10) has failed."""
        return self.eta * (-math.log1p(-p)) ** (1.0 / self.beta)

    def b_life_bounds(self, p: float) -> tuple[float, float]:
        q = math.log(-math.log1p(-p))
        g = np.array([1.0, -q / self.beta])  # d ln t_p / d (ln eta, ln beta)
        s = math.sqrt(float(g @ self.cov_log @ g))
        t = self.b_life(p)
        return t * math.exp(-self.z * s), t * math.exp(self.z * s)

    def cdf(self, t):
        return 1.0 - np.exp(-np.power(np.asarray(t, dtype=float) / self.eta, self.beta))

    def summary(self) -> dict:
        bl, bu = self.beta_bounds()
        el, eu = self.eta_bounds()
        b10 = self.b_life(0.10)
        b10l, b10u = self.b_life_bounds(0.10)
        return {
            "method": self.method, "ci": self.ci,
            "n_failures": self.n_failures, "n_interval": self.n_interval,
            "n_right_censored": self.n_right,
            "beta": self.beta, "beta_lower": bl, "beta_upper": bu,
            "eta": self.eta, "eta_lower": el, "eta_upper": eu,
            "b10": b10, "b10_lower": b10l, "b10_upper": b10u,
            "loglik": self.loglik,
        }


def _loglik(theta, t_f, t_r, iv_a, iv_b) -> float:
    ln_eta, ln_beta = theta
    eta, beta = math.exp(ln_eta), math.exp(ln_beta)
    ll = 0.0
    if len(t_f):
        z = t_f / eta
        ll += np.sum(ln_beta - ln_eta + (beta - 1.0) * np.log(z) - z**beta)
    if len(t_r):
        ll -= np.sum((t_r / eta) ** beta)
    if len(iv_a):
        ra = np.exp(-((iv_a / eta) ** beta))  # R(a); a may be 0 -> 1
        rb = np.exp(-((iv_b / eta) ** beta))
        diff = np.clip(ra - rb, 1e-300, None)
        ll += np.sum(np.log(diff))
    return float(ll)


def _hessian(f, x, rel_step: float = 1e-4) -> np.ndarray:
    """Central-difference Hessian of a scalar function."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    h = rel_step * np.maximum(np.abs(x), 1.0)
    H = np.zeros((n, n))
    for i in range(n):
        for j in range(i, n):
            ei = np.zeros(n)
            ej = np.zeros(n)
            ei[i] = h[i]
            ej[j] = h[j]
            fpp = f(x + ei + ej)
            fpm = f(x + ei - ej)
            fmp = f(x - ei + ej)
            fmm = f(x - ei - ej)
            H[i, j] = H[j, i] = (fpp - fpm - fmp + fmm) / (4 * h[i] * h[j])
    return H


def fit_mle(failures=(), right_censored=(), intervals=(), ci: float = 0.95) -> WeibullFit:
    """Fit a 2-parameter Weibull by maximum likelihood.

    failures: exact failure times; right_censored: times of units still
    running; intervals: (a, b) pairs, failed after a and at or before b.
    """
    t_f = np.asarray(list(failures), dtype=float)
    t_r = np.asarray(list(right_censored), dtype=float)
    iv = np.asarray(list(intervals), dtype=float).reshape(-1, 2)
    if np.any(t_f <= 0) or np.any(t_r <= 0) or np.any(iv[:, 1] <= iv[:, 0]) or np.any(iv < 0):
        raise ValueError("times must be positive and intervals must have a < b")
    n_fail_info = len(t_f) + len(iv)
    if n_fail_info < 2:
        raise ValueError("need at least 2 failures (exact or interval) to fit a Weibull")

    # starting point: regression on failure (or interval midpoint) times
    t_start = np.concatenate([t_f, iv.mean(axis=1)]) if len(iv) else t_f
    try:
        b0, e0 = mrr(t_start, t_r)
    except ValueError:
        b0, e0 = 1.5, float(np.mean(t_start))
    x0 = np.array([math.log(e0), math.log(max(b0, 0.1))])

    def nll(theta):
        try:
            return -_loglik(theta, t_f, t_r, iv[:, 0], iv[:, 1])
        except (OverflowError, FloatingPointError):
            return 1e300

    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        res = optimize.minimize(nll, x0, method="Nelder-Mead",
                                options={"xatol": 1e-10, "fatol": 1e-12, "maxiter": 20000})
        res = optimize.minimize(nll, res.x, method="BFGS", options={"gtol": 1e-9})
        H = _hessian(nll, res.x)
    cov = np.linalg.inv(H)
    if np.any(np.diag(cov) <= 0):
        raise RuntimeError("information matrix is not positive definite")
    return WeibullFit(beta=math.exp(res.x[1]), eta=math.exp(res.x[0]), cov_log=cov,
                      loglik=-float(res.fun), n_failures=len(t_f), n_right=len(t_r),
                      n_interval=len(iv), ci=ci)


def median_ranks(failures, right_censored=()):
    """Plotting positions with Johnson's adjusted ranks and Bernard's
    approximation F = (r - 0.3) / (n + 0.4). Returns (sorted failure times, F)."""
    events = [(float(t), True) for t in failures] + [(float(t), False) for t in right_censored]
    # failures before suspensions at equal times
    events.sort(key=lambda e: (e[0], not e[1]))
    n = len(events)
    prev_rank = 0.0
    times, F = [], []
    for i, (t, failed) in enumerate(events):
        if not failed:
            continue
        reverse_rank = n - i
        rank = prev_rank + (n + 1 - prev_rank) / (1 + reverse_rank)
        prev_rank = rank
        times.append(t)
        F.append((rank - 0.3) / (n + 0.4))
    return np.array(times), np.array(F)


def mrr(failures, right_censored=()) -> tuple[float, float]:
    """Median-rank regression (Y on X: ln(-ln(1-F)) on ln t). Returns (beta, eta)."""
    t, F = median_ranks(failures, right_censored)
    if len(t) < 2:
        raise ValueError("need at least 2 failures for rank regression")
    x = np.log(t)
    y = np.log(-np.log(1.0 - F))
    beta, c = np.polyfit(x, y, 1)
    eta = math.exp(-c / beta)
    return float(beta), float(eta)
