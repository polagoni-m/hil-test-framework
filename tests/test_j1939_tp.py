"""J1939 transport protocol (sans-IO) on a simulated bus with a virtual clock:
BAM and RTS/CTS transfers, packet loss, out-of-order delivery, duplicates,
aborts and every timeout."""

import pytest

from hilstation.j1939.ids import ADDR_GLOBAL, PGN_TP_CM, PGN_TP_DT, decode_id
from hilstation.j1939.tp import (ABORT, ABORT_BUSY, ABORT_CTS_DURING_DT, ABORT_MAX_RETRANSMIT,
                                 ABORT_RESOURCES, ABORT_TIMEOUT, BAM, CTS, EOMA, MAX_SIZE, RTS,
                                 Timeouts, Transport)

pytestmark = pytest.mark.req("J1939-TP-001")

PGN = 0xFEDA
A, B, C = 0x80, 0xF9, 0x33


class Bus:
    """Frames sent in one step are delivered (in order) at the same virtual time;
    ``hook(src, can_id, data)`` returns the frames to really deliver."""

    def __init__(self):
        self.t = 0.0
        self.nodes = {}
        self.queue = []
        self.log = []  # (t, src, can_id, data) as delivered
        self.hook = None
        self.got = {}

    def add(self, addr, **kw):
        tp = Transport(addr, lambda cid, d, a=addr: self.queue.append((a, cid, d)),
                       lambda m, a=addr: self.got.setdefault(a, []).append(m), **kw)
        self.nodes[addr] = tp
        return tp

    def flush(self):
        while self.queue:
            src, cid, d = self.queue.pop(0)
            frames = [(cid, d)] if self.hook is None else self.hook(src, cid, d)
            for cid2, d2 in frames:
                self.log.append((self.t, src, cid2, d2))
                for addr, tp in self.nodes.items():
                    if addr != src:
                        tp.on_frame(cid2, d2, self.t)

    def run(self, seconds, dt=0.001):
        end = self.t + seconds
        self.flush()
        while self.t < end - 1e-12:
            self.t = round(self.t + dt, 6)
            for tp in self.nodes.values():
                tp.poll(self.t)
            self.flush()

    def cm(self, ctrl=None, src=None):
        out = []
        for t, s, cid, d in self.log:
            if decode_id(cid).pgn == PGN_TP_CM and (ctrl is None or d[0] == ctrl) \
                    and (src is None or s == src):
                out.append((t, s, d))
        return out

    def dts(self, src=None):
        return [(t, d[0]) for t, s, cid, d in self.log
                if decode_id(cid).pgn == PGN_TP_DT and (src is None or s == src)]


def payload(n):
    return bytes((i * 37 + 11) & 0xFF for i in range(n))


@pytest.fixture
def bus():
    b = Bus()
    b.add(A)
    b.add(B)
    return b


def kinds(tp):
    return [e.kind for e in tp.events]


# ------------------------------------------------------------------- BAM
def test_bam_spacing_and_reassembly(bus):
    data = payload(100)  # 15 packets
    bus.nodes[A].start(PGN, data, ADDR_GLOBAL, bus.t)
    bus.run(1.0)
    (m,) = bus.got[B]
    assert m.data == data and m.mode == "bam" and m.da == ADDR_GLOBAL and m.packets == 15
    ts = [t for t, _ in bus.dts()]
    t_bam = bus.cm(BAM)[0][0]
    gaps = [b - a for a, b in zip([t_bam] + ts, ts)]
    assert min(gaps) >= 0.050 - 1e-9 and max(gaps) <= 0.051
    assert bus.cm(BAM)[0][2][:5] == bytes([BAM, 100, 0, 15, 0xFF])


def test_bam_out_of_order_still_reassembled(bus):
    held = []

    def swap(src, cid, d):  # deliver packet 2 after packet 3
        if decode_id(cid).pgn == PGN_TP_DT and d[0] == 2:
            held.append((cid, d))
            return []
        if decode_id(cid).pgn == PGN_TP_DT and d[0] == 3:
            return [(cid, d)] + held
        return [(cid, d)]
    bus.hook = swap
    data = payload(30)
    bus.nodes[A].start(PGN, data, ADDR_GLOBAL, bus.t)
    bus.run(0.5)
    assert [s for _, s in bus.dts()] == [1, 3, 2, 4, 5]
    assert bus.got[B][0].data == data


def test_bam_lost_packet_drops_message_at_t1(bus):
    bus.hook = lambda s, cid, d: [] if decode_id(cid).pgn == PGN_TP_DT and d[0] == 2 else [(cid, d)]
    bus.nodes[A].start(PGN, payload(30), ADDR_GLOBAL, bus.t)
    bus.run(1.2)
    assert B not in bus.got
    ev = [e for e in bus.nodes[B].events if e.kind == "bam_timeout"]
    assert len(ev) == 1 and "4 of 5" in ev[0].detail
    # last packet at 0.25 s, T1 = 0.75 s later
    assert ev[0].t == pytest.approx(0.25 + 0.75, abs=0.002)


