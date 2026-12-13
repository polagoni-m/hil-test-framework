"""Byte-stream transports to the DUT console.

``ProcessTransport`` runs the native_sim firmware image with its UART on
stdin/stdout. ``SerialTransport`` opens a serial port (or any pyserial URL,
e.g. ``loop://`` in tests) for a physical board. Both feed a common
buffer that the shell client searches.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time


class TransportClosed(RuntimeError):
    pass


class StreamTransport:
    """Thread-safe receive buffer with a read cursor."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._closed = False

    # producer side
    def _feed(self, data: bytes) -> None:
        with self._cond:
            self._buf.extend(data)
            self._cond.notify_all()

    def _mark_closed(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    # consumer side
    @property
    def position(self) -> int:
        with self._cond:
            return len(self._buf)

    def text(self, start: int = 0, end: int | None = None) -> str:
        with self._cond:
            return bytes(self._buf[start:end]).decode("utf-8", errors="replace")

    def wait_for(self, pattern: str | re.Pattern, start: int, timeout: float) -> re.Match:
        """Block until ``pattern`` matches the text received since ``start``."""
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                text = bytes(self._buf[start:]).decode("utf-8", errors="replace")
                m = rx.search(text)
                if m:
                    return m
                if self._closed:
                    raise TransportClosed(f"DUT console closed while waiting for {rx.pattern!r}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"timeout waiting for {rx.pattern!r}; tail: {text[-300:]!r}"
                    )
                self._cond.wait(min(remaining, 0.05))

    def write(self, data: bytes) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError


class ProcessTransport(StreamTransport):
    """Runs a native_sim executable; its UART is on stdin/stdout."""

    def __init__(self, argv: list[str], cwd: str | None = None) -> None:
        super().__init__()
        self.argv = list(argv)
        self.proc = subprocess.Popen(
            self.argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            cwd=cwd,
        )
        self._reader = threading.Thread(target=self._read_loop, name="dut-console", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        fd = self.proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            self._feed(chunk)
        self._mark_closed()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def write(self, data: bytes) -> None:
        if not self.alive:
            raise TransportClosed(f"DUT process exited with {self.proc.returncode}")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2.0)
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
        self._reader.join(timeout=1.0)


class SerialTransport(StreamTransport):
    """Serial console of a physical board (115200 8N1 by default)."""

    def __init__(self, url: str, baudrate: int = 115200) -> None:
        super().__init__()
        import serial  # pyserial

        self.port = serial.serial_for_url(url, baudrate=baudrate, timeout=0.05)
        self._stop = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, name="dut-serial", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self.port.read(4096)
            except Exception:  # noqa: BLE001 - port went away
                break
            if chunk:
                self._feed(chunk)
        self._mark_closed()

    def write(self, data: bytes) -> None:
        self.port.write(data)
        self.port.flush()

    def close(self) -> None:
        self._stop.set()
        self._reader.join(timeout=1.0)
        self.port.close()
