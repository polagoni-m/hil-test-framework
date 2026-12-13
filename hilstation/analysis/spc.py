"""Process capability and individuals (I-MR) control charts.

Definitions (AIAG SPC manual / Montgomery, "Introduction to Statistical
Quality Control"):

* sigma_within  = MRbar / d2, d2 = 1.128 for moving ranges of 2
* sigma_overall = sample standard deviation (ddof = 1)
* Cp  = (USL - LSL) / (6 sigma_within)
* Cpk = min(USL - mean, mean - LSL) / (3 sigma_within)
* Pp, Ppk: the same with sigma_overall
* One-sided limits: only the existing side is used (Cpk = Cpu or Cpl), Cp
  is undefined.
* I chart: mean +- 3 sigma_within (= 2.66 MRbar); MR chart UCL = 3.267 MRbar.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

D2_N2 = 1.128
D4_N2 = 3.267


@dataclass
class Capability:
    n: int
    mean: float
    sigma_within: float
    sigma_overall: float
    lsl: float | None
    usl: float | None
    cp: float | None
    cpk: float | None
    pp: float | None
    ppk: float | None
    n_out_of_spec: int

    def to_dict(self) -> dict:
        return asdict(self)


def _ratio(num: float, den: float) -> float | None:
    if den <= 0 or not math.isfinite(den):
        return None
    return num / den


def sigma_within_mr(x) -> float:
    x = np.asarray(x, dtype=float)
    if len(x) < 2:
        return math.nan
    return float(np.mean(np.abs(np.diff(x))) / D2_N2)


def capability(values, lsl: float | None, usl: float | None) -> Capability:
    x = np.asarray([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    if len(x) < 2:
        raise ValueError("capability needs at least 2 values")
    if lsl is None and usl is None:
        raise ValueError("capability needs at least one specification limit")
    mean = float(np.mean(x))
    s_w = sigma_within_mr(x)
    s_o = float(np.std(x, ddof=1))

    def indices(sigma: float):
        cpu = _ratio(usl - mean, 3 * sigma) if usl is not None else None
        cpl = _ratio(mean - lsl, 3 * sigma) if lsl is not None else None
        cp = _ratio(usl - lsl, 6 * sigma) if (usl is not None and lsl is not None) else None
        sides = [c for c in (cpu, cpl) if c is not None]
        return cp, (min(sides) if sides else None)

    cp, cpk = indices(s_w)
    pp, ppk = indices(s_o)
    oos = int(np.sum((x < lsl) if lsl is not None else 0) + np.sum((x > usl) if usl is not None
                                                                     else 0))
    return Capability(len(x), mean, s_w, s_o, lsl, usl, cp, cpk, pp, ppk, oos)


@dataclass
class ImrChart:
    x: np.ndarray
    center: float
    ucl: float
    lcl: float
    mr: np.ndarray
    mr_bar: float
    mr_ucl: float
    out_of_control: np.ndarray  # indices of points beyond the I-chart limits


def imr_chart(values) -> ImrChart:
    x = np.asarray(values, dtype=float)
    mr = np.abs(np.diff(x))
    mr_bar = float(np.mean(mr))
    center = float(np.mean(x))
    ucl = center + 3 * mr_bar / D2_N2
    lcl = center - 3 * mr_bar / D2_N2
    ooc = np.where((x > ucl) | (x < lcl))[0]
    return ImrChart(x, center, ucl, lcl, mr, mr_bar, D4_N2 * mr_bar, ooc)


def first_pass_yield(results: list[str]) -> float:
    if not results:
        return math.nan
    return sum(1 for r in results if r == "PASS") / len(results)


def pareto(categories: list[str]) -> list[tuple[str, int, float]]:
    """(category, count, cumulative %) sorted by count, descending."""
    counts: dict[str, int] = {}
    for c in categories:
        counts[c] = counts.get(c, 0) + 1
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    total = sum(counts.values())
    out, cum = [], 0
    for name, n in items:
        cum += n
        out.append((name, n, 100.0 * cum / total))
    return out
