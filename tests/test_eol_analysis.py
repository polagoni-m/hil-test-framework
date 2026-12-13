import math

import numpy as np
import pytest

from hilstation.dut import canproto
from hilstation.dut.canlink import Frame, dut_time_axis
from hilstation.eol import step_metrics, telemetry_timing, trip_time_s, watchdog_trip_s


def test_step_metrics_first_order_reference():
    # y = 1 - exp(-t/tau): rise 10-90 % = tau ln 9, no overshoot, 2 % settling = tau ln 50
    tau = 0.03
    t = np.arange(0, 0.5, 1e-5)
    y = 120.0 * (1 - np.exp(-t / tau))
    m = step_metrics(t, y, 0.0, 0.0, 120.0)
    assert m["rise_s"] == pytest.approx(tau * math.log(9), abs=2e-5)
    assert m["overshoot_pct"] == 0.0
    assert m["settle_s"] == pytest.approx(tau * math.log(50), abs=2e-5)
    assert abs(m["sse_pct"]) < 1e-3


def test_step_metrics_second_order_overshoot():
    # underdamped: overshoot = exp(-zeta pi / sqrt(1 - zeta^2))
    zeta, wn = 0.5, 60.0
    t = np.arange(0, 1.0, 1e-5)
    wd = wn * math.sqrt(1 - zeta**2)
    y = 1 - np.exp(-zeta * wn * t) * (np.cos(wd * t) + zeta / math.sqrt(1 - zeta**2) *
                                      np.sin(wd * t))
    m = step_metrics(t, y, 0.0, 0.0, 1.0)
    expected = 100 * math.exp(-zeta * math.pi / math.sqrt(1 - zeta**2))
    assert m["overshoot_pct"] == pytest.approx(expected, rel=1e-3)


def test_step_metrics_never_settles_or_rises():
    t = np.linspace(0, 1, 101)
    m = step_metrics(t, 0.5 * np.ones_like(t), 0.0, 0.0, 1.0)
    assert math.isnan(m["rise_s"]) and math.isnan(m["settle_s"])


def _cap(modes, faults, tick0=1000):
    n = len(modes)
    dtype = [("tick", "f8"), ("mode", "f8"), ("faults", "f8")]
    a = np.zeros(n, dtype=dtype)
    a["tick"] = np.arange(tick0, tick0 + n)
    a["mode"] = modes
    a["faults"] = faults
    return a


def test_trip_time():
    modes = [0] * 5 + [3] * 20
    faults = [0] * 16 + [1] * 9
    assert trip_time_s(_cap(modes, faults), 3, 0x01) == pytest.approx(11e-4)
    assert trip_time_s(_cap(modes, [0] * 25), 3, 0x01) is None
    assert trip_time_s(_cap([0] * 25, faults), 3, 0x01) is None
    # a fault bit set before the command does not count
    assert trip_time_s(_cap(modes, [2] * 25), 3, 0x01) is None


def _hb(uptime, counter, t):
    import struct
    return Frame(t, 0x701, struct.pack("<BBIBB", 1, 0, uptime, 0, counter))


def _telem(t, faults=0):
    import struct
    return Frame(t, 0x181, struct.pack("<hhHBB", 0, 0, 12000, 0, faults))


def _stream(n_periods, start_ms=1000, lost=(), timeout_after_ms=None):
    """Frames as the firmware sends them: TELEM every 10 ms, HB after every 10th."""
    frames, counter = [], 0
    for k in range(n_periods):
        up = start_ms + 10 * k
        f = canproto.Fault.CMD_TIMEOUT if timeout_after_ms and up >= timeout_after_ms else 0
        frames.append(_telem(up / 1000, f))
        if k % 10 == 0:
            if k // 10 not in lost:
                frames.append(_hb(up, counter, up / 1000 + 1e-5))
            counter = (counter + 1) & 0xFF
    return frames


def test_telemetry_timing_nominal_and_lost_frames():
    r = telemetry_timing(_stream(61), 0x181, 0x701)
    assert r["telem_rate_hz"] == pytest.approx(100.0)
    assert r["hb_period_ms"] == pytest.approx(100.0)
    assert r["hb_lost"] == 0 and r["n_hb"] == 7
    r = telemetry_timing(_stream(61, lost=(3,)), 0x181, 0x701)
    assert r["hb_lost"] == 1
    assert math.isnan(telemetry_timing(_stream(15), 0x181, 0x701)["telem_rate_hz"])


def test_dut_time_axis_alignment():
    axis = dut_time_axis(_stream(25), 0x181, 0x701)
    # TELEM frames after the first heartbeat (uptime 1000) are at 1010, 1020, ...
    assert [tau for _, tau in axis[:3]] == [1010, 1020, 1030]
    assert all(abs(f.t * 1000 - tau) < 1e-6 for f, tau in axis)


def test_watchdog_trip_time():
    frames = _stream(60, timeout_after_ms=1000 + 205 + 200)
    t_last_cmd = 1.205 + 0.001  # host sent the last command just after TELEM at 1205 ms
    frames.append(Frame(t_last_cmd, 0x201, b"\x00" * 8, tx=True))
    wd = watchdog_trip_s(frames, 0x181, 0x701)
    # first TELEM after the command: 1210 ms; first TELEM with the fault: 1410 ms
    assert wd == pytest.approx(0.200)
    assert watchdog_trip_s(_stream(60), 0x181, 0x701) is None  # no command sent
