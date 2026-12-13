"""SCPI drivers against the pyvisa-sim instrument definitions."""

import pytest

from hilstation.instruments import (
    InstrumentError,
    open_instrument,
    open_resource_manager,
    parse_scpi_error,
)

PSU = "TCPIP0::192.168.10.11::inst0::INSTR"
DMM = "TCPIP0::192.168.10.12::inst0::INSTR"
DYNO = "TCPIP0::192.168.10.13::inst0::INSTR"


@pytest.fixture
def rm():
    rm = open_resource_manager("sim")
    yield rm
    rm.close()


def test_resources_listed(rm):
    assert set(rm.list_resources()) >= {PSU, DMM, DYNO}


def test_identity_and_reset(rm):
    psu = open_instrument(rm, "psu", PSU)
    assert "PSU" in psu.verify_identity()
    psu.reset()
    assert psu.opc()


def test_identity_mismatch_raises(rm):
    from hilstation.instruments.drivers import Multimeter

    res = rm.open_resource(PSU, read_termination="\n", write_termination="\n")
    with pytest.raises(InstrumentError, match="does not contain"):
        Multimeter(res).verify_identity()


def test_psu_setpoints_roundtrip(rm):
    psu = open_instrument(rm, "psu", PSU)
    psu.set_voltage(12.0)
    psu.set_current_limit(1.5)
    psu.output(True)
    assert psu.get_voltage_setpoint() == pytest.approx(12.0)
    assert psu.get_current_limit() == pytest.approx(1.5)
    assert psu.output_enabled()
    psu.output(False)
    assert not psu.output_enabled()


def test_driver_rejects_out_of_range_before_sending(rm):
    psu = open_instrument(rm, "psu", PSU)
    n = len(psu.transcript)
    with pytest.raises(ValueError):
        psu.set_voltage(31.0)
    assert len(psu.transcript) == n  # nothing sent


def test_instrument_error_queue_is_checked(rm):
    psu = open_instrument(rm, "psu", PSU)
    # bypass the driver's range check: the instrument itself rejects 45 V
    with pytest.raises(InstrumentError, match="-100"):
        psu.write("VOLT 45.0000")
    with pytest.raises(InstrumentError):
        psu.write("NOT:A:COMMAND")
    assert psu.drain_errors() == []  # queue was emptied


def test_measurements_come_from_the_pre_measure_hook(rm):
    dmm = open_instrument(rm, "dmm", DMM)
    calls = []

    def hook(quantity):
        calls.append(quantity)
        dmm.sim_inject("SIM:CURR:DC 0.8125")

    dmm.pre_measure = hook
    assert dmm.measure_dc_current() == pytest.approx(0.8125)
    assert calls == ["dmm.dc_current"]
    assert dmm.function() == "CURR:DC"
    # SIM: backdoor traffic is not part of the instrument transcript
    assert not any("SIM:" in cmd for _, cmd in dmm.transcript)


def test_sim_inject_only_accepts_backdoor_commands(rm):
    dmm = open_instrument(rm, "dmm", DMM)
    with pytest.raises(ValueError):
        dmm.sim_inject("*RST")


def test_dyno_lock_torque_speed(rm):
    dyno = open_instrument(rm, "dyno", DYNO)
    dyno.lock(True)
    dyno.set_load_torque(0.004)
    assert dyno.locked()
    assert dyno.load_torque() == pytest.approx(0.004)
    with pytest.raises(ValueError):
        dyno.set_load_torque(0.2)
    dyno.sim_inject("SIM:SPEED 119.75")
    assert dyno.measure_speed_rpm() == pytest.approx(119.75)


@pytest.mark.parametrize("text,code,msg", [
    ('+0,"No error"', 0, "No error"),
    ('-222,"Data out of range"', -222, "Data out of range"),
    ("-100, Command error", -100, "Command error"),
])
def test_parse_scpi_error(text, code, msg):
    assert parse_scpi_error(text) == (code, msg)


def test_parse_scpi_error_garbage():
    with pytest.raises(InstrumentError):
        parse_scpi_error("garbage")


def test_unknown_backend():
    with pytest.raises(ValueError):
        open_resource_manager("nope")
