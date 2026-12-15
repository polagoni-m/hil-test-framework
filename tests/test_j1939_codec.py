"""J1939 identifier, NAME, parameter scaling and DM1 codec."""

import pytest

from hilstation.j1939 import Dtc, Lamps, Name, decode_dm, decode_id, encode_dm, encode_id
from hilstation.j1939.ids import ADDR_GLOBAL, PGN_DM1, PGN_REQUEST, is_pdu1
from hilstation.j1939.params import CCVS1, EEC1, ERROR, MC_STATUS, PGNS, VDC2, Spn

pytestmark = pytest.mark.req("J1939-COD-001")


def test_eec1_identifier_matches_the_usual_value():
    # EEC1 from the engine (SA 0) at priority 3 is the familiar 0x0CF00400
    assert encode_id(3, 0xF004, 0x00) == 0x0CF00400
    j = decode_id(0x0CF00400)
    assert (j.priority, j.pgn, j.sa, j.da) == (3, 0xF004, 0, ADDR_GLOBAL)


def test_pdu1_destination_is_not_part_of_the_pgn():
    cid = encode_id(6, PGN_REQUEST, 0xF9, 0x80)
    assert cid == 0x18EA80F9
    j = decode_id(cid)
    assert j.pgn == PGN_REQUEST and j.da == 0x80 and j.sa == 0xF9 and j.pdu1
    # PDU2: the destination argument is ignored
    assert encode_id(6, PGN_DM1, 0x80, 0x33) == encode_id(6, PGN_DM1, 0x80)


@pytest.mark.parametrize("pgn", [0x00100, 0x0EF00, 0x0FECA, 0x1F004, 0x3FF10])
@pytest.mark.parametrize("prio", range(8))
def test_identifier_roundtrip(pgn, prio):
    j = decode_id(encode_id(prio, pgn, 0x2A, 0x17))
    assert (j.priority, j.pgn, j.sa) == (prio, pgn, 0x2A)
    assert j.da == (0x17 if is_pdu1(pgn) else ADDR_GLOBAL)


def test_identifier_range_checks():
    with pytest.raises(ValueError):
        encode_id(8, 0xF004, 0)
    with pytest.raises(ValueError):
        encode_id(3, 0x40000, 0)
    with pytest.raises(ValueError):
        decode_id(0x20000000)


def test_name_roundtrip_and_layout():
    n = Name(identity=0x1A4B, manufacturer=0x7FF, ecu_instance=5, function_instance=17,
             function=0xFE, vehicle_system=0x55, vehicle_system_instance=9,
             industry_group=3, arbitrary_address=True)
    raw = n.pack()
    assert raw & 0x1FFFFF == 0x1A4B and raw >> 63 == 1
    assert Name.unpack(n.to_bytes()) == n
    # the firmware's placeholder NAME (identity 0x1A4B, function 0xFE)
    fw = bytes.fromhex("4b1a000000fe0000")
    assert Name.unpack(fw) == Name(identity=0x1A4B, function=0xFE)


def test_engine_speed_scaling_spn190():
    s = EEC1.spn("engine_speed")
    assert (s.spn, s.resolution, s.offset) == (190, 0.125, 0.0)
    assert s.to_raw(1500.0) == 12000
    assert s.from_raw(12000) == 1500.0
    assert s.phys_max == pytest.approx(8031.875)
    assert s.to_raw(9000.0) == 0xFAFF, "clamped to the valid range"
    assert s.from_raw(0xFF12) is None and s.from_raw(0xFE00) == ERROR
    assert s.to_raw(None) == 0xFFFF and s.to_raw(ERROR) == 0xFE00


def test_wheel_speed_scaling_spn84():
    s = CCVS1.spn("wheel_based_vehicle_speed")
    assert s.spn == 84 and s.resolution == 1 / 256
    assert s.from_raw(s.to_raw(36.0)) == pytest.approx(36.0, abs=1 / 512)
    assert s.phys_max == pytest.approx(250.996, abs=1e-3)


