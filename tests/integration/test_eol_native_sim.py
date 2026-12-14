"""Integration tests against the real firmware image on native_sim.

Need build/dut/zephyr/zephyr.exe (firmware/build_dut.sh). The CAN steps
also need a vcan interface (tools/setup_vcan.sh; vcan0, or the name in
HIL_CAN_IF); without it they are skipped unless HIL_REQUIRE_CAN=1, which
turns a missing interface into a failure (used in CI).
"""

import json
import os
import sqlite3
import subprocess
import sys

import pytest

from hilstation.dut.canlink import socketcan_available
from hilstation.dut.motor_dut import MotorControllerDut
from hilstation.station import REPO_ROOT, Station, StationConfig

EXE = REPO_ROOT / "build" / "dut" / "zephyr" / "zephyr.exe"
pytestmark = [pytest.mark.dut,
              pytest.mark.skipif(not EXE.exists(), reason="DUT image not built")]
CAN_IF = os.environ.get("HIL_CAN_IF", "vcan0")
HAVE_CAN = socketcan_available(CAN_IF)


def test_can_interface_present_when_required():
    if os.environ.get("HIL_REQUIRE_CAN") == "1":
        assert HAVE_CAN, f"{CAN_IF} is required (tools/setup_vcan.sh)"


def test_dut_boots_and_accepts_unit_parameters():
    dut = MotorControllerDut.launch_native_sim(EXE, can_if=CAN_IF if HAVE_CAN else None,
                                               vm=11.5, params={"r_motor": 2.3, "enc_cpr": 64})
    try:
        boot = dut.wait_boot()
        assert boot.version == "0.1.0" and boot.board.startswith("native_sim")
        p = dut.plant_params()
        assert p["r_motor"] == pytest.approx(2.3) and p["enc_cpr"] == 64
        assert dut.truth()["vm"] == pytest.approx(11.5)
        st = dut.status()
        assert st["state"] == "ready" and st["faults"] == 0
        t0 = dut.sim_time()
        assert dut.wait_sim(0.05) - t0 >= 0.05
    finally:
        dut.close()


def test_station_measurements_follow_the_plant():
    cfg = StationConfig.load(REPO_ROOT / "config" / "station_sim.yaml",
                             overrides={"can_interface": CAN_IF if HAVE_CAN else ""})
    with Station(cfg, noise_seed=1) as st:
        st.power_on()
        assert st.psu.measure_voltage() == pytest.approx(12.0, abs=0.02)
        st.dut.set_speed(100.0)
        st.wait(0.6)
        assert st.dyno.measure_speed_rpm() == pytest.approx(100.0, abs=2.0)
        assert 0.05 < st.dmm.measure_dc_current() < 0.5
        st.set_supply(11.0)
        st.wait(0.02)
        assert st.dut.status()["vm"] == pytest.approx(11.0, abs=0.1)
        st.dut.stop()


def _run_sequence(tmp_path, serial, unit=None, extra=(), seq="eol_tests"):
    cmd = [sys.executable, "-m", "pytest", str(REPO_ROOT / seq), "-q", "-p",
           "no:cacheprovider", "--serial", serial, "--db", str(tmp_path / "r.sqlite"),
           "--report-dir", str(tmp_path / "rep"), "--noise-seed", "7", *extra]
    if unit is not None:
        cmd += ["--unit-params", json.dumps(unit)]
    cmd += ["--can-if", CAN_IF if HAVE_CAN else "none0"]
    proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=300)
    con = sqlite3.connect(tmp_path / "r.sqlite")
    con.row_factory = sqlite3.Row
    run = con.execute("select * from runs where serial=?", (serial,)).fetchone()
    return proc, run, con


def test_full_eol_sequence_nominal_unit_passes(tmp_path):
    proc, run, con = _run_sequence(tmp_path, "IT-NOM-0001")
    expected = "PASS" if HAVE_CAN else "INCOMPLETE"
    assert run["result"] == expected, proc.stdout[-3000:]
    assert run["fw_version"] == "0.1.0"
    n = con.execute("select count(*) from measurements where final=1").fetchone()[0]
    assert n >= 25
    assert list((tmp_path / "rep").glob("IT-NOM-0001_*.html"))


def test_eol_sequence_catches_a_wrong_encoder(tmp_path):
    proc, run, con = _run_sequence(
        tmp_path, "IT-DEF-0001", unit={"plant": {"enc_cpr": 64}},
        extra=["-k", "power_on or identity or speed_step"])
    assert run["result"] == "FAIL", proc.stdout[-3000:]
    failed = {r[0] for r in con.execute(
        "select name from measurements where final=1 and verdict='FAIL'")}
    assert "speed_estimate_error_rpm" in failed and "speed_120rpm_dyno" in failed


def test_critical_failure_aborts_the_sequence(tmp_path):
    # I_TRIP below the firmware OC limit: no over-current trip -> abort
    proc, run, con = _run_sequence(
        tmp_path, "IT-DEF-0002", unit={"plant": {"i_trip": 1.6}},
        extra=["-k", "power_on or identity or overcurrent or stall"])
    assert run["result"] == "FAIL", proc.stdout[-3000:]
    assert run["first_fail"] == "oc_trip_time_ms"
    assert "oc_trip_time_ms" in run["abort_reason"]
    steps = {r["step"]: r["outcome"] for r in con.execute("select * from steps")}
    assert steps["test_stall_detection"] == "SKIPPED"


# -- UDS over ISO-TP on vcan -------------------------------------------------

needs_can = pytest.mark.skipif(not HAVE_CAN, reason=f"{CAN_IF} is not available")


@needs_can
def test_uds_download_round_trip():
    from hilstation.dut.uds_tester import (
        DID_SLOT2_STATUS,
        DID_SW_VERSION,
        SLOT2_ADDR,
        UdsTester,
        crc32,
        make_test_image,
    )

    dut = MotorControllerDut.launch_native_sim(EXE, can_if=CAN_IF, vm=12.0,
                                               extra_args=["-uds_serial=IT-UDS-0001"])
    try:
        dut.wait_boot()
        with UdsTester(CAN_IF, serial_len=11) as uds:
            assert uds.read_dids(DID_SW_VERSION)[DID_SW_VERSION] == "0.1.0"
            assert uds.session(0x03).positive and uds.session(0x02).positive
            uds.unlock()                      # udsoncan with the demo key function
            image = make_test_image(10000, seed=11)
            res = uds.download(SLOT2_ADDR, image)
            assert res.exit_reply.positive and res.erase_pending >= 1
            assert uds.read_dids(DID_SLOT2_STATUS)[DID_SLOT2_STATUS] == (3, 10000, crc32(image))
        assert dut.uds_status()["slot_state"] == 3
    finally:
        dut.close()


@needs_can
def test_full_uds_sequence_passes(tmp_path):
    proc, run, con = _run_sequence(tmp_path, "IT-UDS-0002", seq="uds_tests")
    assert run["result"] == "PASS", proc.stdout[-3000:]
    n = con.execute("select count(*) from measurements where final=1").fetchone()[0]
    assert n >= 100
