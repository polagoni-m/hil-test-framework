"""UDS (ISO 14229) diagnostic sequence for the motor controller firmware.

The firmware runs on Zephyr native_sim with its CAN controller on a host
virtual CAN interface (vcan). The tester is python-can + can-isotp
(ISO 15765-2) + udsoncan, with raw requests for the negative tests that
udsoncan refuses to build. Steps run in file order; every response code is
judged against config/limits/motor_controller_uds.yaml, so the HTML report
lists each positive and negative response path.

Times that matter to the server (S3, the security-access lockout) are taken
on the DUT's own clock (``fixture truth``), because native_sim does not run
at exactly wall-clock speed. Download throughput is host wall clock on vcan,
which has no bit timing.

Security access uses the firmware's demonstration seed/key transform. It is
not cryptographic.
"""

from __future__ import annotations

import json
import time

import pytest

from hilstation.dut.canproto import Mode
from hilstation.dut.uds_tester import (
    DID_ACTIVE_SESSION,
    DID_BUS_CURRENT,
    DID_BUS_VOLTAGE,
    DID_CAL_I_MAX,
    DID_FAULT_FLAGS,
    DID_MOTOR_SPEED,
    DID_SERIAL,
    DID_SLOT2_STATUS,
    DID_SW_VERSION,
    SLOT2_ADDR,
    SLOT2_SIZE,
    SLOT_STATES,
    crc32,
    make_test_image,
    security_key,
)

pytestmark = pytest.mark.requires_can

ALL_DIDS = (DID_ACTIVE_SESSION, DID_SERIAL, DID_SW_VERSION, DID_SLOT2_STATUS, DID_MOTOR_SPEED,
            DID_BUS_VOLTAGE, DID_BUS_CURRENT, DID_FAULT_FLAGS, DID_CAL_I_MAX)


def _b(*parts) -> bytes:
    out = b""
    for p in parts:
        out += bytes([p]) if isinstance(p, int) else bytes(p)
    return out


def _u32(v: int) -> bytes:
    return v.to_bytes(4, "big")


def _u16(v: int) -> bytes:
    return v.to_bytes(2, "big")


def _session(uds) -> str:
    return f"0x{uds.read_dids(DID_ACTIVE_SESSION)[DID_ACTIVE_SESSION]:02X}"


def _speed_rpm(uds) -> float:
    return uds.read_dids(DID_MOTOR_SPEED)[DID_MOTOR_SPEED] / 10.0


def _goto(uds, *sessions: int) -> None:
    for s in sessions:
        r = uds.session(s)
        assert r.positive, f"10 {s:02X} -> {r.data.hex()}"


def _unlock(uds) -> None:
    seed = uds.request(b"\x27\x01")
    assert seed.positive, seed.data.hex()
    key = security_key(int.from_bytes(seed.data[2:6], "big"))
    r = uds.request(b"\x27\x02" + _u32(key))
    assert r.positive, r.data.hex()


def _wait_idle(uds, timeout: float = 10.0) -> None:
    """Wait for three readings in a row below the server's 5 rpm idle bound."""
    deadline = time.monotonic() + timeout
    below = 0
    while below < 3:
        below = below + 1 if abs(_speed_rpm(uds)) < 5.0 else 0
        if time.monotonic() > deadline:
            raise AssertionError("motor did not come to rest")
        time.sleep(0.05)


def _spin_up(station, dut, rpm: float = 100.0) -> None:
    dut.set_speed(rpm)
    station.wait(0.5)


def _erase_req(addr: int, size: int) -> bytes:
    return _b(0x31, 0x01, 0xFF, 0x00, 0x44, _u32(addr), _u32(size))


def _rd_req(addr: int, size: int, dfi: int = 0x00, alfid: int = 0x44) -> bytes:
    return _b(0x34, dfi, alfid, _u32(addr), _u32(size))


# 1 ---------------------------------------------------------------------------
def test_power_on(station, meas, sequence):
    boot = station.power_on()
    sequence.run.fw_version = boot.version
    meas.check("firmware_version", boot.version)


