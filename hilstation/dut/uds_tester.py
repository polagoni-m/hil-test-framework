"""UDS (ISO 14229) tester for the motor controller over ISO-TP on SocketCAN.

python-can + can-isotp carry the ISO-TP (ISO 15765-2) frames; udsoncan
encodes and decodes the services. Negative tests need requests that
udsoncan refuses to build (wrong lengths, bad sub-functions), so
:meth:`UdsTester.request` also sends raw service bytes over the same
ISO-TP connection and returns the final response with the number of
response-pending (0x78) answers seen before it.

The security-access key function mirrors the firmware's demonstration
transform (``uds_security_key`` in lib/uds of motor-controller-firmware).
It is a fixed XOR/rotate/add and NOT cryptographic.
"""

from __future__ import annotations

import time
import zlib
from dataclasses import dataclass, field

# Identifiers (see motor-controller-firmware lib/uds/include/uds/uds_server.h)
REQ_ID = 0x7E0
RSP_ID = 0x7E8

DID_ACTIVE_SESSION = 0xF186
DID_SERIAL = 0xF18C
DID_SW_VERSION = 0xF195
DID_SLOT2_STATUS = 0xF1A0
DID_MOTOR_SPEED = 0x0100
DID_BUS_VOLTAGE = 0x0101
DID_BUS_CURRENT = 0x0102
DID_FAULT_FLAGS = 0x0103
DID_CAL_I_MAX = 0x0200

# Slot 2 (flash-area slot1_partition of the native_sim / STM32G474 layout)
SLOT2_ADDR = 0x00075000
SLOT2_SIZE = 430080

RID_ERASE_MEMORY = 0xFF00
RID_SELF_TEST = 0x0201

SLOT_STATES = {0: "unknown", 1: "erased", 2: "downloading", 3: "valid", 4: "invalid"}

NRC_NAMES = {
    0x10: "generalReject", 0x11: "serviceNotSupported", 0x12: "subFunctionNotSupported",
    0x13: "incorrectMessageLengthOrInvalidFormat", 0x14: "responseTooLong",
    0x21: "busyRepeatRequest", 0x22: "conditionsNotCorrect", 0x24: "requestSequenceError",
    0x31: "requestOutOfRange", 0x33: "securityAccessDenied", 0x35: "invalidKey",
    0x36: "exceededNumberOfAttempts", 0x37: "requiredTimeDelayNotExpired",
    0x70: "uploadDownloadNotAccepted", 0x71: "transferDataSuspended",
    0x72: "generalProgrammingFailure", 0x73: "wrongBlockSequenceCounter",
    0x78: "requestCorrectlyReceived-ResponsePending",
    0x7F: "serviceNotSupportedInActiveSession",
}


def security_key(seed: int) -> int:
    """Demonstration seed/key transform shared with the firmware. NOT cryptographic."""
    k = (seed ^ 0x5A3CC3A5) & 0xFFFFFFFF
    k = ((k << 7) | (k >> 25)) & 0xFFFFFFFF
    return (k + 0x13579BDF) & 0xFFFFFFFF


def crc32(data: bytes) -> int:
    """CRC-32 (IEEE 802.3) as used by RequestTransferExit (same as zlib.crc32)."""
    return zlib.crc32(data) & 0xFFFFFFFF


def make_test_image(size: int, seed: int = 1) -> bytes:
    """Deterministic pseudo-random test image (not a real firmware binary)."""
    import random

    return random.Random(seed).randbytes(size)


@dataclass
class UdsReply:
    data: bytes          # final response (b"" if none arrived / suppressed)
    pending: int         # number of 0x78 responses before it
    elapsed_s: float     # host time from request to final response (or timeout)

    @property
    def positive(self) -> bool:
        return bool(self.data) and self.data[0] != 0x7F

    @property
    def nrc(self) -> int | None:
        if len(self.data) >= 3 and self.data[0] == 0x7F:
            return self.data[2]
        return None

    def code(self) -> str:
        """'pos', 'none' or the NRC as '0x22' (for limit checks)."""
        if not self.data:
            return "none"
        return f"0x{self.nrc:02X}" if self.nrc is not None else "pos"


