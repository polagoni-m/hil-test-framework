"""End-of-line test sequence for the motor controller (DRV8871 + NUCLEO-G474RE
firmware), run against the firmware on Zephyr native_sim.

Steps run in file order. Limits, units, retries and the critical flags are
in config/limits/motor_controller_eol.yaml; the reasoning behind each limit
is in its ``rationale`` field and in the README.

Timing that matters to the DUT is measured in the DUT's own clock (control
ticks from the fixture capture, heartbeat uptime on CAN), because native_sim
does not run at exactly wall-clock speed.
"""

from __future__ import annotations

import statistics
import time

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402

from hilstation.dut.canproto import Fault, Mode  # noqa: E402
from hilstation.eol import step_metrics, telemetry_timing, trip_time_s, watchdog_trip_s  # noqa: E402

TICK_S = 1e-4  # firmware control period
SPEED_STEP_RPM = 120.0
LOAD_NM = 0.004  # motor-shaft load torque used by the firmware's own SIL load-step test


def _safe_state(station, dut) -> None:
    """Bring fixture and DUT back to idle between steps."""
    dut.stop()
    station.set_load(0.0)
    station.lock_rotor(False)


def _avg(fn, n: int = 5) -> float:
    return statistics.fmean(fn() for _ in range(n))


# 1 ---------------------------------------------------------------------------
def test_power_on(station, meas, sequence):
    boot = station.power_on()
    sequence.run.fw_version = boot.version
    meas.info("boot_wall_s", round(boot.boot_s, 3))
    meas.check("supply_voltage", station.psu.measure_voltage())
    station.wait(0.05)
    meas.measure("idle_supply_current", lambda: _avg(station.psu.measure_current))
    meas.check("calibration_state", boot.cal_state)


# 2 ---------------------------------------------------------------------------
def test_firmware_identity(dut, meas):
    meas.check("firmware_version", dut.boot.version)
    meas.check("firmware_board", dut.boot.board)
    st = dut.status()
    meas.check("idle_fault_flags", f"0x{st['faults']:02x}")


# 3 ---------------------------------------------------------------------------
def test_shell_responsiveness(dut, meas):
    def worst_latency():
        lat = []
        for _ in range(20):
            t0 = time.monotonic()
            dut.status()
            lat.append(time.monotonic() - t0)
        return max(lat) * 1000.0

    meas.measure("shell_latency_max_ms", worst_latency)


# 4 ---------------------------------------------------------------------------
def test_supply_sense_and_undervoltage(station, dut, meas):
    """VM sense accuracy at 12 V, then the under-voltage trip point."""

    def vm_error():
        ref = _avg(station.psu.measure_voltage, 3)
        fw = _avg(lambda: dut.status()["vm"], 3)
        return (fw - ref) / ref * 100.0

    meas.measure("vm_sense_error_pct", vm_error)

    trip_v = None
    try:
        v = 9.80
        while v >= 8.40 - 1e-9:
            station.set_supply(v)
            station.wait(0.012)  # 2 ms filter + 5 ms persistence, with margin
            if dut.status()["faults"] & Fault.UNDERVOLTAGE:
                trip_v = station.psu.measure_voltage()
                break
            v = round(v - 0.05, 2)
    finally:
        station.set_supply(station.cfg.supply_v)
        station.wait(0.02)
    meas.check("uv_trip_voltage", trip_v)
    meas.check("uv_fault_cleared", f"0x{dut.clear_faults():02x}")


# 5 ---------------------------------------------------------------------------
def test_current_sense_locked_rotor(station, dut, meas):
    """0.8 A current command into a locked rotor; compare the firmware's
    current readings with the bench meters."""
    station.lock_rotor(True)
    try:
        dut.set_current(0.8)
        station.wait(0.05)

        def readings():
            psu_i = _avg(station.psu.measure_current)
            dmm_i = _avg(station.dmm.measure_dc_current)
            fw = [dut.status() for _ in range(5)]
            fw_bus = statistics.fmean(s["i_bus"] for s in fw)
            fw_hat = statistics.fmean(s["i_hat"] for s in fw)
            return {
                "locked_rotor_current": dmm_i,
                "bus_current_sense_error_ma": (fw_bus - psu_i) * 1000.0,
                "armature_estimate_error_pct": (fw_hat - dmm_i) / dmm_i * 100.0,
            }

        meas.measure_many(["locked_rotor_current", "bus_current_sense_error_ma",
                           "armature_estimate_error_pct"], readings)
    finally:
        _safe_state(station, dut)
        station.wait(0.05)


