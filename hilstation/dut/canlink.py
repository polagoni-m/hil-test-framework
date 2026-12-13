"""CAN link to the DUT through python-can (SocketCAN on Linux).

A background thread records every received frame with its kernel
timestamp, so tests can analyse rates and latencies after the fact.
Transmitted frames are recorded too, with the host time they were sent.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from . import canproto
from .canproto import Mode


@dataclass(frozen=True)
class Frame:
    t: float  # host time [s] (time.time() base)
    arb_id: int
    data: bytes
    tx: bool = False


def socketcan_available(channel: str) -> bool:
    """True if a SocketCAN interface with this name exists and is up."""
    try:
        with open(f"/sys/class/net/{channel}/operstate", encoding="ascii") as fh:
            state = fh.read().strip()
    except OSError:
        return False
    # vcan reports "unknown" when up
    return state in ("up", "unknown")


class CanLink:
    def __init__(self, channel: str, node_id: int = 1, interface: str = "socketcan"):
        import can  # python-can, imported lazily so unit tests do not need it

        self.node_id = node_id
        self._bus = can.Bus(interface=interface, channel=channel, receive_own_messages=False)
        self._can = can
        self._frames: list[Frame] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._counter = 0
        self._thread = threading.Thread(target=self._rx_loop, name="can-rx", daemon=True)
        self._thread.start()

    # -- receive ---------------------------------------------------------
    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            msg = self._bus.recv(timeout=0.05)
            if msg is None:
                continue
            with self._lock:
                self._frames.append(Frame(msg.timestamp, msg.arbitration_id, bytes(msg.data)))

    def mark(self) -> int:
        """Index of the next frame to be recorded (use with frames_since)."""
        with self._lock:
            return len(self._frames)

    def frames_since(self, mark: int) -> list[Frame]:
        with self._lock:
            return list(self._frames[mark:])

    def wait_for(self, predicate, timeout: float, since: int | None = None) -> Frame | None:
        start = self.mark() if since is None else since
        deadline = time.time() + timeout
        seen = start
        while time.time() < deadline:
            new = self.frames_since(seen)
            seen += len(new)
            for f in new:
                if predicate(f):
                    return f
            time.sleep(0.005)
        return None

    # -- transmit --------------------------------------------------------
    def send_cmd(self, mode: Mode, setpoint: float, flags: int = 0, corrupt_crc: bool = False,
                 repeat_counter: bool = False) -> Frame:
        if not repeat_counter:
            self._counter = (self._counter + 1) & 0xFF
        arb, data = canproto.encode_cmd(self.node_id, mode, setpoint, self._counter, flags,
                                        corrupt_crc)
        msg = self._can.Message(arbitration_id=arb, data=data, is_extended_id=False)
        self._bus.send(msg, timeout=0.1)
        f = Frame(time.time(), arb, data, tx=True)
        with self._lock:
            self._frames.append(f)
        return f

    @property
    def telem_id(self) -> int:
        return canproto.ID_TELEM_BASE + self.node_id

    @property
    def hb_id(self) -> int:
        return canproto.ID_HB_BASE + self.node_id

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        self._bus.shutdown()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def dut_time_axis(frames: list[Frame], telem_id: int, hb_id: int, telem_period_ms: float = 10.0):
    """Assign DUT-clock times [ms] to received TELEM frames.

    The firmware's telemetry thread wakes every ``telem_period_ms`` of its own
    clock, sends TELEM, and on every 10th wake-up sends a heartbeat carrying
    its uptime in ms right after that TELEM. A TELEM that follows a heartbeat
    by k frames was therefore sent k periods after the heartbeat's uptime.
    Frames received before the first heartbeat are dropped. Returns a list of
    (frame, dut_ms) for TELEM frames.
    """
    out = []
    anchor = None
    n_since = 0
    for f in frames:
        if f.tx:
            continue
        if f.arb_id == hb_id:
            hb = canproto.decode_heartbeat(f.data)
            anchor = hb.uptime_ms
            n_since = 0
        elif f.arb_id == telem_id and anchor is not None:
            n_since += 1
            out.append((f, anchor + n_since * telem_period_ms))
    return out
