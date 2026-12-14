"""UDS tester helpers that need no DUT: key function, CRC, reply decoding,
'motor uds' parsing and the ISO-TP frame model of the throughput tool."""

import importlib.util
import zlib

import pytest

from hilstation.dut.motor_dut import DutError, MotorControllerDut
from hilstation.dut.shell import ShellReply
from hilstation.dut.uds_tester import UdsReply, crc32, make_test_image, security_key
from hilstation.station import REPO_ROOT


def test_security_key_matches_the_firmware_vectors():
    # same vectors as the firmware's unit test (tests/uds in motor-controller-firmware)
    assert security_key(0x11223344) == 0xA2D00C84
    assert security_key(0xA1B2C3D4) == 0xDA57D4DC
    assert all(0 <= security_key(s) <= 0xFFFFFFFF for s in (0, 1, 0xFFFFFFFF))


def test_crc32_is_zlib_crc32():
    assert crc32(b"123456789") == 0xCBF43926
    img = make_test_image(4096, seed=3)
    assert crc32(img) == zlib.crc32(img)
    assert make_test_image(4096, seed=3) == img and make_test_image(4096, seed=4) != img


@pytest.mark.parametrize("data,code,nrc,positive", [
    (b"\x50\x03\x00\x32\x01\xf4", "pos", None, True),
    (b"\x7f\x27\x35", "0x35", 0x35, False),
    (b"", "none", None, False),
])
def test_reply_codes(data, code, nrc, positive):
    r = UdsReply(data, 0, 0.001)
    assert (r.code(), r.nrc, r.positive) == (code, nrc, positive)


class _FakeDut(MotorControllerDut):
    def __init__(self, text):
        self._text = text

    def cmd(self, command, timeout=3.0, check=True):
        assert command == "motor uds"
        return ShellReply(command, self._text.splitlines())


def test_uds_status_parser():
    st = _FakeDut(
        "session 0x02, unlocked, slot2 state 3 len 65536 crc 0x490f3ea2, BS 8 STmin 0x00\n"
        "req 58, pos 50, neg 7, pending 5, s3 timeouts 1, isotp err rx 2 tx 0").uds_status()
    assert st["session"] == 2 and st["unlocked"] and st["slot_state"] == 3
    assert st["slot_crc"] == 0x490F3EA2 and (st["bs"], st["stmin"]) == (8, 0)
    assert (st["neg"], st["pending"], st["s3_timeouts"], st["isotp_rx_err"]) == (7, 5, 1, 2)
    with pytest.raises(DutError):
        _FakeDut("motor: command not found").uds_status()


def _bench():
    spec = importlib.util.spec_from_file_location("run_uds_bench",
                                                  REPO_ROOT / "tools" / "run_uds_bench.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_isotp_frame_model():
    b = _bench()
    assert b.isotp_frames(7, 8) == (2, 0, 0)          # SF + SF response
    # 4002 bytes: FF carries 6, then ceil(3996 / 7) = 571 CF
    frames, cfs, gaps = b.isotp_frames(4002, 8)
    assert cfs == 571
    assert frames == 1 + 571 + (1 + 570 // 8) + 1     # FF + CF + FC + response
    assert gaps == 571 - (1 + 570 // 8)
    assert b.isotp_frames(4002, 0)[0] == 1 + 571 + 1 + 1  # one FC with BS 0
