"""J1939 HIL sequence: the haul-truck model and the motor controller firmware
on one vcan bus, the station as service tool (SA 0xF9).

Steps run in file order on the station sequencer; every judged value is in
config/limits/j1939_hil.yaml and every step is linked to the requirements in
requirements/j1939_hil.yaml (@pytest.mark.req).
"""

from __future__ import annotations

import bisect
import re
import statistics
import time

import pytest

from hilstation.dut.canproto import Mode
from hilstation.j1939.dm import decode_dm
from hilstation.j1939.ids import (ADDR_GLOBAL, ADDR_NULL, PGN_ACK, PGN_ADDRESS_CLAIMED, PGN_DM1,
                                  PGN_DM2, PGN_DM11, PGN_SOFT, PGN_CI, PGN_TP_CM, PGN_TP_DT,
                                  Name, decode_id, encode_id)
from hilstation.j1939.params import CCVS1, EBC1, EEC1, ERROR, MC_STATUS, VDC2
from hilstation.j1939.timing import fit_dut_clock, period_stats
from hilstation.j1939.tp import ABORT, ABORT_RESOURCES, RTS

pytestmark = pytest.mark.requires_can

FW = 0x80
ENGINE, BRAKES = 0x00, 0x0B
HB_ID = 0x701
TELEM_ID = 0x181
SOFT = b"\x02motor-controller-firmware*0.1.0*"
PROP_A = 0xEF00  # proprietary A (destination specific), used for the 1785-byte transfer


# --------------------------------------------------------------------- helpers
def dtc_str(dtcs, with_oc=True) -> str:
    return ",".join(f"{d.spn}/{d.fmi}" + (f"/{d.oc}" if with_oc else "") for d in dtcs)


def j1939_stats(dut) -> dict:
    text = dut.cmd("motor j1939").text
    out = {}
    for line in text.splitlines():
        m = re.match(r"j1939 (bam|cmdt) ", line)
        prefix = m.group(1) + "_" if m else ""
        for k, v in re.findall(r"(\w+)=(0x[0-9a-fA-F]+|\d+)", line):
            out[prefix + k] = int(v, 0)
    return out


def dut_clock(tester, t_from: float, t_to: float, margin: float = 1.0):
    drained(tester, t_to + margin)
    hbs = [(f.t, int.from_bytes(f.data[2:6], "little")) for f in tester.std_frames
           if f.can_id == HB_ID and t_from - margin <= f.t <= t_to + margin]
    return fit_dut_clock(hbs)