# 2 ---------------------------------------------------------------------------
def test_identity(uds, meas, sequence):
    v = uds.read_dids(DID_SW_VERSION, DID_SERIAL, DID_ACTIVE_SESSION)
    meas.check("uds_sw_version", v[DID_SW_VERSION])
    meas.check("uds_serial_matches_station",
               "match" if v[DID_SERIAL] == sequence.run.serial else v[DID_SERIAL])
    meas.check("uds_active_session_at_boot", f"0x{v[DID_ACTIVE_SESSION]:02X}")


# 3 ---------------------------------------------------------------------------
def test_response_time(uds, meas):
    def worst_rtt_ms():
        rtt = []
        for _ in range(20):
            r = uds.request(b"\x3E\x00")
            assert r.positive, r.data.hex()
            rtt.append(r.elapsed_s * 1000.0)
        meas.info("tester_present_rtt_mean_ms", round(sum(rtt) / len(rtt), 2))
        return max(rtt)

    meas.measure("uds_tester_present_rtt_max_ms", worst_rtt_ms)


# 4 ---------------------------------------------------------------------------
def test_session_control(uds, meas):
    meas.check("dsc_default_to_programming", uds.session(0x02).code())
    r = uds.session(0x03)
    meas.check("dsc_default_to_extended", r.code())
    if r.positive:
        meas.check("dsc_p2_announced_ms", str(int.from_bytes(r.data[2:4], "big")))
        meas.check("dsc_p2star_announced_ms", str(int.from_bytes(r.data[4:6], "big") * 10))
    meas.check("dsc_extended_to_programming", uds.session(0x02).code())
    meas.check("dsc_programming_to_extended", uds.session(0x03).code())
    meas.check("dsc_programming_to_default", uds.session(0x01).code())
    meas.check("dsc_unknown_session", uds.request(b"\x10\x05").code())
    meas.check("dsc_too_long", uds.request(b"\x10\x03\x00").code())
    meas.check("dsc_too_short", uds.request(b"\x10").code())
    meas.check("dsc_suppress_positive_response", uds.request(b"\x10\x83").code())
    meas.check("dsc_session_after_suppressed", _session(uds))
    meas.check("unsupported_service", uds.request(b"\x85\x02").code())
    meas.check("tester_present_bad_subfunction", uds.request(b"\x3E\x01").code())
    meas.check("tester_present_suppressed", uds.request(b"\x3E\x80").code())
    _goto(uds, 0x01)


# 5 ---------------------------------------------------------------------------
def test_read_all_dids(uds, meas):
    values = uds.read_dids(*ALL_DIDS[:5])
    values.update(uds.read_dids(*ALL_DIDS[5:]))
    meas.check("did_count_read", str(len(values)))
    meas.check("did_motor_speed_rpm", values[DID_MOTOR_SPEED] / 10.0)
    meas.check("did_bus_voltage_v", values[DID_BUS_VOLTAGE] / 1000.0)
    meas.check("did_bus_current_a", values[DID_BUS_CURRENT] / 1000.0)
    meas.check("did_fault_flags", f"0x{values[DID_FAULT_FLAGS][0]:02X}")
    meas.check("did_cal_i_max_default_ma", str(values[DID_CAL_I_MAX]))
    meas.check("did_slot2_state_at_boot", SLOT_STATES[values[DID_SLOT2_STATUS][0]])
    meas.info("dids", {f"0x{k:04X}": (list(v) if isinstance(v, tuple) else v)
                       for k, v in values.items()})
    meas.check("rdbi_unknown_did", uds.request(b"\x22\xF1\xFF").code())
    meas.check("rdbi_odd_length", uds.request(b"\x22\x01").code())
    meas.check("rdbi_too_many_dids",
               uds.request(_b(0x22, *(_u16(d) for d in ALL_DIDS))).code())


# 6 ---------------------------------------------------------------------------
def test_s3_session_timeout(uds, dut, meas):
    _goto(uds, 0x03)
    t_end = dut.sim_time() + 8.0
    while dut.sim_time() < t_end:
        uds.request(b"\x3E\x80")  # suppressed TesterPresent keeps the session
        dut.wait_sim(2.0)
    meas.check("s3_kept_alive_by_tester_present", _session(uds))

    t0 = dut.sim_time()           # before the last request: S3 measured >= true S3
    uds.request(b"\x3E\x80")
    deadline = time.monotonic() + 30.0
    while True:
        st = dut.uds_status()
        t = dut.sim_time()         # after the status that shows the fall-back
        if st["session"] == 0x01:
            break
        if time.monotonic() > deadline:
            raise AssertionError("no S3 fall-back to the default session")
        time.sleep(0.01)
    meas.check("s3_timeout_s", t - t0)
    meas.info("s3_timeouts_counted", st["s3_timeouts"])


