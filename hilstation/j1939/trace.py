"""Readable J1939 bus trace (candump-like, with PGN names and decoded TP)."""

from __future__ import annotations

from .ids import PGN_NAMES, decode_id
from .params import PGNS

PERIODIC = {0xF004, 0xFEF1, 0xF001, 0xF009, 0xFF10}


def describe(can_id: int, data: bytes) -> str:
    j = decode_id(can_id)
    name = PGN_NAMES.get(j.pgn) or (PGNS[j.pgn].name if j.pgn in PGNS else f"PGN {j.pgn}")
    da = "" if j.da == 0xFF else f" -> {j.da:02X}"
    return f"{can_id:08X} [{len(data)}] {data.hex(' ').upper()}  {name} {j.sa:02X}{da}"


def format_trace(node, skip_periodic: bool = True) -> str:
    """Every frame the node received (and sent), oldest first."""
    rows = [(f.t, "rx", f.can_id, f.data, f.dropped) for f in node.frames]
    rows += [(t, "tx", cid, d, False) for t, cid, d in node.tx_log]
    rows.sort(key=lambda r: r[0])
    if not rows:
        return ""
    t0 = rows[0][0]
    out = []
    for t, d, cid, data, dropped in rows:
        if skip_periodic and decode_id(cid).pgn in PERIODIC:
            continue
        flag = " (dropped by test)" if dropped else ""
        out.append(f"{t - t0:10.4f} {d} {describe(cid, data)}{flag}")
    return "\n".join(out) + "\n"
