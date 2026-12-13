"""Host side of the motor controller's CAN protocol.

Mirrors ``lib/motorctl/src/canproto.c`` in the DUT firmware: classic CAN,
11-bit IDs, little-endian, CRC-8/SAE-J1850 over bytes 0..6 of a command.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

ID_CMD_BASE = 0x200
ID_TELEM_BASE = 0x180
ID_HB_BASE = 0x700

SPEED_SCALE = 10.0  # counts per rpm
CURRENT_SCALE = 1000.0  # counts per A
DUTY_SCALE = 10000.0  # counts per 1.0 duty
VM_SCALE = 1000.0  # counts per V

FLAG_CLEAR_FAULTS = 0x01


class Mode(IntEnum):
    DISABLED = 0
    SPEED = 1
    CURRENT = 2
    DUTY = 3
    BRAKE = 4


class Fault(IntEnum):
    OVERCURRENT = 1 << 0
    STALL = 1 << 1
    UNDERVOLTAGE = 1 << 2
    OVERVOLTAGE = 1 << 3
    CMD_TIMEOUT = 1 << 4
    SENSOR = 1 << 5


def crc8_j1850(data: bytes) -> int:
    """CRC-8/SAE-J1850: poly 0x1D, init 0xFF, xorout 0xFF, not reflected."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def _scale(mode: Mode) -> float:
    return {Mode.SPEED: SPEED_SCALE, Mode.CURRENT: CURRENT_SCALE, Mode.DUTY: DUTY_SCALE}.get(
        mode, 0.0
    )


def encode_cmd(
    node: int, mode: Mode, setpoint: float, counter: int, flags: int = 0, corrupt_crc: bool = False
) -> tuple[int, bytes]:
    """Return (arbitration id, 8 data bytes) of a CMD frame."""
    raw = int(round(setpoint * _scale(Mode(mode))))
    raw = max(-32768, min(32767, raw))
    body = struct.pack("<BBhHB", int(mode), flags & 0xFF, raw, 0, counter & 0xFF)
    crc = crc8_j1850(body)
    if corrupt_crc:
        crc ^= 0x5A
    return ID_CMD_BASE + (node & 0x7F), body + bytes([crc])


@dataclass(frozen=True)
class Telem:
    speed_rpm: float
    current_a: float
    vm_v: float
    mode: int
    faults: int


@dataclass(frozen=True)
class Heartbeat:
    state: int
    faults: int
    uptime_ms: int
    cmd_count: int
    counter: int


def decode_telem(data: bytes) -> Telem:
    if len(data) != 8:
        raise ValueError(f"TELEM DLC {len(data)} != 8")
    speed, current, vm, mode, faults = struct.unpack("<hhHBB", bytes(data))
    return Telem(speed / SPEED_SCALE, current / CURRENT_SCALE, vm / VM_SCALE, mode, faults)


def decode_heartbeat(data: bytes) -> Heartbeat:
    if len(data) != 8:
        raise ValueError(f"HEARTBEAT DLC {len(data)} != 8")
    state, faults, uptime, cmd_count, counter = struct.unpack("<BBIBB", bytes(data))
    return Heartbeat(state, faults, uptime, cmd_count, counter)