# 7 ---------------------------------------------------------------------------
def test_security_access(uds, dut, meas):
    meas.check("sa_in_default_session", uds.request(b"\x27\x01").code())
    _goto(uds, 0x03)
    meas.check("sa_key_without_seed", uds.request(b"\x27\x02" + _u32(0)).code())
    meas.check("sa_bad_subfunction", uds.request(b"\x27\x03").code())
    meas.check("sa_key_wrong_length", uds.request(b"\x27\x02\x00\x00").code())
    for i in (1, 2, 3):
        seed = uds.request(b"\x27\x01")
        assert seed.positive, seed.data.hex()
        wrong = security_key(int.from_bytes(seed.data[2:6], "big")) ^ 0x1
        if i == 3:
            t0 = dut.sim_time()   # before the attempt that starts the lockout
        meas.check(f"sa_wrong_key_{i}", uds.request(b"\x27\x02" + _u32(wrong)).code())
    meas.check("sa_seed_during_lockout", uds.request(b"\x27\x01").code())

    deadline = time.monotonic() + 60.0
    while True:
        r = uds.request(b"\x27\x01")   # also keeps the extended session alive
        t = dut.sim_time()
        if r.nrc != 0x37:
            break
        if time.monotonic() > deadline:
            raise AssertionError("lockout did not end")
        time.sleep(0.02)
    meas.check("sa_lockout_s", t - t0)
    assert r.positive, r.data.hex()
    key = security_key(int.from_bytes(r.data[2:6], "big"))
    meas.check("sa_unlock", uds.request(b"\x27\x02" + _u32(key)).code())
    r = uds.request(b"\x27\x01")
    meas.check("sa_seed_when_unlocked", "0x" + r.data[2:6].hex().upper() if r.positive
               else r.code())


# 8 ---------------------------------------------------------------------------
def test_calibration_write(station, uds, dut, meas):
    _goto(uds, 0x01)
    meas.check("wdbi_in_default_session", uds.request(b"\x2E\x02\x00\x03\x20").code())
    _goto(uds, 0x03)              # a session change locks the server again
    meas.check("wdbi_locked", uds.request(b"\x2E\x02\x00\x03\x20").code())
    _unlock(uds)
    meas.check("wdbi_read_only_did", uds.request(b"\x2E\x01\x00\x00\x00").code())
    meas.check("wdbi_wrong_length", uds.request(b"\x2E\x02\x00\x03\x20\x00").code())
    meas.check("wdbi_below_range", uds.request(b"\x2E\x02\x00" + _u16(100)).code())
    meas.check("wdbi_above_range", uds.request(b"\x2E\x02\x00" + _u16(2000)).code())
    meas.check("wdbi_write", uds.request(b"\x2E\x02\x00" + _u16(800)).code())
    meas.check("wdbi_read_back_ma", str(uds.read_dids(DID_CAL_I_MAX)[DID_CAL_I_MAX]))
    try:
        _spin_up(station, dut)
        meas.info("speed_during_write_rpm", _speed_rpm(uds))
        meas.check("wdbi_motor_running", uds.request(b"\x2E\x02\x00" + _u16(900)).code())
    finally:
        dut.stop()
        _wait_idle(uds)