@dataclass
class DownloadResult:
    size: int
    erase_s: float
    erase_pending: int
    transfer_s: float          # RequestDownload .. RequestTransferExit response
    blocks: int
    block_len: int
    crc_sent: int
    exit_reply: UdsReply
    t_dut_transfer_s: float | None = None
    extra: dict = field(default_factory=dict)

    @property
    def throughput_kib_s(self) -> float:
        return self.size / 1024.0 / self.transfer_s if self.transfer_s > 0 else float("nan")


class UdsTester:
    """One physical-addressing UDS tester on a SocketCAN interface."""

    def __init__(self, channel: str, serial_len: int = 12, blocksize: int = 0, stmin: int = 0,
                 p2_timeout: float = 0.5, p2_star_timeout: float = 6.0,
                 interface: str = "socketcan") -> None:
        import can
        import isotp
        import udsoncan
        from udsoncan.client import Client
        from udsoncan.connections import PythonIsoTpConnection

        self._bus = can.Bus(interface=interface, channel=channel)
        self._notifier = can.Notifier(self._bus, [])
        addr = isotp.Address(isotp.AddressingMode.Normal_11bits, txid=REQ_ID, rxid=RSP_ID)
        self.stack = isotp.NotifierBasedCanStack(
            self._bus, self._notifier, address=addr,
            params={
                "tx_padding": 0xCC,       # pad every frame to 8 bytes, like the server
                "blocking_send": True,
                "blocksize": blocksize,    # our flow control when the server segments
                "stmin": stmin,
                "rx_flowcontrol_timeout": 1000,
                "rx_consecutive_frame_timeout": 1000,
            })
        self.conn = PythonIsoTpConnection(self.stack)
        self.p2_timeout = p2_timeout
        self.p2_star_timeout = p2_star_timeout
        # (host time, request hex, final response hex, 0x78 count, elapsed ms);
        # long payloads are cut to their first 16 bytes
        self.trace: list[tuple[float, str, str, int, float]] = []

        cfg = dict(udsoncan.configs.default_client_config)
        cfg["security_algo"] = lambda level, seed, params: security_key(
            int.from_bytes(seed, "big")).to_bytes(4, "big")
        # native_sim + host scheduling: do not adopt the server's 50 ms P2 as
        # the client timeout; the measured response times are reported instead.
        cfg["use_server_timing"] = False
        cfg["p2_timeout"] = p2_timeout
        cfg["p2_star_timeout"] = p2_star_timeout
        cfg["request_timeout"] = 30.0
        cfg["data_identifiers"] = {
            DID_ACTIVE_SESSION: "B",
            DID_SERIAL: udsoncan.AsciiCodec(serial_len),
            DID_SW_VERSION: udsoncan.AsciiCodec(5),
            DID_SLOT2_STATUS: ">BII",
            DID_MOTOR_SPEED: ">h",
            DID_BUS_VOLTAGE: ">H",
            DID_BUS_CURRENT: ">h",
            DID_FAULT_FLAGS: ">BH",
            DID_CAL_I_MAX: ">H",
        }
        self.client = Client(self.conn, config=cfg)
        self.client.open()

    # -- raw requests -------------------------------------------------------
    def request(self, payload: bytes, timeout: float | None = None) -> UdsReply:
        """Send raw service bytes; wait for the final response.

        A suppressed positive response shows up as an empty reply after the
        P2 timeout.
        """
        self.conn.empty_rxqueue()
        t0 = time.perf_counter()
        self.conn.send(bytes(payload))
        pending = 0
        wait = timeout if timeout is not None else self.p2_timeout
        while True:
            data = self.conn.wait_frame(timeout=wait, exception=False)
            if data is None:
                return self._log(payload, UdsReply(b"", pending, time.perf_counter() - t0))
            if len(data) == 3 and data[0] == 0x7F and data[2] == 0x78:
                pending += 1
                wait = self.p2_star_timeout
                continue
            return self._log(payload, UdsReply(bytes(data), pending, time.perf_counter() - t0))

    def _log(self, payload: bytes, reply: UdsReply) -> UdsReply:
        def cut(b: bytes) -> str:
            return b[:16].hex(" ") + (f" .. ({len(b)} bytes)" if len(b) > 16 else "")

        self.trace.append((time.time(), cut(bytes(payload)), cut(reply.data) or "-",
                           reply.pending, round(reply.elapsed_s * 1000.0, 2)))
        return reply

    def trace_text(self) -> str:
        lines = ["# time_utc_s  request -> final response  [0x78 count, host ms]"]
        for t, req, rsp, pend, ms in self.trace:
            lines.append(f"{t:.3f}  {req} -> {rsp}  [{pend}, {ms} ms]")
        return "\n".join(lines) + "\n"

    # -- typed helpers ------------------------------------------------------
    def session(self, s: int) -> UdsReply:
        return self.request(bytes([0x10, s]))

    def unlock(self) -> None:
        self.client.unlock_security_access(1)

    def read_dids(self, *dids: int) -> dict:
        vals = self.client.read_data_by_identifier(list(dids)).service_data.values
        # struct codecs decode to tuples; single-field DIDs become plain values
        return {k: (v[0] if isinstance(v, tuple) and len(v) == 1 else v) for k, v in vals.items()}

    def slot2_status(self) -> tuple[int, int, int]:
        return tuple(self.read_dids(DID_SLOT2_STATUS)[DID_SLOT2_STATUS])  # type: ignore

    def erase(self, addr: int, size: int) -> UdsReply:
        rec = bytes([0x44]) + addr.to_bytes(4, "big") + size.to_bytes(4, "big")
        return self.request(bytes([0x31, 0x01, 0xFF, 0x00]) + rec)

    def request_download(self, addr: int, size: int) -> UdsReply:
        return self.request(bytes([0x34, 0x00, 0x44]) + addr.to_bytes(4, "big")
                            + size.to_bytes(4, "big"))

    def transfer(self, bsc: int, data: bytes) -> UdsReply:
        return self.request(bytes([0x36, bsc & 0xFF]) + data)

    def transfer_exit(self, crc: int) -> UdsReply:
        return self.request(bytes([0x37]) + crc.to_bytes(4, "big"),
                            timeout=self.p2_star_timeout)

    def download(self, addr: int, image: bytes, crc: int | None = None,
                 block_len: int | None = None, dut_clock=None) -> DownloadResult:
        """Erase, RequestDownload, TransferData..., RequestTransferExit.

        Must be in the programming session and unlocked. ``crc`` defaults
        to the CRC of ``image`` (pass another value to send a wrong one).
        ``dut_clock`` is an optional callable returning the DUT's clock [s].
        """
        size = len(image)
        t0 = time.perf_counter()
        er = self.erase(addr, size)
        erase_s = time.perf_counter() - t0
        if not er.positive:
            raise RuntimeError(f"erase failed: {er.data.hex()}")
        d0 = dut_clock() if dut_clock else None
        t1 = time.perf_counter()
        rd = self.request_download(addr, size)
        if not rd.positive:
            raise RuntimeError(f"RequestDownload failed: {rd.data.hex()}")
        lfi = rd.data[1] >> 4
        max_len = int.from_bytes(rd.data[2:2 + lfi], "big")
        blk = min(block_len or (max_len - 2), max_len - 2)
        bsc = 0
        blocks = 0
        for off in range(0, size, blk):
            bsc = (bsc + 1) & 0xFF
            r = self.transfer(bsc, image[off:off + blk])
            if not r.positive or r.data[1] != bsc:
                raise RuntimeError(f"TransferData {blocks + 1} failed: "
                                   f"{r.data.hex() or 'no response within P2'}")
            blocks += 1
        crc_sent = crc32(image) if crc is None else crc
        ex = self.transfer_exit(crc_sent)
        transfer_s = time.perf_counter() - t1
        d1 = dut_clock() if dut_clock else None
        return DownloadResult(size=size, erase_s=erase_s, erase_pending=er.pending,
                              transfer_s=transfer_s, blocks=blocks, block_len=blk,
                              crc_sent=crc_sent, exit_reply=ex,
                              t_dut_transfer_s=(d1 - d0) if d0 is not None else None)

    def close(self) -> None:
        try:
            self.client.close()
        finally:
            self._notifier.stop()
            self._bus.shutdown()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