# 6 ---------------------------------------------------------------------------
def test_speed_step_response(station, dut, meas):
    """0 -> 120 rpm step, no load. Step metrics from the fixture's reference
    speed channel; steady state checked with the dynamometer."""
    fig_data = {}

    def step():
        dut.stop()
        station.wait(0.4)
        dut.capture_start(800, 10)  # 800 samples x 1 ms
        dut.set_speed(SPEED_STEP_RPM)
        cap = dut.capture_read()
        i0 = int(np.argmax(cap["mode"] == Mode.SPEED))
        t = (cap["tick"] - cap["tick"][i0]) * TICK_S
        sm = step_metrics(t, cap["rpm_true"], 0.0, 0.0, SPEED_STEP_RPM)
        fig_data.update(t=t, rpm=cap["rpm_true"], est=cap["omega"] * 60 / (2 * np.pi * 47.0),
                        i=cap["i_true"])
        return {
            "speed_rise_ms": sm["rise_s"] * 1000.0,
            "speed_overshoot_pct": sm["overshoot_pct"],
            "speed_settling_ms": sm["settle_s"] * 1000.0,
        }

    meas.measure_many(["speed_rise_ms", "speed_overshoot_pct", "speed_settling_ms"], step)

    station.wait(0.2)
    meas.measure("speed_120rpm_dyno", lambda: _avg(station.dyno.measure_speed_rpm))
    meas.check("speed_estimate_error_rpm",
               _avg(lambda: dut.status()["speed_rpm"]) - _avg(station.dyno.measure_speed_rpm))
    meas.measure("no_load_current_120rpm", lambda: _avg(station.dmm.measure_dc_current))

    if fig_data:
        fig, ax = plt.subplots(2, 1, figsize=(7, 4.5), sharex=True)
        ax[0].plot(fig_data["t"] * 1e3, fig_data["rpm"], label="reference (fixture)")
        ax[0].plot(fig_data["t"] * 1e3, fig_data["est"], lw=0.8, label="firmware estimate")
        ax[0].axhline(SPEED_STEP_RPM, color="k", lw=0.5, ls="--")
        ax[0].set_ylabel("output speed [rpm]")
        ax[0].legend(loc="lower right")
        ax[1].plot(fig_data["t"] * 1e3, fig_data["i"])
        ax[1].set_ylabel("armature current [A]")
        ax[1].set_xlabel("time from command [ms] (DUT clock)")
        fig.tight_layout()
        meas.attach_figure("speed_step", fig)
        plt.close(fig)


# 7 ---------------------------------------------------------------------------
def test_load_regulation(station, dut, meas):
    """Apply the rated test load with the dynamometer while holding 120 rpm."""
    try:
        station.set_load(LOAD_NM)
        station.wait(0.4)
        meas.measure("speed_under_load_dyno", lambda: _avg(station.dyno.measure_speed_rpm))
        meas.measure("load_current_120rpm", lambda: _avg(station.dmm.measure_dc_current))
    finally:
        _safe_state(station, dut)
        station.wait(0.3)


# 8 ---------------------------------------------------------------------------
def test_overcurrent_trip(station, dut, meas):
    """Open-loop duty 0.6 into a locked rotor must trip the over-current
    fault (the DRV8871 current regulation alone would hold ~2.1 A)."""
    station.lock_rotor(True)
    cap = None
    try:
        dut.capture_start(400, 1)  # 40 ms at 10 kHz
        dut.set_duty(0.6)
        cap = dut.capture_read()
        tt = trip_time_s(cap, Mode.DUTY, Fault.OVERCURRENT, TICK_S)
        meas.check("oc_trip_time_ms", None if tt is None else tt * 1000.0)
        meas.check("oc_peak_current", float(np.max(cap["i_true"])))
        meas.check("oc_safe_state_duty", float(abs(cap["duty"][-1])))
    finally:
        _safe_state(station, dut)
        station.wait(0.02)
    meas.check("oc_fault_cleared", f"0x{dut.clear_faults():02x}")


