"""Diagnostic messages DM1 (active DTCs) and DM2 (previously active DTCs).

Layout: byte 0 lamp status (MIL bits 7-8, red stop lamp 5-6, amber warning
lamp 3-4, protect lamp 1-2; 0 off, 1 on, 3 not available), byte 1 flash
status, then 4 bytes per DTC::

    SPN bits 0-7 | SPN bits 8-15 | SPN bits 16-18 (bits 6-8) + FMI (bits 1-5) |
    conversion method (bit 8) + occurrence count (bits 1-7)

No DTC is sent as an all-zero DTC field. Messages up to 8 bytes are padded
with 0xFF; with two or more DTCs the message (2 + 4 n bytes) needs the
transport protocol.
"""

from __future__ import annotations

from dataclasses import dataclass

SPN_MAX = 0x7FFFF
OC_NOT_AVAILABLE = 127

# Failure mode identifiers used in this project (public FMI meanings)
FMI_TEXT = {
    0: "data valid but above normal operational range - most severe",
    1: "data valid but below normal operational range - most severe",
    2: "data erratic, intermittent or incorrect",
    5: "current below normal or open circuit",
    6: "current above normal or grounded circuit",
    7: "mechanical system not responding or out of adjustment",
    9: "abnormal update rate",
    13: "out of calibration",
    19: "received network data in error",
}


@dataclass(frozen=True)
class Dtc:
    spn: int
    fmi: int
    oc: int = 0

    def pack(self) -> bytes:
        if not 0 <= self.spn <= SPN_MAX:
            raise ValueError(f"SPN {self.spn} out of range")
        if not 0 <= self.fmi <= 31 or not 0 <= self.oc <= 127:
            raise ValueError("FMI is 5 bits, occurrence count 7 bits")
        return bytes([self.spn & 0xFF, (self.spn >> 8) & 0xFF,
                      ((self.spn >> 16) & 0x7) << 5 | self.fmi, self.oc & 0x7F])

    @classmethod
    def unpack(cls, b: bytes) -> "Dtc":
        return cls(b[0] | b[1] << 8 | (b[2] >> 5) << 16, b[2] & 0x1F, b[3] & 0x7F)

    def __str__(self) -> str:
        return f"SPN {self.spn} FMI {self.fmi} OC {self.oc}"


@dataclass(frozen=True)
class Lamps:
    mil: int = 0
    red: int = 0
    amber: int = 0
    protect: int = 0

    def pack(self) -> int:
        return (self.mil & 3) << 6 | (self.red & 3) << 4 | (self.amber & 3) << 2 | (self.protect & 3)

    @classmethod
    def unpack(cls, b: int) -> "Lamps":
        return cls((b >> 6) & 3, (b >> 4) & 3, (b >> 2) & 3, b & 3)


def encode_dm(lamps: Lamps, dtcs: list[Dtc] | tuple = ()) -> bytes:
    body = b"".join(d.pack() for d in dtcs) if dtcs else bytes(4)
    out = bytes([lamps.pack(), 0xFF]) + body
    return out.ljust(8, b"\xff")


def decode_dm(data: bytes) -> tuple[Lamps, list[Dtc]]:
    if len(data) < 6:
        raise ValueError(f"DM message of {len(data)} bytes is too short")
    lamps = Lamps.unpack(data[0])
    dtcs = []
    for off in range(2, len(data) - 3, 4):
        field = data[off:off + 4]
        if field == b"\xff\xff\xff\xff":
            break
        if off == 2 and field == bytes(4):
            break
        dtcs.append(Dtc.unpack(field))
    return lamps, dtcs
