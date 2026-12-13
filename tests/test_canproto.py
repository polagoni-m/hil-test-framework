import struct

import pytest

from hilstation.dut import canproto
from hilstation.dut.canproto import Mode, crc8_j1850


def test_crc8_sae_j1850_check_value():
    # catalogue check value of CRC-8/SAE-J1850 for "123456789"
    assert crc8_j1850(b"123456789") == 0x4B


def test_crc8_empty():
    assert crc8_j1850(b"") == 0x00  # init 0xFF xor-out 0xFF


def test_encode_cmd_layout():
    arb, data = canproto.encode_cmd(1, Mode.SPEED, 60.0, counter=7)
    assert arb == 0x201
    assert len(data) == 8
    mode, flags, sp, reserved, counter, crc = struct.unpack("<BBhHBB", data)
    assert (mode, flags, sp, reserved, counter) == (1, 0, 600, 0, 7)
    assert crc == crc8_j1850(data[:7])


@pytest.mark.parametrize("mode,sp,raw", [(Mode.CURRENT, -0.8, -800), (Mode.DUTY, 0.6, 6000),
                                         (Mode.SPEED, 1e6, 32767)])
def test_setpoint_scaling_and_saturation(mode, sp, raw):
    _, data = canproto.encode_cmd(1, mode, sp, 0)
    assert struct.unpack("<h", data[2:4])[0] == raw


def test_corrupt_crc():
    _, good = canproto.encode_cmd(1, Mode.SPEED, 60.0, 1)
    _, bad = canproto.encode_cmd(1, Mode.SPEED, 60.0, 1, corrupt_crc=True)
    assert good[:7] == bad[:7] and good[7] != bad[7]


def test_decode_telem_and_heartbeat():
    t = canproto.decode_telem(struct.pack("<hhHBB", 1200, -350, 12000, 1, 0x10))
    assert t.speed_rpm == pytest.approx(120.0)
    assert t.current_a == pytest.approx(-0.35)
    assert t.vm_v == pytest.approx(12.0)
    assert t.faults & canproto.Fault.CMD_TIMEOUT
    hb = canproto.decode_heartbeat(struct.pack("<BBIBB", 2, 0, 123456, 9, 200))
    assert (hb.state, hb.uptime_ms, hb.cmd_count, hb.counter) == (2, 123456, 9, 200)
    with pytest.raises(ValueError):
        canproto.decode_telem(b"\x00" * 7)