def drained(tester, t1: float, timeout: float = 5.0) -> list:
    """All frames received so far, once the receive thread has processed a
    frame stamped after t1 (the kernel queue may hold a backlog; windows are
    cut by kernel timestamp, not by receive order)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        fr = tester.frames_since(0)
        if fr and fr[-1].t > t1:
            return fr
        time.sleep(0.02)
    return tester.frames_since(0)


def frames(tester, mark: int, pgn: int, sa: int, da: int | None = None):
    out = []
    for f in tester.frames_since(mark):
        j = decode_id(f.can_id)
        if j.pgn == pgn and j.sa == sa and (da is None or j.da == da):
            out.append(f)
    return out


def wait_frames(tester, mark, pgn, sa, pred, timeout):
    """First frame since ``mark`` from ``sa`` with ``pgn`` that satisfies ``pred``;
    scans each received frame once (keeps the receive thread's GIL share)."""
    end = time.monotonic() + timeout
    pos = mark
    while True:
        new = tester.frames_since(pos)
        pos += len(new)
        for f in new:
            j = decode_id(f.can_id)
            if j.pgn == pgn and j.sa == sa and pred(f):
                return f
        if time.monotonic() >= end:
            return None
        time.sleep(0.01)


def soft_like(m, sa, mode):
    return m.pgn == PGN_SOFT and m.sa == sa and m.mode == mode


# ----------------------------------------------------------------------- steps
@pytest.mark.req("J1939-FW-001")
def test_power_on(station, tester, truck, meas, sequence):
    """Truck model running, firmware booted; the firmware claims 0x80."""
    mark = tester.mark()[0]
    boot = station.power_on()
    sequence.run.fw_version = boot.version
    meas.check("firmware_version", boot.version)
    claim = wait_frames(tester, mark, PGN_ADDRESS_CLAIMED, FW, lambda f: True, 3.0)
    meas.check("fw_boot_claim_seen", "yes" if claim else "no")
    meas.info("truck_sim_started", round(truck.t_start, 3))


@pytest.mark.req("J1939-FW-001")
def test_address_claim(station, dut, tester, meas):
    mark = tester.mark()[0]
    tester.request(PGN_ADDRESS_CLAIMED, ADDR_GLOBAL)
    f = wait_frames(tester, mark, PGN_ADDRESS_CLAIMED, FW, lambda f: True, 1.0)
    meas.check("fw_claimed_address", None if f is None else f"0x{decode_id(f.can_id).sa:02x}")
    name = Name.unpack(f.data) if f else None
    meas.check("fw_name_identity", None if name is None else f"0x{name.identity:04x}")
    meas.check("fw_name_arbitrary", None if name is None else str(int(name.arbitrary_address)))
    st = j1939_stats(dut)
    meas.info("fw_j1939_claimed", st.get("claimed"))


@pytest.mark.req("J1939-VEH-001", "J1939-VEH-002", "J1939-VEH-004")
def test_vehicle_broadcast(truck, tester, meas):
    """10 s of the vehicle's broadcast: periods (host clock), decoded values
    against what the model encoded, healthy DM1."""
    truck.wait_until(lambda s: s["t"] > 4.0, 20.0)
    t0 = time.monotonic()
    time.sleep(10.0)
    t1 = time.monotonic()
    last = tester.frames_since(0)[-1].t
    meas.info("tester_rx_backlog_s", round(max(0.0, t1 - last), 3))
    rx = [f for f in drained(tester, t1) if t0 <= f.t <= t1]
    truth = truck.truth(t0 - 1.0)
    vdc2_sent = [x[0] for x in truth if x[1] == VDC2.pgn and t0 <= x[0] <= t1]
    vdc2_rx = [f.t for f in rx if decode_id(f.can_id).pgn == VDC2.pgn]
    meas.info("veh_vdc2_sent_max_gap_ms", round(1000 * max(
        (b - a for a, b in zip(vdc2_sent, vdc2_sent[1:])), default=0.0), 2))
    meas.info("veh_vdc2_rx_max_gap_ms", round(1000 * max(
        (b - a for a, b in zip(vdc2_rx, vdc2_rx[1:])), default=0.0), 2))
    meas.info("veh_vdc2_sent_in_window", len(vdc2_sent))
    meas.info("truck_tx_errors", truck.state().get("tx_errors"))

    # periods
    for pdef, sa, key in ((EEC1, ENGINE, "eec1"), (VDC2, BRAKES, "vdc2"),
                          (CCVS1, ENGINE, "ccvs1"), (EBC1, BRAKES, "ebc1")):
        ts = [f.t * 1000.0 for f in rx if decode_id(f.can_id).pgn == pdef.pgn
              and decode_id(f.can_id).sa == sa]
        st = period_stats(ts, pdef.period_ms)
        meas.check(f"{key}_period_mean_ms", st["mean"])
        meas.check(f"{key}_period_p99_dev_ms", st["p99_dev"])
        meas.info(f"{key}_frames", st["n"])
        meas.info(f"{key}_period_max_dev_ms", round(st["max_dev"], 3))

    # values: each received frame against the model value logged at send time
    by_key: dict = {}
    for t_send, pgn, sa, values in truth:
        by_key.setdefault((pgn, sa), ([], []))
        by_key[(pgn, sa)][0].append(t_send)
        by_key[(pgn, sa)][1].append(values)
    worst, compared, unmatched, worst_where = 0.0, 0, 0, ""
    for f in rx:
        j = decode_id(f.can_id)
        pdef = {EEC1.pgn: EEC1, CCVS1.pgn: CCVS1, EBC1.pgn: EBC1, VDC2.pgn: VDC2}.get(j.pgn)
        if pdef is None:
            continue
        times, vals = by_key.get((j.pgn, j.sa), ([], []))
        i = bisect.bisect_right(times, f.t + 0.0005) - 1  # last value sent before receipt
        if i < 0:
            unmatched += 1
            continue
        enc = vals[i]
        dec = pdef.decode(f.data)
        compared += 1
        for s in pdef.spns:
            want = enc.get(s.name)
            got = dec[s.name]
            if want is None or want == ERROR or got is None or got == ERROR:
                if (want == ERROR) != (got == ERROR):
                    unmatched += 1
                continue
            clamped = min(max(float(want), s.phys_min), s.phys_max)
            err = round(abs(got - clamped) / s.resolution, 9)
            if err > worst:
                worst, worst_where = err, f"{pdef.name}.{s.name}"
    meas.check("veh_value_max_err_lsb", worst)
    meas.check("veh_value_frames_compared", compared)
    meas.check("veh_value_unmatched_frames", unmatched)
    meas.info("veh_value_worst_parameter", worst_where)
    speeds = [CCVS1.decode(f.data)["wheel_based_vehicle_speed"] for f in rx
              if decode_id(f.can_id).pgn == CCVS1.pgn]
    meas.info("veh_speed_range_kmh", f"{min(speeds):.2f}..{max(speeds):.2f}")

    # healthy DM1 from both controllers
    dm1 = [f for f in rx if decode_id(f.can_id).pgn == PGN_DM1
           and decode_id(f.can_id).sa in (ENGINE, BRAKES)]
    n_dtc = sum(len(decode_dm(f.data)[1]) for f in dm1)
    lamps_on = sum(1 for f in dm1 if decode_dm(f.data)[0].amber or decode_dm(f.data)[0].red
                   or decode_dm(f.data)[0].mil or decode_dm(f.data)[0].protect)
    meas.check("veh_dm1_healthy_dtc_count", n_dtc)
    meas.check("veh_dm1_healthy_lamps_on", lamps_on)
    meas.check("veh_dm1_rate_hz", len(dm1) / 2.0 / (t1 - t0))


@pytest.mark.req("J1939-VEH-003")
def test_vehicle_yaw_rate_fault(truck, tester, meas):
    """Inject a yaw-rate sensor offset while driving; DM1 from the brake
    controller, VDC2 error indicator, then removal."""
    truck.wait_until(lambda s: s["vx"] > 5.0 and 8.0 < (s["t"] % 60.0) < 30.0, 70.0)
    mark = tester.mark()[0]
    t_inj = truck.inject("yaw_rate_offset", 0.08)

    def has_dtc(f):
        return bool(decode_dm(f.data)[1])
    f = wait_frames(tester, mark, PGN_DM1, BRAKES, has_dtc, 3.0)
    meas.check("veh_yaw_dtc_latency_s", None if f is None else f.t - t_inj)
    lamps, dtcs = decode_dm(f.data) if f else (None, [])
    meas.check("veh_yaw_dtc", dtc_str(dtcs, with_oc=False) or None)
    meas.check("veh_yaw_dtc_lamp_amber", None if lamps is None else str(lamps.amber))
    time.sleep(0.3)
    vdc2 = [VDC2.decode(x.data)["yaw_rate"] for x in frames(tester, mark, VDC2.pgn, BRAKES)
            if f is not None and x.t > f.t + 0.02]
    meas.check("veh_vdc2_yaw_error_indicator",
               "yes" if vdc2 and all(v == ERROR for v in vdc2) else "no")
    meas.info("veh_vdc2_frames_checked", len(vdc2))

    mark = tester.mark()[0]
    t_clr = truck.clear("yaw_rate_offset")
    g = wait_frames(tester, mark, PGN_DM1, BRAKES, lambda x: not decode_dm(x.data)[1], 4.0)
    meas.check("veh_yaw_dtc_cleared_s", None if g is None else g.t - t_clr)


@pytest.mark.req("J1939-FW-002", "J1939-FW-003")
def test_firmware_broadcast(station, dut, tester, meas):
    """Motor status and DM1 periods on the firmware clock; healthy DM1."""
    t0 = time.monotonic()
    time.sleep(6.5)
    t1 = time.monotonic()
    window = [f for f in drained(tester, t1 + 1.0) if t0 <= f.t <= t1]
    clk = dut_clock(tester, t0, t1)
    meas.info("fw_clock_rate", round(clk.rate, 4))
    meas.info("fw_clock_fit_residual_ms", round(clk.residual_ms, 3))
    status = [f for f in window if decode_id(f.can_id).pgn == MC_STATUS.pgn
              and decode_id(f.can_id).sa == FW]
    st = period_stats([clk.to_dut_ms(f.t) for f in status], 100.0)
    meas.check("fw_status_period_mean_ms", st["mean"])
    # the heartbeat mapping can be off by several ms (12 ms seen on a quiet
    # host), so the deviation is judged on the firmware's own timing record
    meas.info("fw_status_period_max_dev_mapped_ms", round(st["max_dev"], 3))
    fs = j1939_stats(dut)
    meas.info("fw_status_periods_recorded", fs.get("status_periods"))
    meas.check("fw_status_period_max_dev_ms",
               max(abs(fs["status_period_min_us"] - 100000),
                   abs(fs["status_period_max_us"] - 100000)) / 1000.0
               if fs.get("status_periods") else None)
    vm = statistics.fmean(MC_STATUS.decode(f.data)["supply_voltage"] for f in status[-10:])
    meas.check("fw_status_supply_error_v", abs(vm - station.cfg.supply_v))
    dm1 = [f for f in window if decode_id(f.can_id).pgn == PGN_DM1
           and decode_id(f.can_id).sa == FW]
    st = period_stats([clk.to_dut_ms(f.t) for f in dm1], 1000.0)
    meas.check("fw_dm1_period_mean_ms", st["mean"])
    meas.info("fw_dm1_frames", st["n"])
    meas.check("fw_dm1_healthy_dtc_count", sum(len(decode_dm(f.data)[1]) for f in dm1))
    meas.check("fw_dm1_healthy_lamps_on",
               sum(1 for f in dm1 if decode_dm(f.data)[0].pack() != 0))


@pytest.mark.req("J1939-FW-004", "J1939-TP-002")
def test_firmware_requests(station, dut, truck, tester, meas, sequence):
    """Requests to the firmware: SOFT by RTS/CTS and BAM, CI, unsupported PGN;
    BAM spacing of the firmware and of the station."""
    # destination specific: RTS/CTS
    fmark, mmark = tester.mark()
    t_req = tester.request(PGN_SOFT, FW)
    m = tester.wait_message(lambda m: soft_like(m, FW, "cmdt"), 3.0, since=mmark)
    meas.check("fw_soft_cmdt_data", "match" if m and m.data == SOFT else
               ("none" if m is None else m.data.hex()))
    rts = wait_frames(tester, fmark, PGN_TP_CM, FW, lambda f: f.data[0] == RTS, 0.5)
    t_tx = [t for t, cid, d in tester.tx_log if t >= t_req - 0.01
            and decode_id(cid).pgn == 0xEA00][0]
    if rts is not None:
        time.sleep(0.5)
        clk = dut_clock(tester, t_tx - 1.0, rts.t + 0.5)
        meas.check("fw_request_response_ms", clk.to_dut_ms(rts.t) - clk.to_dut_ms(t_tx))
        if m is not None:
            meas.info("fw_soft_cmdt_bytes_per_s", round(len(m.data) / (m.t_end - m.t_start), 1))
    else:
        meas.check("fw_request_response_ms", None)

    # global: BAM, packet spacing on the firmware clock
    fmark, mmark = tester.mark()
    tester.request(PGN_SOFT, ADDR_GLOBAL)
    m = tester.wait_message(lambda m: soft_like(m, FW, "bam"), 3.0, since=mmark)
    meas.check("fw_soft_bam_data", "match" if m and m.data == SOFT else "no")
    if m is not None:
        meas.info("fw_soft_bam_host_seconds", round(m.t_end - m.t_start, 4))
    time.sleep(0.5)
    tp = [f for f in tester.frames_since(fmark) if decode_id(f.can_id).sa == FW
          and decode_id(f.can_id).da == ADDR_GLOBAL
          and decode_id(f.can_id).pgn in (PGN_TP_CM, PGN_TP_DT)]
    if len(tp) >= 2:
        clk = dut_clock(tester, tp[0].t, tp[-1].t)
        gaps = [clk.to_dut_ms(b.t) - clk.to_dut_ms(a.t) for a, b in zip(tp, tp[1:])]
        meas.info("fw_bam_gap_min_mapped_ms", round(min(gaps), 3))
        meas.info("fw_bam_gap_max_mapped_ms", round(max(gaps), 3))
    # judged on the firmware's record of every BAM so far: time between the
    # returns of the synchronous sends, i.e. frames leaving the controller
    fs = j1939_stats(dut)
    meas.info("fw_bam_gaps_recorded", fs.get("bam_gaps"))
    meas.check("fw_bam_gap_min_ms", fs["bam_gap_min_us"] / 1000.0 if fs.get("bam_gaps") else None)
    meas.check("fw_bam_gap_max_ms", fs["bam_gap_max_us"] / 1000.0 if fs.get("bam_gaps") else None)

    # component identification carries the serial number the station gave the unit
    fmark, mmark = tester.mark()
    tester.request(PGN_CI, FW)
    m = tester.wait_message(lambda m: m.pgn == PGN_CI and m.sa == FW, 3.0, since=mmark)
    want = f"MCFW*MC-DRV8871-G474*{sequence.run.serial}*1*".encode()
    meas.check("fw_ci_data", "match" if m and m.data == want else
               ("none" if m is None else m.data.decode(errors="replace")))

    # unsupported PGN, destination specific -> NACK
    fmark, _ = tester.mark()
    tester.request(0x1234, FW)
    f = wait_frames(tester, fmark, PGN_ACK, FW, lambda f: f.data[4] == 0xF9, 1.0)
    meas.check("fw_nack_control", None if f is None else str(f.data[0]))

    # the station's own BAM: 100 bytes to everybody, received by the engine node
    payload = bytes((i * 13 + 5) & 0xFF for i in range(100))
    t_send = time.monotonic()
    tester.send(0xFF20, payload, ADDR_GLOBAL)
    time.sleep(1.2)
    # spacing as received by the engine node (kernel receive timestamps)
    sent = [(t, d) for t, cid, d in truck.engine_frames(t_send - 0.01, 0xF9)
            if decode_id(cid).pgn in (PGN_TP_CM, PGN_TP_DT) and decode_id(cid).da == 0xFF]
    gaps = [(b[0] - a[0]) * 1000.0 for a, b in zip(sent, sent[1:])]
    if sent:
        meas.info("py_bam_100_frames", len(sent))
        meas.info("py_bam_100_seconds", round(sent[-1][0] - sent[0][0], 4))
    meas.check("py_bam_gap_min_ms", min(gaps) if gaps else None)
    meas.check("py_bam_gap_max_ms", max(gaps) if gaps else None)
    got = [x for x in truck.engine_messages() if x[0] == 0xFF20 and x[2] == "bam"]
    meas.check("py_bam_data", "match" if got and got[-1][4] == payload else "no")


@pytest.mark.req("J1939-FW-005", "J1939-FW-006")
def test_firmware_undervoltage_dtc(station, dut, tester, meas):
    """Supply below the UV trip -> DM1 SPN 168 FMI 1; DM11 clear; DM2."""
    can0 = dut.can_stats()
    fmark = tester.mark()[0]
    station.set_supply(8.0)
    f = wait_frames(tester, fmark, PGN_DM1, FW, lambda f: bool(decode_dm(f.data)[1]), 4.0)
    if f is not None:  # the DM1 can precede the first flagged TELEM by up to 10 ms
        drained(tester, f.t + 0.1)
    telem = [x for x in tester.std_frames if x.can_id == TELEM_ID and x.data[7] & 0x04
             and x.t >= (f.t - 2.0 if f else 0)]
    if f is not None and telem:
        time.sleep(0.5)
        clk = dut_clock(tester, telem[0].t, f.t)
        meas.check("fw_uv_dm1_latency_ms", clk.to_dut_ms(f.t) - clk.to_dut_ms(telem[0].t))
    else:
        meas.check("fw_uv_dm1_latency_ms", None)
        if f is not None:  # diagnostics: what the telemetry showed around the DM1
            near = [x for x in tester.std_frames if x.can_id == TELEM_ID
                    and f.t - 2.0 <= x.t <= f.t + 0.5]
            meas.info("fw_uv_telem_frames_near_dm1", len(near))
            meas.info("fw_uv_telem_fault_bytes", sorted({x.data[7] for x in near}))
    can1 = dut.can_stats()
    meas.info("fw_uv_step_can_tx_err", can1["tx_err"] - can0["tx_err"])
    lamps, dtcs = decode_dm(f.data) if f else (None, [])
    meas.check("fw_uv_dtc", dtc_str(dtcs) or None)
    meas.check("fw_uv_lamp_amber", None if lamps is None else str(lamps.amber))
    meas.check("fw_uv_lamp_red", None if lamps is None else str(lamps.red))

    station.set_supply(station.cfg.supply_v)
    station.wait(0.3)
    fmark = tester.mark()[0]
    tester.request(PGN_DM11, FW)
    a = wait_frames(tester, fmark, PGN_ACK, FW, lambda x: x.data[4] == 0xF9, 1.0)
    meas.check("fw_dm11_ack", None if a is None else str(a.data[0]))
    g = wait_frames(tester, fmark, PGN_DM1, FW, lambda x: not decode_dm(x.data)[1], 2.5)
    meas.check("fw_dm1_after_clear_dtcs", "none-received" if g is None else
               str(len(decode_dm(g.data)[1])))
    fmark = tester.mark()[0]
    tester.request(PGN_DM2, FW)
    d2 = wait_frames(tester, fmark, PGN_DM2, FW, lambda x: True, 1.0)
    meas.check("fw_dm2_dtc", None if d2 is None else dtc_str(decode_dm(d2.data)[1]))


@pytest.mark.req("J1939-FW-007")
def test_firmware_two_dtcs_by_bam(station, dut, tester, meas):
    """Command-watchdog trip, then under-voltage: DM1 with two DTCs by BAM."""
    can = station.can
    t_end = time.monotonic() + 0.4
    while time.monotonic() < t_end:
        can.send_cmd(Mode.SPEED, 30.0)
        time.sleep(0.02)
    station.wait(0.5)  # command watchdog (200 ms) trips
    _, mmark = tester.mark()
    station.set_supply(8.0)
    m = tester.wait_message(lambda m: m.pgn == PGN_DM1 and m.sa == FW and m.mode == "bam"
                            and len(decode_dm(m.data)[1]) == 2, 4.0, since=mmark)
    lamps, dtcs = decode_dm(m.data) if m else (None, [])
    meas.check("fw_dm1_bam_dtcs", dtc_str(dtcs) or None)
    meas.check("fw_dm1_bam_lamp_amber", None if lamps is None else str(lamps.amber))
    meas.info("fw_dm1_bam_bytes", None if m is None else len(m.data))
    station.set_supply(station.cfg.supply_v)
    station.wait(0.3)
    left = dut.clear_faults()
    meas.info("faults_left_after_clear", f"0x{left:02x}")


@pytest.mark.req("J1939-FW-008", "J1939-TP-001")
def test_firmware_cmdt_loss_abort_timeout(station, dut, tester, meas):
    """The firmware's RTS/CTS sender: a lost packet, a receiver abort, T3."""
    before = j1939_stats(dut)
    # (1) the station drops data packet 3 once -> asks again with a CTS
    dropped = []

    def drop3(cid, data):
        j = decode_id(cid)
        if j.pgn == PGN_TP_DT and j.sa == FW and j.da == 0xF9 and data[0] == 3 and not dropped:
            dropped.append(3)
            return True
        return False
    tester.rx_drop = drop3
    _, mmark = tester.mark()
    tester.request(PGN_SOFT, FW)
    m = tester.wait_message(lambda m: soft_like(m, FW, "cmdt"), 3.0, since=mmark)
    tester.rx_drop = None
    meas.check("fw_cmdt_after_loss_data", "match" if m and m.data == SOFT else "no")
    mid = j1939_stats(dut)
    meas.check("fw_cmdt_retransmits_delta",
               str(mid.get("cmdt_retransmits", 0) - before.get("cmdt_retransmits", 0)))

    # (2) the station aborts after the first packet (CTS windows of 2 packets)
    tester.tp.cts_window = 2
    aborted = []

    def abort_after_1(cid, data):
        j = decode_id(cid)
        if j.pgn == PGN_TP_DT and j.sa == FW and j.da == 0xF9 and data[0] == 1 and not aborted:
            tester.abort_rx(FW, ABORT_RESOURCES)
            aborted.append(time.monotonic())
        return False
    tester.rx_drop = abort_after_1
    fmark = tester.mark()[0]
    tester.request(PGN_SOFT, FW)
    time.sleep(2.0)
    tester.rx_drop = None
    tester.tp.cts_window = 16
    abort_tx = [t for t, cid, d in tester.tx_log if decode_id(cid).pgn == PGN_TP_CM
                and d[0] == ABORT and aborted and t >= aborted[0] - 0.01]
    late = [f for f in frames(tester, fmark, PGN_TP_DT, FW, 0xF9)
            if abort_tx and f.t > abort_tx[0] + 0.05]
    meas.check("fw_dt_after_abort", str(len(late)) if abort_tx else "no-abort-sent")
    after = j1939_stats(dut)
    meas.check("fw_cmdt_aborted_rx_delta",
               str(after.get("cmdt_aborted_rx", 0) - mid.get("cmdt_aborted_rx", 0)))

    # (3) nobody answers the RTS -> Abort reason 3 after T3
    def drop_rts(cid, data):
        j = decode_id(cid)
        return j.pgn == PGN_TP_CM and j.sa == FW and j.da == 0xF9 and data[0] == RTS
    tester.rx_drop = drop_rts
    fmark = tester.mark()[0]
    tester.request(PGN_SOFT, FW)
    ab = wait_frames(tester, fmark, PGN_TP_CM, FW, lambda f: f.data[0] == ABORT, 3.0)
    tester.rx_drop = None
    rts = [f for f in frames(tester, fmark, PGN_TP_CM, FW) if f.data[0] == RTS]
    meas.check("fw_t3_abort_reason", None if ab is None else str(ab.data[1]))
    if ab is not None and rts:
        time.sleep(0.5)
        clk = dut_clock(tester, rts[0].t, ab.t)
        meas.info("fw_t3_abort_mapped_ms",
                  round(clk.to_dut_ms(ab.t) - clk.to_dut_ms(rts[0].t), 3))
    fs = j1939_stats(dut)
    meas.check("fw_t3_abort_ms", fs["t3_last_us"] / 1000.0
               if ab is not None and fs.get("t3_aborts") else None)
    meas.info("fw_j1939_stats_end", j1939_stats(dut))


@pytest.mark.req("J1939-TP-001")
def test_station_cmdt_1785_bytes(truck, tester, meas):
    """1785-byte RTS/CTS transfer station -> engine node on vcan, one packet lost."""
    payload = bytes((i * 31 + 7) & 0xFF for i in range(1785))
    truck.engine_rx_drop([7])
    n_ev = len(truck.engine_events())
    t0 = time.monotonic()
    tester.send(PROP_A, payload, ENGINE)
    deadline = time.monotonic() + 10.0
    got = []
    while time.monotonic() < deadline and not got:
        got = [x for x in truck.engine_messages() if x[0] == PROP_A and x[3] == 1785]
        time.sleep(0.05)
    truck.engine_rx_drop([])
    meas.check("py_cmdt_1785_data", "match" if got and got[-1][4] == payload else "no")
    ev = truck.engine_events()[n_ev:]
    meas.check("py_cmdt_1785_retransmit_requests",
               str(sum(1 for e in ev if e[1] == "retransmit_request")))
    done = [e for e in tester.tp.events if e.kind == "tx_done" and e.pgn == PROP_A]
    if done and got:
        meas.info("py_cmdt_1785_seconds", round(got[-1][6] - got[-1][5], 4))
        meas.info("py_cmdt_1785_bytes_per_s", round(1785 / (got[-1][6] - got[-1][5]), 0))
    meas.info("py_cmdt_1785_wall_s", round(time.monotonic() - t0, 3))


@pytest.mark.req("J1939-FW-009")
def test_firmware_address_conflict(dut, tester, meas):
    """Last step: the firmware gives up 0x80 until the next power-on.
    A competing claim for 0x80 with a higher NAME is defended; one with a
    lower NAME wins, after which the firmware sends Cannot Claim from 0xFE,
    stops sending from 0x80 and answers a request for Address Claimed with
    Cannot Claim."""
    fw_name = Name(identity=0x1A4B, function=0xFE)
    claim_id = encode_id(6, PGN_ADDRESS_CLAIMED, FW, ADDR_GLOBAL)

    def ac_from(sa):
        return lambda f: decode_id(f.can_id).sa == sa and Name.unpack(f.data) == fw_name

    # higher NAME (industry group 1): the firmware defends 0x80
    mark = tester.mark()[0]
    tester.send_frame(claim_id, Name(identity=0x1A4B, function=0xFE, industry_group=1).to_bytes())
    f = wait_frames(tester, mark, PGN_ADDRESS_CLAIMED, FW, ac_from(FW), 1.0)
    meas.check("fw_ac_defended", "yes" if f else "no")

    # lower NAME (function 0): the firmware loses 0x80
    mark = tester.mark()[0]
    t_claim = time.monotonic()
    tester.send_frame(claim_id, Name(identity=0x1A4B, function=0x00).to_bytes())
    f = wait_frames(tester, mark, PGN_ADDRESS_CLAIMED, ADDR_NULL, ac_from(ADDR_NULL), 1.0)
    meas.check("fw_ac_cannot_claim_sent", "yes" if f else "no")
    time.sleep(1.5)
    t_end = time.monotonic()
    after = [x for x in drained(tester, t_end) if t_claim + 0.05 <= x.t <= t_end
             and decode_id(x.can_id).sa == FW]
    meas.check("fw_ac_frames_from_0x80_after_loss", len(after))

    mark = tester.mark()[0]
    tester.request(PGN_ADDRESS_CLAIMED, ADDR_GLOBAL)
    f = wait_frames(tester, mark, PGN_ADDRESS_CLAIMED, ADDR_NULL, ac_from(ADDR_NULL), 1.0)
    meas.check("fw_ac_request_answered_cannot_claim", "yes" if f else "no")
    meas.check("fw_ac_lost_flag", str(j1939_stats(dut).get("lost")))
