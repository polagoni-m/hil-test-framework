"""J1939 transport protocol (messages of 9..1785 bytes), sans-IO.

``Transport`` handles both directions for one node address. It never
touches a bus or a clock: received TP.CM / TP.DT frames go in through
``on_frame(can_id, data, now)``, time goes in through ``poll(now)``, and
frames to send come out through the ``send(can_id, data)`` callback.
Completed messages are delivered to ``on_message(Message)``.

Broadcast (BAM): TP.CM_BAM, then the data packets with 50..200 ms between
them; no handshake, so a lost packet loses the message.

Connection mode (RTS/CTS): RTS -> CTS (n packets from packet k) -> data
packets -> ... -> End of Message Acknowledgement; either side may send
Connection Abort. The receiver controls the flow and asks again for lost
packets.

Receiver policy in this implementation:

* packets are stored by sequence number, so packets of a window may arrive
  in any order;
* when the last packet of a CTS window has arrived and packets are still
  missing, the receiver waits ``reorder_s`` for late packets, then sends a
  CTS for the first missing packet (a retransmission request); after
  ``max_retries`` requests for the same window it aborts with reason 5;
* duplicate and out-of-window packets are ignored (counted);
* BAM: a message with missing packets is dropped at T1.

Timeouts (public values): Tr 200 ms, Th 500 ms, T1 750 ms, T2 1250 ms,
T3 1250 ms, T4 1050 ms.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .ids import ADDR_GLOBAL, PGN_TP_CM, PGN_TP_DT, decode_id, encode_id

RTS, CTS, EOMA, BAM, ABORT = 16, 17, 19, 32, 255
MAX_SIZE = 1785

ABORT_BUSY = 1
ABORT_RESOURCES = 2
ABORT_TIMEOUT = 3
ABORT_CTS_DURING_DT = 4
ABORT_MAX_RETRANSMIT = 5
ABORT_UNEXPECTED_DT = 6
ABORT_BAD_SEQ = 7
ABORT_DUP_SEQ = 8

TP_PRIORITY = 7


@dataclass(frozen=True)
class Timeouts:
    tr: float = 0.200
    th: float = 0.500
    t1: float = 0.750
    t2: float = 1.250
    t3: float = 1.250
    t4: float = 1.050


@dataclass
class Message:
    pgn: int
    sa: int
    da: int
    data: bytes
    mode: str  # "single", "bam", "cmdt"
    t_start: float
    t_end: float
    packets: int = 1


@dataclass
class Event:
    t: float
    kind: str
    peer: int
    pgn: int
    detail: str = ""


def _pgn_bytes(pgn: int) -> bytes:
    return bytes([pgn & 0xFF, (pgn >> 8) & 0xFF, (pgn >> 16) & 0xFF])


def _pgn_of(data: bytes) -> int:
    return data[5] | data[6] << 8 | data[7] << 16


def abort_payload(reason: int, pgn: int) -> bytes:
    return bytes([ABORT, reason, 0xFF, 0xFF, 0xFF]) + _pgn_bytes(pgn)


@dataclass
class _TxSession:
    pgn: int
    da: int
    data: bytes
    t_start: float
    npk: int
    bam: bool
    state: str = "wait_cts"  # bam / wait_cts / send / done
    next_seq: int = 1
    window_end: int = 0
    highest_sent: int = 0
    deadline: float = 0.0
    retransmits: int = 0
    done: Callable[["_TxSession", str], None] | None = None
    result: str = ""


@dataclass
class _RxSession:
    pgn: int
    sa: int
    da: int
    size: int
    npk: int
    t_start: float
    bam: bool
    max_per_cts: int = 255
    packets: dict = field(default_factory=dict)
    win_start: int = 1
    win_end: int = 0
    deadline: float = 0.0
    gap_deadline: float | None = None
    retries: int = 0
    duplicates: int = 0
    out_of_window: int = 0
    retransmit_requests: int = 0
    held: bool = False

    def missing(self, lo: int, hi: int) -> list[int]:
        return [s for s in range(lo, hi + 1) if s not in self.packets]


class Transport:
    def __init__(self, address: int, send: Callable[[int, bytes], None],
                 on_message: Callable[[Message], None], *, bam_gap_s: float = 0.050,
                 cts_window: int = 16, max_retries: int = 2, reorder_s: float = 0.050,
                 timeouts: Timeouts = Timeouts(),
                 clock: Callable[[], float] | None = None) -> None:
        """clock: the time base of ``now`` (e.g. time.monotonic). When given, the
        next BAM packet is timed from the moment the previous send returned,
        so a slow send cannot make two packets closer than bam_gap_s."""
        if not 0.050 <= bam_gap_s <= 0.200:
            raise ValueError("BAM packet spacing must be 50..200 ms")
        self.address = address
        self._send = send
        self.on_message = on_message
        self.bam_gap_s = bam_gap_s
        self.cts_window = max(1, min(255, cts_window))
        self.max_retries = max_retries
        self.reorder_s = reorder_s
        self.to = timeouts
        self._clock = clock
        self.tx: dict[int, _TxSession] = {}  # key: destination (0xFF = BAM)
        self.rx: dict[tuple[int, bool], _RxSession] = {}  # key: (source, bam)
        self.events: list[Event] = []
        self.hold_next_rts = 0.0  # test hook: answer the next RTS with CTS(0) for this long

    # ---------------------------------------------------------------- helpers
    def _event(self, t, kind, peer, pgn, detail=""):
        self.events.append(Event(t, kind, peer, pgn, detail))

    def _cm(self, da: int, payload: bytes) -> None:
        self._send(encode_id(TP_PRIORITY, PGN_TP_CM, self.address, da), payload)

    def _dt(self, da: int, payload: bytes) -> None:
        self._send(encode_id(TP_PRIORITY, PGN_TP_DT, self.address, da), payload)

    # ---------------------------------------------------------------- sending
    def busy(self, da: int) -> bool:
        return da in self.tx

    def start(self, pgn: int, data: bytes, da: int, now: float,
              done: Callable | None = None) -> None:
        """Start sending ``data`` (9..1785 bytes) to ``da`` (0xFF: BAM)."""
        n = len(data)
        if not 9 <= n <= MAX_SIZE:
            raise ValueError(f"transport messages are 9..{MAX_SIZE} bytes, not {n}")
        if da in self.tx:
            raise RuntimeError(f"a transfer to {da:#04x} is already running")
        npk = (n + 6) // 7
        bam = da == ADDR_GLOBAL
        s = _TxSession(pgn, da, bytes(data), now, npk, bam, done=done)
        size = bytes([n & 0xFF, n >> 8, npk])
        if bam:
            self._cm(da, bytes([BAM]) + size + b"\xff" + _pgn_bytes(pgn))
            s.state, s.deadline = "bam", now + self.bam_gap_s
        else:
            self._cm(da, bytes([RTS]) + size + b"\xff" + _pgn_bytes(pgn))
            s.state, s.deadline = "wait_cts", now + self.to.t3
        self.tx[da] = s
        self._event(now, "tx_start", da, pgn, f"{n} B, {npk} packets, {'BAM' if bam else 'RTS'}")

    def _send_packet(self, s: _TxSession, seq: int) -> None:
        chunk = s.data[(seq - 1) * 7: seq * 7].ljust(7, b"\xff")
        self._dt(s.da, bytes([seq]) + chunk)
        s.highest_sent = max(s.highest_sent, seq)

    def _tx_finish(self, s: _TxSession, result: str, now: float) -> None:
        s.state, s.result = "done", result
        self.tx.pop(s.da, None)
        self._event(now, "tx_" + result, s.da, s.pgn, f"retransmits {s.retransmits}")
        if s.done:
            s.done(s, result)

    def _tx_abort(self, s: _TxSession, reason: int, now: float, result: str) -> None:
        self._cm(s.da, abort_payload(reason, s.pgn))
        self._event(now, "abort_sent", s.da, s.pgn, f"reason {reason}")
        self._tx_finish(s, result, now)

    def abort_tx(self, da: int, reason: int, now: float) -> None:
        s = self.tx.get(da)
        if s is not None and not s.bam:
            self._tx_abort(s, reason, now, "aborted")

    def _tx_on_cm(self, sa: int, data: bytes, now: float) -> None:
        s = self.tx.get(sa)
        if s is None or s.bam or _pgn_of(data) != s.pgn:
            return
        ctrl = data[0]
        if ctrl == CTS:
            n, nxt = data[1], data[2]
            if s.state == "send":
                self._tx_abort(s, ABORT_CTS_DURING_DT, now, "aborted")
                return
            if n == 0:
                s.deadline = now + self.to.t4
                self._event(now, "hold_rx", sa, s.pgn)
                return
            if not 1 <= nxt <= s.npk:
                self._tx_abort(s, ABORT_BAD_SEQ, now, "aborted")
                return
            if nxt <= s.highest_sent:
                s.retransmits += 1
                self._event(now, "retransmit", sa, s.pgn, f"from packet {nxt}")
            s.next_seq, s.window_end = nxt, min(nxt + n - 1, s.npk)
            s.state = "send"
        elif ctrl == EOMA:
            if s.state == "wait_cts" and s.highest_sent == s.npk:
                self._tx_finish(s, "done", now)
        elif ctrl == ABORT:
            self._event(now, "abort_rx", sa, s.pgn, f"reason {data[1]}")
            self._tx_finish(s, "aborted_by_peer", now)

    def _tx_poll(self, now: float) -> None:
        for s in list(self.tx.values()):
            if s.state == "bam":
                if now >= s.deadline:
                    self._send_packet(s, s.next_seq)
                    s.next_seq += 1
                    if s.next_seq > s.npk:
                        self._tx_finish(s, "done", now)
                    else:
                        sent_at = self._clock() if self._clock is not None else now
                        s.deadline = max(now, sent_at) + self.bam_gap_s
            elif s.state == "send":
                while s.next_seq <= s.window_end:
                    self._send_packet(s, s.next_seq)
                    s.next_seq += 1
                s.state, s.deadline = "wait_cts", now + self.to.t3
            elif s.state == "wait_cts" and now >= s.deadline:
                self._tx_abort(s, ABORT_TIMEOUT, now, "timeout")

    # -------------------------------------------------------------- receiving
    def abort_rx(self, sa: int, reason: int, now: float) -> None:
        """Abort a connection-mode transfer we are receiving from ``sa``."""
        s = self.rx.pop((sa, False), None)
        if s is not None:
            self._cm(sa, abort_payload(reason, s.pgn))
            self._event(now, "abort_sent", sa, s.pgn, f"reason {reason}")

    def _send_cts(self, s: _RxSession, start: int, now: float) -> None:
        n = min(self.cts_window, s.max_per_cts, s.npk - start + 1)
        s.win_start, s.win_end = start, start + n - 1
        s.gap_deadline = None
        s.deadline = now + self.to.t2
        self._cm(s.sa, bytes([CTS, n, start, 0xFF, 0xFF]) + _pgn_bytes(s.pgn))

    def _rx_on_cm(self, sa: int, da: int, data: bytes, now: float) -> None:
        ctrl = data[0]
        if ctrl == BAM and da == ADDR_GLOBAL:
            size, npk = data[1] | data[2] << 8, data[3]
            if not 9 <= size <= MAX_SIZE or npk != (size + 6) // 7:
                self._event(now, "bam_bad_announce", sa, _pgn_of(data))
                return
            if (sa, True) in self.rx:
                self._event(now, "bam_replaced", sa, self.rx[(sa, True)].pgn)
            self.rx[(sa, True)] = _RxSession(_pgn_of(data), sa, da, size, npk, now, True,
                                             deadline=now + self.to.t1)
        elif ctrl == RTS and da == self.address:
            size, npk, maxp = data[1] | data[2] << 8, data[3], data[4]
            pgn = _pgn_of(data)
            if (sa, False) in self.rx:
                self._cm(sa, abort_payload(ABORT_BUSY, pgn))
                self._event(now, "abort_sent", sa, pgn, f"reason {ABORT_BUSY}")
                return
            if not 9 <= size <= MAX_SIZE or npk != (size + 6) // 7:
                self._cm(sa, abort_payload(ABORT_RESOURCES, pgn))
                self._event(now, "abort_sent", sa, pgn, f"reason {ABORT_RESOURCES}")
                return
            s = _RxSession(pgn, sa, da, size, npk, now, False, max_per_cts=maxp or 255)
            self.rx[(sa, False)] = s
            self._event(now, "rx_start", sa, pgn, f"{size} B, {npk} packets")
            if self.hold_next_rts > 0:
                self._cm(sa, bytes([CTS, 0, 0xFF, 0xFF, 0xFF]) + _pgn_bytes(pgn))
                s.win_start, s.win_end = 1, 0
                s.deadline = now + self.hold_next_rts
                s.gap_deadline = None
                s.held = True
                self._event(now, "hold_sent", sa, pgn, f"{self.hold_next_rts:.3f} s")
                self.hold_next_rts = 0.0
                return
            self._send_cts(s, 1, now)
        elif ctrl == ABORT and da == self.address:
            s = self.rx.pop((sa, False), None)
            if s is not None:
                self._event(now, "abort_rx", sa, s.pgn, f"reason {data[1]}")

    def _rx_on_dt(self, sa: int, da: int, data: bytes, now: float) -> None:
        bam = da == ADDR_GLOBAL
        s = self.rx.get((sa, bam))
        if s is None:
            if not bam and da == self.address:
                self._event(now, "unexpected_dt", sa, 0, f"seq {data[0]}")
            return
        seq = data[0]
        if bam:
            if not 1 <= seq <= s.npk:
                s.out_of_window += 1
                return
        elif not s.win_start <= seq <= s.win_end:
            s.out_of_window += 1
            self._event(now, "dt_out_of_window", sa, s.pgn, f"seq {seq}")
            return
        if seq in s.packets:
            s.duplicates += 1
            self._event(now, "dt_duplicate", sa, s.pgn, f"seq {seq}")
            if bam:
                return
        else:
            s.packets[seq] = bytes(data[1:8])
        s.deadline = now + self.to.t1
        if bam:
            if len(s.packets) == s.npk:
                self._deliver(s, now)
            return
        if not s.missing(s.win_start, s.win_end):
            s.retries = 0
            if len(s.packets) == s.npk:
                self._cm(sa, bytes([EOMA, s.size & 0xFF, s.size >> 8, s.npk, 0xFF])
                         + _pgn_bytes(s.pgn))
                self._deliver(s, now)
            else:
                self._send_cts(s, s.missing(1, s.npk)[0], now)
        elif seq == s.win_end or s.win_end in s.packets:
            if s.gap_deadline is None:
                s.gap_deadline = now + self.reorder_s

    def _deliver(self, s: _RxSession, now: float) -> None:
        self.rx.pop((s.sa, s.bam), None)
        data = b"".join(s.packets[i] for i in range(1, s.npk + 1))[: s.size]
        self._event(now, "rx_done", s.sa, s.pgn,
                    f"{s.size} B, dup {s.duplicates}, out-of-window {s.out_of_window}, "
                    f"retransmit requests {s.retransmit_requests}")
        self.on_message(Message(s.pgn, s.sa, s.da, data, "bam" if s.bam else "cmdt",
                                s.t_start, now, s.npk))

    def _rx_poll(self, now: float) -> None:
        for key, s in list(self.rx.items()):
            if s.held:
                if now >= s.deadline:
                    s.held = False
                    self._send_cts(s, 1, now)
                continue
            if not s.bam and s.gap_deadline is not None and now >= s.gap_deadline:
                missing = s.missing(s.win_start, s.win_end)
                if not missing:
                    continue
                if s.retries >= self.max_retries:
                    self.rx.pop(key, None)
                    self._cm(s.sa, abort_payload(ABORT_MAX_RETRANSMIT, s.pgn))
                    self._event(now, "abort_sent", s.sa, s.pgn,
                                f"reason {ABORT_MAX_RETRANSMIT}, missing {missing}")
                    continue
                s.retries += 1
                s.retransmit_requests += 1
                self._event(now, "retransmit_request", s.sa, s.pgn, f"missing {missing}")
                start = missing[0]
                n = s.win_end - start + 1
                s.win_start = start
                s.gap_deadline = None
                s.deadline = now + self.to.t2
                self._cm(s.sa, bytes([CTS, n, start, 0xFF, 0xFF]) + _pgn_bytes(s.pgn))
            elif now >= s.deadline:
                self.rx.pop(key, None)
                if s.bam:
                    self._event(now, "bam_timeout", s.sa, s.pgn,
                                f"{len(s.packets)} of {s.npk} packets")
                else:
                    self._cm(s.sa, abort_payload(ABORT_TIMEOUT, s.pgn))
                    self._event(now, "abort_sent", s.sa, s.pgn,
                                f"reason {ABORT_TIMEOUT}, {len(s.packets)} of {s.npk}")

    # ------------------------------------------------------------------ entry
    def on_frame(self, can_id: int, data: bytes, now: float) -> bool:
        """Feed a received frame. Returns True if it was a transport frame."""
        jid = decode_id(can_id)
        if jid.pgn not in (PGN_TP_CM, PGN_TP_DT) or len(data) < 8:
            return False
        if jid.da not in (self.address, ADDR_GLOBAL) or jid.sa == self.address:
            return True
        data = bytes(data)
        if jid.pgn == PGN_TP_CM:
            if data[0] in (CTS, EOMA) or (data[0] == ABORT and jid.sa in self.tx):
                self._tx_on_cm(jid.sa, data, now)
            if data[0] in (BAM, RTS, ABORT):
                self._rx_on_cm(jid.sa, jid.da, data, now)
        else:
            self._rx_on_dt(jid.sa, jid.da, data, now)
        self.poll(now)
        return True

    def poll(self, now: float) -> None:
        self._tx_poll(now)
        self._rx_poll(now)

    def next_deadline(self) -> float | None:
        ts = [s.deadline for s in self.tx.values()]
        for s in self.rx.values():
            ts.append(s.deadline)
            if s.gap_deadline is not None:
                ts.append(s.gap_deadline)
        return min(ts) if ts else None
