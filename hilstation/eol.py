"""Signal analysis used by the end-of-line steps (pure functions, unit-tested)."""

from __future__ import annotations

import math

import numpy as np

from .dut import canproto
from .dut.canlink import Frame, dut_time_axis


def step_metrics(t, y, t_step: float, y0: float, y1: float, band_pct: float = 2.0,
                 final_window_s: float = 0.1) -> dict:
    """Rise time (10-90 %), overshoot, settling time and steady-state error.

    Same definitions as the firmware repository's SIL metrics
    (tools/design.py:step_metrics) so the numbers are comparable:
    settling is the last time the response is outside +-band_pct of the
    step size, measured from the step.
    """
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    dy = y1 - y0
    if dy == 0:
        raise ValueError("step size is zero")
    m = t >= t_step
    ts, ys = t[m], y[m]
    if len(ts) < 3:
        raise ValueError("not enough samples after the step")
    prog = (ys - y0) / dy
    i10 = int(np.argmax(prog >= 0.1)) if np.any(prog >= 0.1) else None
    i90 = int(np.argmax(prog >= 0.9)) if np.any(prog >= 0.9) else None
    rise = (ts[i90] - ts[i10]) if (i10 is not None and i90 is not None) else math.nan
    peak = ys[int(np.argmax((ys - y0) * np.sign(dy)))]
    overshoot = max(0.0, (peak - y1) / dy * 100.0)
    band = abs(dy) * band_pct / 100.0
    outside = np.where(np.abs(ys - y1) > band)[0]
    settle = (ts[outside[-1]] - t_step) if len(outside) else 0.0
    if len(outside) and outside[-1] == len(ys) - 1:
        settle = math.nan  # never settled inside the record
    fw = ts >= ts[-1] - final_window_s
    sse = float(np.mean(y1 - ys[fw]) / abs(y1) * 100.0) if y1 != 0 else math.nan
    return {"rise_s": float(rise), "overshoot_pct": float(overshoot), "settle_s": float(settle),
            "sse_pct": sse}


def first_index(mask) -> int | None:
    mask = np.asarray(mask, dtype=bool)
    return int(np.argmax(mask)) if mask.any() else None


def trip_time_s(cap, mode: int, fault_bit: int, tick_s: float = 1e-4) -> float | None:
    """Time from the first control tick in ``mode`` to the first tick with
    ``fault_bit`` latched, from a fixture capture. None if it never tripped."""
    i_cmd = first_index(cap["mode"] == mode)
    if i_cmd is None:
        return None
    after = np.arange(len(cap)) >= i_cmd
    i_trip = first_index(after & ((cap["faults"].astype(int) & fault_bit) != 0))
    if i_trip is None:
        return None
    return float((cap["tick"][i_trip] - cap["tick"][i_cmd]) * tick_s)


def telemetry_timing(frames: list[Frame], telem_id: int, hb_id: int) -> dict:
    """Telemetry rate and heartbeat period in the DUT's own clock.

    Uses the uptime carried by heartbeats: rate = TELEM frames between the
    first and last heartbeat / uptime difference. Also counts heartbeat
    rolling-counter gaps (lost frames) and malformed frames.
    """
    hbs = []
    n_telem_between = 0
    counting = False
    bad = 0
    for f in frames:
        if f.tx:
            continue
        if f.arb_id == hb_id:
            try:
                hb = canproto.decode_heartbeat(f.data)
            except ValueError:
                bad += 1
                continue
            hbs.append(hb)
            counting = True
        elif f.arb_id == telem_id:
            if len(f.data) != 8:
                bad += 1
            elif counting:
                n_telem_between += 1
    if len(hbs) < 3:
        return {"telem_rate_hz": math.nan, "hb_period_ms": math.nan, "hb_lost": math.nan,
                "bad_frames": bad, "n_hb": len(hbs)}
    # TELEM frames after the last heartbeat belong to an incomplete interval
    tail = 0
    for f in reversed(frames):
        if f.tx:
            continue
        if f.arb_id == hb_id:
            break
        if f.arb_id == telem_id:
            tail += 1
    span_ms = hbs[-1].uptime_ms - hbs[0].uptime_ms
    rate = (n_telem_between - tail) / (span_ms / 1000.0)
    periods = np.diff([h.uptime_ms for h in hbs])
    lost = sum(((b.counter - a.counter) & 0xFF) - 1 for a, b in zip(hbs, hbs[1:]))
    return {"telem_rate_hz": float(rate), "hb_period_ms": float(np.median(periods)),
            "hb_period_max_ms": float(np.max(periods)), "hb_lost": int(lost), "bad_frames": bad,
            "n_hb": len(hbs)}


def watchdog_trip_s(frames: list[Frame], telem_id: int, hb_id: int,
                    telem_period_ms: float = 10.0) -> float | None:
    """Command-watchdog trip time in DUT time.

    From the first TELEM sent after the last host command reached the DUT to
    the first TELEM reporting the CMD_TIMEOUT fault. Resolution is one
    telemetry period (10 ms).
    """
    frames = sorted(frames, key=lambda f: f.t)
    tx = [f for f in frames if f.tx]
    if not tx:
        return None
    t_last = tx[-1].t
    axis = dut_time_axis(frames, telem_id, hb_id, telem_period_ms)
    after = [(f, tau) for f, tau in axis if f.t > t_last]
    if not after:
        return None
    tau_a = after[0][1]
    for f, tau in after:
        if canproto.decode_telem(f.data).faults & canproto.Fault.CMD_TIMEOUT:
            return (tau - tau_a) / 1000.0
    return None