def test_bam_duplicate_packet_ignored(bus):
    bus.hook = lambda s, cid, d: [(cid, d)] * (2 if decode_id(cid).pgn == PGN_TP_DT else 1)
    data = payload(20)
    bus.nodes[A].start(PGN, data, ADDR_GLOBAL, bus.t)
    bus.run(0.4)
    assert bus.got[B][0].data == data
    assert len(bus.got[B]) == 1


def test_bam_spacing_limits():
    with pytest.raises(ValueError):
        Transport(1, None, None, bam_gap_s=0.040)
    with pytest.raises(ValueError):
        Transport(1, None, None, bam_gap_s=0.250)


def test_bam_gap_counts_from_end_of_a_slow_send():
    """With a clock, a send that takes 3 ms pushes the next packet out by
    3 ms, so the spacing between hand-overs never drops below the gap."""
    clock = [0.0]
    handed = []

    def send(cid, data):
        handed.append(clock[0])
        if decode_id(cid).pgn == PGN_TP_DT and data[0] == 1:
            clock[0] += 0.003  # this send blocks for 3 ms

    tp = Transport(A, send, lambda m: None, clock=lambda: clock[0])
    tp.start(PGN, bytes(30), ADDR_GLOBAL, clock[0])
    while tp.tx:
        clock[0] = round(clock[0] + 0.001, 6)
        tp.poll(clock[0])
    gaps = [round(b - a, 6) for a, b in zip(handed, handed[1:])]
    assert len(handed) == 6  # BAM + 5 packets
    assert min(gaps) >= 0.050
    assert 0.053 <= gaps[1] <= 0.054  # 3 ms send + gap, polled every 1 ms



# ------------------------------------------------------------------ CMDT
@pytest.mark.parametrize("size", [9, 16, 255, MAX_SIZE])
def test_cmdt_sizes(bus, size):
    data = payload(size)
    bus.nodes[A].start(PGN, data, B, bus.t)
    bus.run(0.5)
    (m,) = bus.got[B]
    assert m.data == data and m.mode == "cmdt" and m.da == B
    assert "tx_done" in kinds(bus.nodes[A])
    npk = (size + 6) // 7
    assert len(bus.dts()) == npk
    # one CTS per window of 16 packets, then EOMA
    assert len(bus.cm(CTS)) == (npk + 15) // 16
    assert bus.cm(EOMA)[0][2][1:4] == bytes([size & 0xFF, size >> 8, npk])


def test_cmdt_rejects_bad_sizes(bus):
    with pytest.raises(ValueError):
        bus.nodes[A].start(PGN, payload(8), B, 0)
    with pytest.raises(ValueError):
        bus.nodes[A].start(PGN, payload(MAX_SIZE + 1), B, 0)
    bus.nodes[A].start(PGN, payload(20), B, 0)
    with pytest.raises(RuntimeError):
        bus.nodes[A].start(PGN, payload(20), B, 0)


def test_cmdt_lost_packet_is_requested_again(bus):
    lost = {"done": False}

    def drop5(src, cid, d):
        if decode_id(cid).pgn == PGN_TP_DT and d[0] == 5 and not lost["done"]:
            lost["done"] = True
            return []
        return [(cid, d)]
    bus.hook = drop5
    data = payload(100)  # 15 packets, one window
    bus.nodes[A].start(PGN, data, B, bus.t)
    bus.run(0.5)
    assert bus.got[B][0].data == data
    assert "retransmit_request" in kinds(bus.nodes[B])
    retx = [d for _, _, d in bus.cm(CTS)][1]
    assert (retx[1], retx[2]) == (11, 5), "CTS for packets 5..15 (rest of the window)"
    assert [e for e in bus.nodes[A].events if e.kind == "retransmit"]


def test_cmdt_out_of_order_within_window_needs_no_retransmit(bus):
    held = []

    def reorder(src, cid, d):
        if decode_id(cid).pgn == PGN_TP_DT and d[0] in (3, 4) and len(held) < 2:
            held.append((cid, d))
            return []
        if decode_id(cid).pgn == PGN_TP_DT and d[0] == 6:
            return [(cid, d)] + held[::-1]
        return [(cid, d)]
    bus.hook = reorder
    data = payload(70)  # 10 packets
    bus.nodes[A].start(PGN, data, B, bus.t)
    bus.run(0.5)
    assert [s for _, s in bus.dts()][:6] == [1, 2, 5, 6, 4, 3]
    assert bus.got[B][0].data == data
    assert "retransmit_request" not in kinds(bus.nodes[B])


def test_cmdt_lost_packet_three_times_aborts_with_reason_5(bus):
    bus.hook = lambda s, cid, d: [] if decode_id(cid).pgn == PGN_TP_DT and d[0] == 2 else [(cid, d)]
    bus.nodes[A].start(PGN, payload(30), B, bus.t)
    bus.run(1.0)
    assert B not in bus.got
    aborts = bus.cm(ABORT, src=B)
    assert len(aborts) == 1 and aborts[0][2][1] == ABORT_MAX_RETRANSMIT
    assert kinds(bus.nodes[B]).count("retransmit_request") == 2
    assert "aborted_by_peer" in [e.kind[3:] for e in bus.nodes[A].events if e.kind.startswith("tx_")]
    assert not bus.nodes[A].tx and not bus.nodes[B].rx


