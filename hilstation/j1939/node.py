"""A J1939 node on a python-can bus (SocketCAN vcan in this project).

One background thread receives frames, runs the transport protocol and
answers requests; every received frame is logged with its kernel receive
timestamp converted to CLOCK_MONOTONIC (``time.monotonic()``, shared by all
processes on the host). The kernel stamps CAN frames with CLOCK_REALTIME,
which can be stepped by time synchronisation (in WSL2 it was seen to jump
by about 1.8 s every 32 s); a stepped wall clock would put false gaps into
every timing measurement. Test hooks:

* ``rx_drop(can_id, data) -> bool``: received frames for which it returns
  True are logged as dropped and not processed (simulated packet loss on
  the receive side);
* ``tx_hook(can_id, data) -> list[(can_id, data)]``: rewrites what this
  node sends (drop, duplicate or reorder frames on the send side).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .ids import (ADDR_GLOBAL, PGN_ACK, PGN_ADDRESS_CLAIMED, PGN_REQUEST, PGN_TP_CM,
                  PGN_TP_DT, Name, decode_id, encode_id)
from .tp import Message, Transport


@dataclass(frozen=True)
class RxFrame:
    t: float  # kernel receive timestamp on the time.monotonic() base
    can_id: int
    data: bytes
    dropped: bool = False


class J1939Node:
    def __init__(self, channel: str, address: int, name: Name | None = None, *,
                 interface: str = "socketcan", bam_gap_s: float = 0.050,
                 cts_window: int = 16, reorder_s: float = 0.050, bus=None) -> None:
        import can

        self._can = can
        self.address = address
        self.name = name
        self.bus = bus or can.Bus(interface=interface, channel=channel,
                                  receive_own_messages=False)
        self._own_bus = bus is None
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self.frames: list[RxFrame] = []
        self.std_frames: list[RxFrame] = []  # 11-bit frames (logged, not processed)
        self.messages: list[Message] = []
        self.tx_log: list[tuple[float, int, bytes]] = []
        self.responders: dict[int, Callable[[int], bytes | None]] = {}
        self.rx_drop: Callable[[int, bytes], bool] | None = None
        self.tx_hook: Callable[[int, bytes], list] | None = None
        self.tp = Transport(address, self._send_raw, self._on_message, bam_gap_s=bam_gap_s,
                            cts_window=cts_window, reorder_s=reorder_s, clock=time.monotonic)
        self.tx_errors = 0
        self._last_t = 0.0
        self.clock_steps_seen = 0  # frames whose stamp straddled a wall-clock step
        self.max_rx_lag = 0.0  # worst (handling time - kernel timestamp) [s]
        self.rx_lag_log: list[tuple[float, float]] = []  # (kernel time, lag) when > 0.2 s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"j1939-{address:02x}",
                                        daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ send
    def _send_raw(self, can_id: int, data: bytes) -> None:
        frames = [(can_id, data)]
        if self.tx_hook is not None:
            frames = self.tx_hook(can_id, bytes(data))
        for cid, d in frames:
            msg = self._can.Message(arbitration_id=cid, data=bytes(d), is_extended_id=True)
            try:
                self.bus.send(msg, timeout=0.2)
                self.tx_log.append((time.monotonic(), cid, bytes(d)))
            except self._can.CanError:
                self.tx_errors += 1

    def send_frame(self, can_id: int, data: bytes) -> None:
        """Send one frame exactly as given, with any source address (fault
        injection, e.g. a competing Address Claimed)."""
        with self._lock:
            self._send_raw(can_id, bytes(data))

    def send(self, pgn: int, data: bytes, da: int = ADDR_GLOBAL, priority: int = 6) -> None:
        """Send a message of any length (single frame or transport protocol)."""
        with self._lock:
            if len(data) <= 8:
                self._send_raw(encode_id(priority, pgn, self.address, da),
                               bytes(data).ljust(8, b"\xff"))
            else:
                self.tp.start(pgn, bytes(data), da, time.monotonic())
                self._cv.notify_all()

    def request(self, pgn: int, da: int = ADDR_GLOBAL, priority: int = 6) -> float:
        """Send a request for ``pgn``; returns the time.monotonic() it was sent."""
        t = time.monotonic()
        self.send(PGN_REQUEST, bytes([pgn & 0xFF, (pgn >> 8) & 0xFF, pgn >> 16]), da, priority)
        return t

    def claim_address(self) -> None:
        if self.name is None:
            raise ValueError("node has no NAME")
        self.send(PGN_ADDRESS_CLAIMED, self.name.to_bytes())

    def abort_rx(self, sa: int, reason: int) -> None:
        with self._lock:
            self.tp.abort_rx(sa, reason, time.monotonic())

    # --------------------------------------------------------------- receive
    def _on_message(self, m: Message) -> None:
        self.messages.append(m)
        self._cv.notify_all()

    def _handle(self, can_id: int, data: bytes, t: float) -> None:
        now = time.monotonic()
        if self.tp.on_frame(can_id, data, now):
            return
        j = decode_id(can_id)
        if j.sa == self.address:
            return
        if j.pgn == PGN_REQUEST and j.da in (self.address, ADDR_GLOBAL) and len(data) >= 3:
            want = data[0] | data[1] << 8 | data[2] << 16
            fn = self.responders.get(want)
            if fn is not None:
                payload = fn(j.sa)
                if payload is not None:
                    dest = ADDR_GLOBAL if (j.da == ADDR_GLOBAL or len(payload) <= 8) else j.sa
                    if len(payload) <= 8:
                        self._send_raw(encode_id(6, want, self.address, j.sa),
                                       bytes(payload).ljust(8, b"\xff"))
                    elif not self.tp.busy(dest):
                        self.tp.start(want, payload, dest, now)
            elif j.da == self.address:  # NACK a destination-specific request
                nack = bytes([1, 0xFF, 0xFF, 0xFF, j.sa]) + bytes(data[:3])
                self._send_raw(encode_id(6, PGN_ACK, self.address, ADDR_GLOBAL), nack)
            return
        if j.da in (self.address, ADDR_GLOBAL):
            self.messages.append(Message(j.pgn, j.sa, j.da, bytes(data), "single", t, t))
            self._cv.notify_all()

    def _to_monotonic(self, t_kernel: float) -> float:
        """Kernel (CLOCK_REALTIME) receive stamp -> time.monotonic() base, with the
        realtime offset sampled now. If the wall clock was stepped between the
        stamp and now, the result lands outside [previous frame, now]; it is
        then replaced by the handling time (accurate to the receive lag)."""
        now = time.monotonic()
        t = t_kernel - (time.time() - now)
        if t > now + 0.002 or t < self._last_t - 0.002:  # 2 ms: sampling jitter
            self.clock_steps_seen += 1
            t = now
        self._last_t = t
        return t

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                dl = self.tp.next_deadline()
            timeout = 0.005 if dl is None else max(0.0, min(0.005, dl - time.monotonic()))
            msg = self.bus.recv(timeout=timeout)
            if msg is not None:
                t = self._to_monotonic(msg.timestamp)
                lag = time.monotonic() - t
                if lag > self.max_rx_lag:
                    self.max_rx_lag = lag
                if lag > 0.2 and len(self.rx_lag_log) < 1000:
                    self.rx_lag_log.append((t, lag))
            with self._lock:
                if msg is not None and not msg.is_extended_id and not msg.is_error_frame:
                    self.std_frames.append(RxFrame(t, msg.arbitration_id,
                                                   bytes(msg.data)))
                elif msg is not None and not msg.is_error_frame:
                    data = bytes(msg.data)
                    drop = self.rx_drop is not None and self.rx_drop(msg.arbitration_id, data)
                    self.frames.append(RxFrame(t, msg.arbitration_id, data, drop))
                    if not drop:
                        self._handle(msg.arbitration_id, data, t)
                self.tp.poll(time.monotonic())

    # ----------------------------------------------------------------- query
    def mark(self) -> tuple[int, int]:
        with self._lock:
            return len(self.frames), len(self.messages)

    def wait_message(self, pred: Callable[[Message], bool], timeout: float,
                     since: int = 0) -> Message | None:
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                for m in self.messages[since:]:
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(min(left, 0.05))

    def frames_since(self, mark: int) -> list[RxFrame]:
        with self._lock:
            return list(self.frames[mark:])

    def tp_frames(self, since: int = 0) -> list[RxFrame]:
        return [f for f in self.frames_since(since)
                if decode_id(f.can_id).pgn in (PGN_TP_CM, PGN_TP_DT)]

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        if self._own_bus:
            self.bus.shutdown()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