# 9 ---------------------------------------------------------------------------
def test_routines(uds, meas):
    _goto(uds, 0x01)
    meas.check("rc_in_default_session", uds.request(b"\x31\x01\x02\x01").code())
    _goto(uds, 0x03)
    meas.check("rc_selftest_results_before_start", uds.request(b"\x31\x03\x02\x01").code())
    r = uds.request(b"\x31\x01\x02\x01")
    meas.check("rc_selftest_start", r.code())
    if r.positive:
        meas.check("rc_selftest_flags", f"0x{r.data[4]:02X}")
        meas.check("rc_selftest_vm_v", int.from_bytes(r.data[5:7], "big") / 1000.0)
    meas.check("rc_selftest_results", uds.request(b"\x31\x03\x02\x01").code())
    meas.check("rc_selftest_stop", uds.request(b"\x31\x02\x02\x01").code())
    meas.check("rc_unknown_routine", uds.request(b"\x31\x01\x12\x34").code())
    meas.check("rc_erase_outside_programming", uds.request(b"\x31\x01\xFF\x00").code())
    meas.check("rc_bad_type", uds.request(b"\x31\x04\x02\x01").code())
    meas.check("rc_too_short", uds.request(b"\x31\x01\x02").code())


# 10 --------------------------------------------------------------------------
def test_programming_session_inhibits_motion(station, uds, dut, meas):
    _goto(uds, 0x01, 0x03)
    try:
        _spin_up(station, dut)
        meas.check("dsc_programming_while_turning", uds.session(0x02).code())
    finally:
        dut.stop()
        _wait_idle(uds)
    meas.info("status_before_programming", dut.status())
    meas.check("dsc_programming_when_idle", uds.session(0x02).code())
    refused0 = dut.can_stats()["rx_refused"]
    for _ in range(5):
        station.can.send_cmd(Mode.SPEED, 100.0)
        station.wait(0.05)
    station.wait(0.3)
    meas.check("can_cmd_refused_in_programming", dut.can_stats()["rx_refused"] - refused0)
    meas.check("speed_in_programming_rpm", _speed_rpm(uds))


# 11 --------------------------------------------------------------------------
def test_download_sequence_errors(uds, meas):
    _goto(uds, 0x01, 0x03)
    meas.check("rd_outside_programming", uds.request(_rd_req(SLOT2_ADDR, 100)).code())
    _goto(uds, 0x02)
    meas.check("rd_locked", uds.request(_rd_req(SLOT2_ADDR, 100)).code())
    meas.check("erase_locked", uds.request(_erase_req(SLOT2_ADDR, 4096)).code())
    _unlock(uds)
    meas.check("rd_not_erased", uds.request(_rd_req(SLOT2_ADDR, 100)).code())
    meas.check("rd_compressed", uds.request(_rd_req(SLOT2_ADDR, 100, dfi=0x11)).code())
    meas.check("rd_wrong_address", uds.request(_rd_req(SLOT2_ADDR + 0x1000, 100)).code())
    meas.check("rd_too_large", uds.request(_rd_req(SLOT2_ADDR, SLOT2_SIZE + 1)).code())
    meas.check("rd_bad_alfid", uds.request(_b(0x34, 0x00, 0x00, _u32(SLOT2_ADDR))).code())
    meas.check("rd_length_mismatch",
               uds.request(_b(0x34, 0x00, 0x44, _u32(SLOT2_ADDR), _u16(100))).code())
    meas.check("td_without_rd", uds.request(b"\x36\x01" + bytes(16)).code())
    meas.check("rte_without_rd", uds.request(b"\x37" + _u32(0)).code())

    r = uds.request(_erase_req(SLOT2_ADDR, 4096))
    meas.check("erase_small", r.code())
    meas.check("erase_small_pending", r.pending)

    # a request while the (whole-slot) erase job runs gets busyRepeatRequest
    uds.conn.empty_rxqueue()
    uds.conn.send(b"\x31\x01\xFF\x00")
    time.sleep(0.3)
    uds.conn.send(b"\x3E\x00")
    frames = []
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        f = uds.conn.wait_frame(timeout=1.0, exception=False)
        if f is None:
            continue
        frames.append(bytes(f))
        if f[:2] == b"\x71\x01" or (f[:2] == b"\x7f\x31" and f[2] != 0x78):
            break                  # final answer to the erase
    meas.info("busy_test_frames", [f.hex(" ") for f in frames])
    busy = [f for f in frames if f[:2] == b"\x7f\x3e"]
    meas.check("busy_during_job", f"0x{busy[0][2]:02X}" if busy else "none")
    assert frames and frames[-1][:4] == b"\x71\x01\xff\x00", "whole-slot erase failed"

    r = uds.request(_rd_req(SLOT2_ADDR, 100))
    meas.check("rd_small", r.code())
    if r.positive:
        meas.check("rd_max_block_len", str(int.from_bytes(r.data[2:2 + (r.data[1] >> 4)], "big")))
    meas.check("rd_while_active", uds.request(_rd_req(SLOT2_ADDR, 100)).code())
    meas.check("erase_while_active", uds.request(_erase_req(SLOT2_ADDR, 4096)).code())
    data = make_test_image(100, seed=7)
    meas.check("td_wrong_bsc", uds.transfer(2, data).code())
    meas.check("td_too_long", uds.transfer(1, bytes(4001)).code())
    meas.check("td_too_much_data", uds.transfer(1, data + b"\x00").code())
    meas.check("td_block_1", uds.transfer(1, data).code())
    meas.check("td_repeat_block", uds.transfer(1, data).code())
    meas.check("rte_wrong_length", uds.request(b"\x37\x00\x00").code())
    meas.check("rte_good_crc", uds.transfer_exit(crc32(data)).code())

    assert uds.request(_erase_req(SLOT2_ADDR, 4096)).positive
    assert uds.request(_rd_req(SLOT2_ADDR, 100)).positive
    assert uds.transfer(1, data[:60]).positive
    meas.check("rte_incomplete", uds.transfer_exit(crc32(data)).code())