def test_cmdt_receiver_abort_stops_sender(bus):
    data = payload(200)  # 29 packets, two windows

    def abort_after_first_window(src, cid, d):
        if decode_id(cid).pgn == PGN_TP_DT and d[0] == 16:
            bus.nodes[B].abort_rx(A, ABORT_RESOURCES, bus.t)
        return [(cid, d)]
    bus.hook = abort_after_first_window
    bus.nodes[A].start(PGN, data, B, bus.t)
    bus.run(2.0)
    assert B not in bus.got
    assert max(s for _, s in bus.dts()) == 16, "no packet after the abort"
    ev = [e for e in bus.nodes[A].events if e.kind == "abort_rx"]
    assert ev and ev[0].detail == f"reason {ABORT_RESOURCES}"


def test_cmdt_sender_t3_timeout_without_cts(bus):
    del bus.nodes[B]  # nobody answers the RTS
    bus.nodes[A].start(PGN, payload(20), B, bus.t)
    bus.run(1.3)
    (ab,) = bus.cm(ABORT, src=A)
    assert ab[2][1] == ABORT_TIMEOUT and ab[0] == pytest.approx(1.25, abs=0.002)


def test_cmdt_receiver_t1_timeout_when_last_packet_lost(bus):
    bus.hook = lambda s, cid, d: [] if decode_id(cid).pgn == PGN_TP_DT and d[0] == 3 else [(cid, d)]
    bus.nodes[A].start(PGN, payload(20), B, bus.t)  # 3 packets, the last one lost
    bus.run(1.0)
    (ab,) = bus.cm(ABORT, src=B)
    assert ab[2][1] == ABORT_TIMEOUT
    assert ab[0] == pytest.approx(0.75, abs=0.003), "T1 after packet 2"


def test_cmdt_receiver_hold_then_resume(bus):
    bus.nodes[B].hold_next_rts = 0.5  # Th
    data = payload(40)
    bus.nodes[A].start(PGN, data, B, bus.t)
    bus.run(1.0)
    assert bus.got[B][0].data == data
    first_cts = bus.cm(CTS)
    assert first_cts[0][2][1] == 0, "CTS(0) = hold"
    assert first_cts[1][0] == pytest.approx(0.5, abs=0.002)
    assert "hold_rx" in kinds(bus.nodes[A])


def test_cmdt_hold_longer_than_t4_times_out_sender(bus):
    bus.nodes[B].hold_next_rts = 1.2  # longer than T4 = 1.05 s
    bus.nodes[A].start(PGN, payload(40), B, bus.t)
    bus.run(1.3)
    ab = bus.cm(ABORT, src=A)
    assert ab and ab[0][2][1] == ABORT_TIMEOUT
    assert ab[0][0] == pytest.approx(1.05, abs=0.002)


def test_second_rts_from_same_sender_is_refused(bus):
    from hilstation.j1939.ids import encode_id
    bus.nodes[B].hold_next_rts = 0.5  # keep the first transfer open
    bus.nodes[A].start(PGN, payload(40), B, bus.t)
    bus.flush()
    assert (A, False) in bus.nodes[B].rx
    # a second RTS from A while the first transfer is open
    second = bytes([RTS, 20, 0, 3, 0xFF, 0xCA, 0xFE, 0x00])
    bus.nodes[B].on_frame(encode_id(7, PGN_TP_CM, A, B), second, 0.0)
    assert any(s == B and d[0] == ABORT and d[1] == ABORT_BUSY for s, c, d in bus.queue)


def test_cts_while_sending_aborts(bus):
    a = bus.nodes[A]
    a.start(PGN, payload(40), B, 0.0)
    cts = bytes([CTS, 2, 1, 0xFF, 0xFF, 0xDA, 0xFE, 0x00])
    a._tx_on_cm(B, cts, 0.0)
    a._tx_on_cm(B, cts, 0.0)  # second CTS before the window went out
    assert any(d[0] == ABORT and d[1] == ABORT_CTS_DURING_DT for _, _, d in bus.queue)


def test_parallel_bam_and_cmdt_from_one_node():
    b = Bus()
    b.add(A)
    b.add(B)
    b.add(C)
    d1, d2 = payload(50), payload(300)
    b.nodes[A].start(0xFECA, d1, ADDR_GLOBAL, 0.0)
    b.nodes[A].start(PGN, d2, B, 0.0)
    b.run(1.0)
    assert {m.pgn: m.data for m in b.got[B]} == {0xFECA: d1, PGN: d2}
    assert [m.data for m in b.got[C]] == [d1], "C only sees the broadcast"


def test_custom_timeouts_are_used():
    t = Timeouts(t3=0.3)
    b = Bus()
    b.add(A, timeouts=t)
    b.nodes[A].start(PGN, payload(20), B, 0.0)
    b.run(0.35)
    assert b.cm(ABORT, src=A)[0][0] == pytest.approx(0.3, abs=0.002)
