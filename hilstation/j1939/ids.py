"""29-bit J1939 identifier and the 64-bit NAME.

Identifier layout (bit 28 .. 0)::

    priority (3) | EDP (1) | DP (1) | PF (8) | PS (8) | SA (8)

PGN = EDP/DP/PF/PS (18 bits). If PF < 240 (PDU1) the PS byte is the
destination address and is not part of the PGN; if PF >= 240 (PDU2) the
message is broadcast and PS is the group extension.
"""

from __future__ import annotations

from dataclasses import dataclass

ADDR_GLOBAL = 0xFF
ADDR_NULL = 0xFE

# PGNs used by the stack and the tests (decimal value in the comment)
PGN_ACK = 0xE800  # 59392
PGN_REQUEST = 0xEA00  # 59904
PGN_TP_DT = 0xEB00  # 60160
PGN_TP_CM = 0xEC00  # 60416
PGN_ADDRESS_CLAIMED = 0xEE00  # 60928
PGN_DM1 = 0xFECA  # 65226
PGN_DM2 = 0xFECB  # 65227
PGN_DM3 = 0xFECC  # 65228
PGN_DM11 = 0xFED3  # 65235
PGN_SOFT = 0xFEDA  # 65242
PGN_CI = 0xFEEB  # 65259

PGN_NAMES = {
    PGN_ACK: "ACKM", PGN_REQUEST: "RQST", PGN_TP_DT: "TP.DT", PGN_TP_CM: "TP.CM",
    PGN_ADDRESS_CLAIMED: "AC", PGN_DM1: "DM1", PGN_DM2: "DM2", PGN_DM3: "DM3",
    PGN_DM11: "DM11", PGN_SOFT: "SOFT", PGN_CI: "CI",
}


def is_pdu1(pgn: int) -> bool:
    return ((pgn >> 8) & 0xFF) < 240


@dataclass(frozen=True)
class J1939Id:
    priority: int
    pgn: int
    sa: int
    da: int = ADDR_GLOBAL

    @property
    def pdu1(self) -> bool:
        return is_pdu1(self.pgn)


def encode_id(priority: int, pgn: int, sa: int, da: int = ADDR_GLOBAL) -> int:
    if not 0 <= priority <= 7:
        raise ValueError(f"priority {priority} out of range 0..7")
    if not 0 <= pgn <= 0x3FFFF:
        raise ValueError(f"PGN {pgn:#x} out of range (18 bits)")
    if not (0 <= sa <= 0xFF and 0 <= da <= 0xFF):
        raise ValueError("addresses are 8 bits")
    if is_pdu1(pgn):
        pgn = (pgn & 0x3FF00) | da
    return (priority << 26) | (pgn << 8) | sa


def decode_id(can_id: int) -> J1939Id:
    if not 0 <= can_id <= 0x1FFFFFFF:
        raise ValueError(f"CAN id {can_id:#x} is not a 29-bit identifier")
    pgn = (can_id >> 8) & 0x3FFFF
    sa = can_id & 0xFF
    prio = (can_id >> 26) & 0x7
    if is_pdu1(pgn):
        return J1939Id(prio, pgn & 0x3FF00, sa, pgn & 0xFF)
    return J1939Id(prio, pgn, sa, ADDR_GLOBAL)


@dataclass(frozen=True)
class Name:
    """64-bit NAME sent in the Address Claimed message (little-endian)."""

    identity: int = 0
    manufacturer: int = 0
    ecu_instance: int = 0
    function_instance: int = 0
    function: int = 0
    vehicle_system: int = 0
    vehicle_system_instance: int = 0
    industry_group: int = 0
    arbitrary_address: bool = False

    def pack(self) -> int:
        return ((self.identity & 0x1FFFFF)
                | (self.manufacturer & 0x7FF) << 21
                | (self.ecu_instance & 0x7) << 32
                | (self.function_instance & 0x1F) << 35
                | (self.function & 0xFF) << 40
                | (self.vehicle_system & 0x7F) << 49
                | (self.vehicle_system_instance & 0xF) << 56
                | (self.industry_group & 0x7) << 60
                | int(self.arbitrary_address) << 63)

    def to_bytes(self) -> bytes:
        return self.pack().to_bytes(8, "little")

    @classmethod
    def unpack(cls, raw: int | bytes) -> "Name":
        if isinstance(raw, (bytes, bytearray)):
            raw = int.from_bytes(raw[:8], "little")
        return cls(
            identity=raw & 0x1FFFFF,
            manufacturer=(raw >> 21) & 0x7FF,
            ecu_instance=(raw >> 32) & 0x7,
            function_instance=(raw >> 35) & 0x1F,
            function=(raw >> 40) & 0xFF,
            vehicle_system=(raw >> 49) & 0x7F,
            vehicle_system_instance=(raw >> 56) & 0xF,
            industry_group=(raw >> 60) & 0x7,
            arbitrary_address=bool(raw >> 63),
        )
