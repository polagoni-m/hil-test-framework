"""Timing analysis for the J1939 HIL sequence.

The firmware on native_sim does not run in real time, so its timing is
judged on its own clock: the motor controller's 11-bit heartbeat
(0x700 + node, 10 Hz) carries the firmware uptime in ms. Each heartbeat is
one (host receive time, uptime) pair. A host timestamp is mapped to
firmware milliseconds with a least-squares line through the heartbeats
within +-0.5 s of it (about 10 heartbeats). Local, because under host
load native_sim's rate against the host clock changes within seconds (one
line over a 6.5 s window left RMS residuals of 12-277 ms); a line rather
than interpolation between the two neighbours, because a heartbeat's
uptime is read before a send that can wait up to 5 ms for the transmit
slot, and a single late heartbeat would bend a 50 ms interval by that much.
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

    half_window_s: float = 0.5

    def to_dut_ms(self, t_host: float) -> float:
        """Firmware ms at host time t_host: least-squares line through the
        heartbeats within +-half_window_s (the whole-window line if fewer
        than 3 heartbeats are that close)."""
        if not self.host_s:
            return self.rate * t_host * 1000.0 + self.offset_ms
        h = np.asarray(self.host_s)
        d = np.asarray(self.dut_ms)
        sel = np.abs(h - t_host) <= self.half_window_s
        if sel.sum() < 3:
            return self.rate * t_host * 1000.0 + self.offset_ms
        hs, ds = h[sel], d[sel]
        a, b = np.polyfit((hs - t_host) * 1000.0, ds, 1)
        return float(b)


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
