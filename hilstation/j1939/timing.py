"""Timing analysis for the J1939 HIL sequence.

The firmware on native_sim does not run in real time, so its timing is
judged on its own clock: the motor controller's 11-bit heartbeat
(0x700 + node, 10 Hz) carries the firmware uptime in ms. Each heartbeat is
one (host receive time, uptime) pair; a host timestamp is mapped to
firmware milliseconds by linear interpolation between the neighbouring
heartbeats (100 ms of firmware time apart). A single least-squares line
is not used for mapping: under host load native_sim's rate against wall
clock changes within seconds (RMS residuals of 12-277 ms were seen), so
the line's rate and residual are kept only as diagnostics.
Simulated vehicle messages come from a host process and are judged on
the host's CLOCK_MONOTONIC (kernel receive timestamps converted in
hilstation/j1939/node.py; the wall clock is not used because it can be
stepped).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class DutClock:
    rate: float  # DUT ms per host ms (least-squares line, diagnostic)
    offset_ms: float  # DUT ms at host t = 0 (least-squares line)
    residual_ms: float  # RMS residual of the line
    n: int
    host_s: tuple = ()  # heartbeat host times [s], increasing
    dut_ms: tuple = ()  # heartbeat uptimes [ms]

    def to_dut_ms(self, t_host: float) -> float:
        """Firmware ms at host time t_host: interpolation between heartbeats,
        the fitted rate beyond the first / last heartbeat."""
        if not self.host_s:
            return self.rate * t_host * 1000.0 + self.offset_ms
        h, d = self.host_s, self.dut_ms
        if t_host <= h[0]:
            return d[0] - self.rate * (h[0] - t_host) * 1000.0
        if t_host >= h[-1]:
            return d[-1] + self.rate * (t_host - h[-1]) * 1000.0
        return float(np.interp(t_host, h, d))


def fit_dut_clock(heartbeats: list[tuple[float, int]]) -> DutClock:
    """heartbeats: (host time [s], uptime [ms]) pairs."""
    if len(heartbeats) < 3:
        raise ValueError("need at least 3 heartbeats to fit the DUT clock")
    t = np.array([h[0] for h in heartbeats])
    u = np.array([h[1] for h in heartbeats], dtype=float)
    t0 = t[0]
    a, b = np.polyfit((t - t0) * 1000.0, u, 1)
    res = u - (a * (t - t0) * 1000.0 + b)
    order = np.argsort(t)
    return DutClock(float(a), float(b - a * t0 * 1000.0), float(np.sqrt(np.mean(res ** 2))),
                    len(t), tuple(float(x) for x in t[order]), tuple(float(x) for x in u[order]))


def periods_ms(times_ms: list[float]) -> list[float]:
    return [b - a for a, b in zip(times_ms, times_ms[1:])]


def period_stats(times_ms: list[float], nominal_ms: float) -> dict:
    """Mean period, 99th percentile and maximum of |period - nominal|."""
    p = np.array(periods_ms(times_ms))
    if p.size == 0:
        return {"n": len(times_ms), "mean": math.nan, "p99_dev": math.nan, "max_dev": math.nan}
    dev = np.abs(p - nominal_ms)
    return {"n": len(times_ms), "mean": float(p.mean()),
            "p99_dev": float(np.percentile(dev, 99)), "max_dev": float(dev.max()),
            "min": float(p.min()), "max": float(p.max())}
