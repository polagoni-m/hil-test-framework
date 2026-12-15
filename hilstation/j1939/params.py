"""Parameter (SPN) codec for the PGNs used in this project.

A parameter is an unsigned bit field of the 8-byte payload, little-endian,
``start_bit`` counted from bit 0 of byte 0 (J1939 "byte 1 bit 1").
Physical value = raw x resolution + offset.

Raw value ranges (public J1939 conventions):

=========  ===============  =================  ===============
length     valid            error indicator    not available
=========  ===============  =================  ===============
2 bits     0 .. 1 (states)  2                  3
4 bits     0 .. 13          14                 15
8 bits     0 .. 250         254 (0xFE)         255 (0xFF)
16 bits    0 .. 64255       0xFE00 .. 0xFEFF   0xFF00 .. 0xFFFF
=========  ===============  =================  ===============

Values outside the valid range are clamped on encode. Unused bits are 1.
The scaling below is taken from public descriptions of each SPN; the
proprietary-B motor status PGN (65296) is this project's own layout,
mirrored from the firmware (app/src/j1939_if.h).
"""

from __future__ import annotations

from dataclasses import dataclass, field

ERROR = "error"


@dataclass(frozen=True)
class Spn:
    name: str
    start_bit: int
    length: int
    resolution: float = 1.0
    offset: float = 0.0
    unit: str = ""
    spn: int | None = None  # None: proprietary field without an SPN

    @property
    def max_valid(self) -> int:
        return {2: 1, 4: 13, 8: 250, 16: 0xFAFF, 32: 0xFAFFFFFF}.get(
            self.length, (1 << self.length) - 1)

    @property
    def not_available(self) -> int:
        return (1 << self.length) - 1

    @property
    def error_raw(self) -> int:
        return {2: 2, 4: 14, 8: 0xFE, 16: 0xFE00, 32: 0xFE000000}[self.length]

    @property
    def phys_min(self) -> float:
        return self.offset

    @property
    def phys_max(self) -> float:
        return self.max_valid * self.resolution + self.offset

    def to_raw(self, value) -> int:
        if value is None:
            return self.not_available
        if value == ERROR:
            return self.error_raw
        raw = round((float(value) - self.offset) / self.resolution)
        return int(min(max(raw, 0), self.max_valid))

    def from_raw(self, raw: int):
        """Physical value, None (not available) or ERROR."""
        if self.length >= 8:
            hi = raw >> (self.length - 8)
            if hi == 0xFF:
                return None
            if hi == 0xFE:
                return ERROR
        else:
            if raw == self.not_available:
                return None
            if raw == self.error_raw:
                return ERROR
        if raw > self.max_valid:
            return None  # reserved range
        return raw * self.resolution + self.offset


@dataclass(frozen=True)
class PgnDef:
    pgn: int
    name: str
    priority: int
    period_ms: float | None
    spns: tuple[Spn, ...] = field(default_factory=tuple)
    length: int = 8

    def spn(self, name: str) -> Spn:
        for s in self.spns:
            if s.name == name:
                return s
        raise KeyError(f"{self.name} has no parameter {name!r}")

    def encode(self, values: dict) -> bytes:
        """values: parameter name -> physical value (missing = not available)."""
        unknown = set(values) - {s.name for s in self.spns}
        if unknown:
            raise KeyError(f"{self.name}: unknown parameters {sorted(unknown)}")
        word = (1 << (8 * self.length)) - 1
        for s in self.spns:
            raw = s.to_raw(values.get(s.name))
            mask = ((1 << s.length) - 1) << s.start_bit
            word = (word & ~mask) | (raw << s.start_bit)
        return word.to_bytes(self.length, "little")

    def decode(self, data: bytes) -> dict:
        word = int.from_bytes(bytes(data[:self.length]).ljust(self.length, b"\xff"), "little")
        return {s.name: s.from_raw((word >> s.start_bit) & ((1 << s.length) - 1))
                for s in self.spns}


def _b(byte: int, bit: int = 1) -> int:
    """J1939 position "byte n, bit m" (both 1-based) -> start bit."""
    return (byte - 1) * 8 + (bit - 1)


EEC1 = PgnDef(0xF004, "EEC1", priority=3, period_ms=20.0, spns=(
    Spn("engine_torque_mode", _b(1), 4, spn=899),
    Spn("drivers_demand_torque", _b(2), 8, 1.0, -125.0, "%", spn=512),
    Spn("actual_engine_torque", _b(3), 8, 1.0, -125.0, "%", spn=513),
    Spn("engine_speed", _b(4), 16, 0.125, 0.0, "rpm", spn=190),
    Spn("controlling_device_sa", _b(6), 8, spn=1483),
))

CCVS1 = PgnDef(0xFEF1, "CCVS1", priority=6, period_ms=100.0, spns=(
    Spn("parking_brake_switch", _b(1, 3), 2, spn=70),
    Spn("wheel_based_vehicle_speed", _b(2), 16, 1.0 / 256.0, 0.0, "km/h", spn=84),
    Spn("brake_switch", _b(4, 5), 2, spn=597),
))

EBC1 = PgnDef(0xF001, "EBC1", priority=6, period_ms=100.0, spns=(
    Spn("brake_pedal_position", _b(2), 8, 0.4, 0.0, "%", spn=521),
))

VDC2 = PgnDef(0xF009, "VDC2", priority=6, period_ms=10.0, spns=(
    Spn("steering_wheel_angle", _b(1), 16, 1.0 / 1024.0, -31.374, "rad", spn=1807),
    Spn("yaw_rate", _b(4), 16, 1.0 / 8192.0, -3.92, "rad/s", spn=1808),
    Spn("lateral_acceleration", _b(6), 16, 1.0 / 2048.0, -15.687, "m/s2", spn=1809),
    Spn("longitudinal_acceleration", _b(8), 8, 0.1, -12.5, "m/s2", spn=1810),
))

# Firmware motor status, proprietary B (own layout, see app/src/j1939_if.h)
MC_STATUS = PgnDef(0xFF10, "MCSTAT", priority=6, period_ms=100.0, spns=(
    Spn("motor_speed", _b(1), 16, 0.125, -4000.0, "rpm"),
    Spn("motor_current", _b(3), 16, 0.001, -32.0, "A"),
    Spn("supply_voltage", _b(5), 16, 0.05, 0.0, "V"),
    Spn("mode", _b(7), 4),
    Spn("state", _b(7, 5), 4),
    Spn("fault_bits", _b(8), 8),
))

PGNS: dict[int, PgnDef] = {p.pgn: p for p in (EEC1, CCVS1, EBC1, VDC2, MC_STATUS)}