def test_eec1_encode_decode_roundtrip():
    data = EEC1.encode({"engine_speed": 1234.5, "actual_engine_torque": 42.0,
                        "drivers_demand_torque": -10.0, "engine_torque_mode": 0,
                        "controlling_device_sa": 0})
    assert len(data) == 8
    assert data[3] | data[4] << 8 == round(1234.5 / 0.125)
    assert data[2] == 42 + 125
    assert data[6] == 0xFF and data[7] == 0xFF, "unused bytes are 1s"
    out = EEC1.decode(data)
    assert out["engine_speed"] == 1234.5 and out["actual_engine_torque"] == 42.0


def test_vdc2_signed_quantities_through_offset():
    vals = {"steering_wheel_angle": -1.25, "yaw_rate": 0.1234, "lateral_acceleration": -2.5,
            "longitudinal_acceleration": 1.3}
    out = VDC2.decode(VDC2.encode(vals))
    for k, v in vals.items():
        assert out[k] == pytest.approx(v, abs=VDC2.spn(k).resolution / 2 + 1e-9)


def test_two_bit_status_and_missing_values():
    d = CCVS1.encode({"brake_switch": 1})
    out = CCVS1.decode(d)
    assert out["brake_switch"] == 1
    assert out["parking_brake_switch"] is None, "not sent = not available"
    assert out["wheel_based_vehicle_speed"] is None
    with pytest.raises(KeyError):
        CCVS1.encode({"no_such_signal": 1})


def test_short_fields_error_and_reserved():
    s = Spn("x", 0, 8)
    assert s.from_raw(251) is None, "251..253 reserved"
    assert s.from_raw(254) == ERROR
    s4 = Spn("m", 0, 4)
    assert s4.from_raw(14) == ERROR and s4.from_raw(15) is None


def test_mc_status_matches_firmware_layout():
    # values the firmware would send: 120 rpm, 0.25 A, 12.0 V, mode 1, state 2, no fault
    raw = bytes([0xC0, 0x80, 0xFA, 0x7D, 0xF0, 0x00, 0x21, 0x00])
    out = MC_STATUS.decode(raw)
    assert out["motor_speed"] == pytest.approx(120.0)
    assert out["motor_current"] == pytest.approx(0.25, abs=1e-6)
    assert out["supply_voltage"] == pytest.approx(12.0)
    assert (out["mode"], out["state"], out["fault_bits"]) == (1, 2, 0)
    assert set(PGNS) == {0xF004, 0xFEF1, 0xF001, 0xF009, 0xFF10}


def test_dtc_layout_19_bit_spn():
    assert Dtc(168, 1, 1).pack() == bytes([0xA8, 0x00, 0x01, 0x01])
    assert Dtc(520192, 6, 126).pack() == bytes([0x00, 0xF0, 0xE6, 0x7E])
    assert Dtc.unpack(bytes([0x00, 0xF0, 0xE6, 0x7E])) == Dtc(520192, 6, 126)
    with pytest.raises(ValueError):
        Dtc(0x80000, 0).pack()


def test_dm1_no_dtc_single_and_multi():
    assert encode_dm(Lamps()) == bytes([0, 0xFF, 0, 0, 0, 0, 0xFF, 0xFF])
    assert decode_dm(encode_dm(Lamps())) == (Lamps(), [])
    one = encode_dm(Lamps(amber=1), [Dtc(168, 1, 1)])
    assert len(one) == 8 and one[0] == 0x04
    assert decode_dm(one) == (Lamps(amber=1), [Dtc(168, 1, 1)])
    dtcs = [Dtc(520192, 6, 2), Dtc(168, 1, 1), Dtc(520194, 9, 3)]
    multi = encode_dm(Lamps(red=1, amber=1), dtcs)
    assert len(multi) == 14
    assert decode_dm(multi) == (Lamps(red=1, amber=1), dtcs)
    with pytest.raises(ValueError):
        decode_dm(b"\x00\xff\x00")
