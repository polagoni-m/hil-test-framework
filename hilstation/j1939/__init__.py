"""SAE J1939 on SocketCAN: identifier, parameter (SPN) codec, diagnostic
messages (DM1/DM2), the transport protocol (BAM and RTS/CTS) and a node
that runs them on a python-can bus.

Only values from public descriptions of J1939 are used (PGN numbers,
parameter scaling, FMI meanings, transport timeouts). See
docs/j1939.md for the list and where each value comes from.
"""

from .dm import Dtc, Lamps, decode_dm, encode_dm
from .ids import (ADDR_GLOBAL, ADDR_NULL, J1939Id, Name, decode_id, encode_id, is_pdu1)
from .params import PGNS, PgnDef, Spn

__all__ = [
    "ADDR_GLOBAL", "ADDR_NULL", "J1939Id", "Name", "decode_id", "encode_id", "is_pdu1",
    "Dtc", "Lamps", "decode_dm", "encode_dm", "PGNS", "PgnDef", "Spn",
]