# 12 --------------------------------------------------------------------------
def test_download_64k_image(uds, dut, meas):
    _goto(uds, 0x01, 0x03, 0x02)  # leaving programming aborted the open download
    _unlock(uds)
    image = make_test_image(64 * 1024, seed=1)
    res = uds.download(SLOT2_ADDR, image, dut_clock=dut.sim_time)
    meas.check("dl_erase", "pos")  # download() raises if the erase is refused
    ex = res.exit_reply
    meas.check("dl_exit", ex.code())
    meas.check("dl_exit_crc_echo", "match" if ex.positive and
               int.from_bytes(ex.data[1:5], "big") == crc32(image) else ex.data.hex())
    state, length, crc = uds.slot2_status()
    meas.check("dl_slot_state", SLOT_STATES[state])
    meas.check("dl_slot_len", str(length))
    meas.check("dl_slot_crc", "match" if crc == crc32(image) else f"0x{crc:08X}")
    meas.check("dl_64k_throughput", res.throughput_kib_s)
    timing = {
        "size_bytes": res.size, "blocks": res.blocks, "block_len": res.block_len,
        "erase_s": round(res.erase_s, 4), "erase_0x78": res.erase_pending,
        "transfer_s": round(res.transfer_s, 4),
        "transfer_dut_s": round(res.t_dut_transfer_s, 4),
        "throughput_kib_s": round(res.throughput_kib_s, 2),
        "exit_0x78": ex.pending, "crc32": f"0x{crc32(image):08X}",
    }
    meas.info("download_64k", timing)
    meas.attach_text("download_64k", json.dumps(timing, indent=1), suffix=".json")


# 13 --------------------------------------------------------------------------
def test_corrupted_image_rejected(uds, meas):
    image = bytearray(make_test_image(64 * 1024, seed=2))
    good_crc = crc32(bytes(image))
    image[12345] ^= 0x40           # one flipped bit after the CRC was computed
    res = uds.download(SLOT2_ADDR, bytes(image), crc=good_crc)
    meas.check("corrupt_exit", res.exit_reply.code())
    meas.check("corrupt_slot_state", SLOT_STATES[uds.slot2_status()[0]])


# 14 --------------------------------------------------------------------------
def test_ecu_reset(uds, dut, meas):
    meas.check("er_bad_subfunction", uds.request(b"\x11\x02").code())
    meas.check("er_hard_reset", uds.request(b"\x11\x01").code())
    dut.wait_sim(0.5)
    meas.check("er_session_after_reset", _session(uds))
    meas.check("er_cal_after_reset_ma", str(uds.read_dids(DID_CAL_I_MAX)[DID_CAL_I_MAX]))
    meas.check("er_slot_state_after_reset", SLOT_STATES[uds.slot2_status()[0]])
    st = dut.uds_status()
    meas.info("uds_server_counters", st)
    meas.check("isotp_errors", str(st["isotp_rx_err"] + st["isotp_tx_err"]))