# 9 ---------------------------------------------------------------------------
def test_stall_detection(station, dut, meas):
    """60 rpm command into a locked rotor: stall fault after ~500 ms."""
    station.lock_rotor(True)
    try:
        dut.capture_start(3500, 2)  # 700 ms
        dut.set_speed(60.0)
        cap = dut.capture_read()
        tt = trip_time_s(cap, Mode.SPEED, Fault.STALL, TICK_S)
        meas.check("stall_trip_time_ms", None if tt is None else tt * 1000.0)
    finally:
        _safe_state(station, dut)
        station.wait(0.02)
    meas.check("stall_fault_cleared", f"0x{dut.clear_faults():02x}")


# 10 --------------------------------------------------------------------------
@pytest.mark.requires_can
def test_can_telemetry(station, dut, meas):
    can = station.can

    def listen():
        mark = can.mark()
        station.wait(0.6)
        return telemetry_timing(can.frames_since(mark), can.telem_id, can.hb_id)

    timing = {}

    def rates():
        timing.update(listen())
        return {"can_telem_rate_hz": timing["telem_rate_hz"],
                "can_heartbeat_period_ms": timing["hb_period_ms"],
                "can_frames_lost": timing["hb_lost"]}

    meas.measure_many(["can_telem_rate_hz", "can_heartbeat_period_ms", "can_frames_lost"], rates)
    meas.info("can_heartbeats_seen", timing.get("n_hb"))

    # telemetry content: supply voltage in TELEM vs the supply's own reading
    from hilstation.dut.canproto import decode_telem

    mark = can.mark()
    station.wait(0.1)
    vms = [decode_telem(f.data).vm_v for f in can.frames_since(mark) if f.arb_id == can.telem_id]
    ref = station.psu.measure_voltage()
    meas.check("can_telem_vm_error_pct",
               (statistics.fmean(vms) - ref) / ref * 100.0 if vms else None)


# 11 --------------------------------------------------------------------------
@pytest.mark.requires_can
def test_can_control_crc_and_watchdog(station, dut, meas):
    """Drive the motor over CAN, inject frames with a bad CRC, then stop
    sending and time the command watchdog."""
    can = station.can
    from hilstation.dut.canproto import decode_telem

    before = dut.can_stats()
    mark = can.mark()
    t_end = dut.sim_time() + 0.8
    sent = corrupted = 0
    # at least 0.8 s of DUT time and 20 valid frames; a bad-CRC frame after
    # valid frames 5, 10 and 15
    while dut.sim_time() < t_end or sent < 20:
        can.send_cmd(Mode.SPEED, 60.0)
        sent += 1
        if sent in (5, 10, 15):
            can.send_cmd(Mode.SPEED, 150.0, corrupt_crc=True)
            corrupted += 1
        time.sleep(0.02)
    # last valid command was just sent; watch the watchdog trip
    t_last = time.time()
    station.wait(0.4)
    frames = can.frames_since(mark)
    after = dut.can_stats()

    telem_before_stop = [decode_telem(f.data) for f in frames
                         if f.arb_id == can.telem_id and not f.tx and f.t <= t_last]
    speeds = [t.speed_rpm for t in telem_before_stop[-10:]]
    meas.check("can_speed_tracking_rpm", statistics.fmean(speeds) if speeds else None)
    meas.check("can_crc_rejects", str(after["rx_rejected"] - before["rx_rejected"]))
    meas.info("can_cmd_frames_sent", sent)
    meas.info("can_bad_crc_frames_sent", corrupted)
    wd = watchdog_trip_s(frames, can.telem_id, can.hb_id)
    meas.check("watchdog_trip_time_ms", None if wd is None else wd * 1000.0)

    station.wait(0.6)
    meas.check("coast_speed_after_timeout", abs(station.dyno.measure_speed_rpm()))
    meas.check("watchdog_fault_cleared", f"0x{dut.clear_faults():02x}")
