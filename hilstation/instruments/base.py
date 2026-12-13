"""SCPI instrument base class on top of PyVISA.

Drivers talk to an instrument only through ``write``/``query``. After every
setting command they read the SCPI error queue (``SYST:ERR?``) so that a
rejected command (bad syntax, value out of range) raises immediately
instead of silently leaving the instrument in the wrong state, which is
the usual cause of "the test passed but the supply was never at 12 V".
"""

from __future__ import annotations

import logging
import re
from typing import Callable

log = logging.getLogger(__name__)

_ERR_RE = re.compile(r"^\s*([+-]?\d+)\s*,\s*\"?(.*?)\"?\s*$")


class InstrumentError(RuntimeError):
    """The instrument reported an error or returned something unparsable."""


def parse_scpi_error(text: str) -> tuple[int, str]:
    """Parse a ``SYST:ERR?`` reply such as ``-222,"Data out of range"``."""
    m = _ERR_RE.match(text)
    if not m:
        raise InstrumentError(f"unparsable SYST:ERR? reply: {text!r}")
    return int(m.group(1)), m.group(2)


def parse_float(text: str) -> float:
    try:
        return float(text.strip())
    except ValueError as exc:
        raise InstrumentError(f"expected a number, got {text!r}") from exc


class ScpiInstrument:
    """Base for SCPI drivers.

    ``resource`` is an open PyVISA resource (real or pyvisa-sim).
    ``pre_measure`` is an optional hook called before every measurement
    query; the simulated bench uses it to load the current plant value into
    the simulated instrument. It is ``None`` on a real bench.
    """

    #: substring expected in *IDN? (checked by verify_identity)
    idn_contains: str = ""

    def __init__(self, resource, name: str = "", check_errors: bool = True,
                 timeout_ms: int = 2000):
        self._res = resource
        self.name = name or type(self).__name__
        self.check_errors = check_errors
        self.pre_measure: Callable[[str], None] | None = None
        self.transcript: list[tuple[str, str]] = []
        try:
            self._res.timeout = timeout_ms
        except AttributeError:
            pass

    # -- raw I/O ---------------------------------------------------------
    def write(self, cmd: str) -> None:
        self.transcript.append((">", cmd))
        self._res.write(cmd)
        if self.check_errors:
            self.raise_on_error(cmd)

    def query(self, cmd: str) -> str:
        self.transcript.append((">", cmd))
        reply = self._res.query(cmd).strip()
        self.transcript.append(("<", reply))
        if reply == "" or reply == "ERROR":
            raise InstrumentError(f"{self.name}: no valid reply to {cmd!r}")
        return reply

    def query_float(self, cmd: str) -> float:
        return parse_float(self.query(cmd))

    def measure(self, quantity: str, cmd: str) -> float:
        """Run the pre-measure hook for ``quantity`` and return ``cmd``'s value."""
        if self.pre_measure is not None:
            self.pre_measure(quantity)
        return self.query_float(cmd)

    def sim_inject(self, cmd: str) -> None:
        """Write a SIM: backdoor command (simulated instruments only).

        Kept out of the transcript so it shows only the SCPI traffic a real
        instrument would see.
        """
        if not cmd.startswith("SIM:"):
            raise ValueError("sim_inject only sends SIM: commands")
        self._res.write(cmd)
        if self.check_errors:
            self.raise_on_error(cmd)

    # -- IEEE 488.2 / SCPI common ----------------------------------------
    def idn(self) -> str:
        return self.query("*IDN?")

    def verify_identity(self) -> str:
        ident = self.idn()
        if self.idn_contains and self.idn_contains not in ident:
            raise InstrumentError(
                f"{self.name}: *IDN? {ident!r} does not contain {self.idn_contains!r}"
            )
        return ident

    def reset(self) -> None:
        self._res.write("*RST")
        self._res.write("*CLS")
        self.drain_errors()

    def opc(self) -> bool:
        return self.query("*OPC?") == "1"

    def read_error(self) -> tuple[int, str]:
        return parse_scpi_error(self._res.query("SYST:ERR?"))

    def drain_errors(self, limit: int = 20) -> list[tuple[int, str]]:
        errs = []
        for _ in range(limit):
            code, msg = self.read_error()
            if code == 0:
                break
            errs.append((code, msg))
        return errs

    def raise_on_error(self, context: str) -> None:
        errs = self.drain_errors()
        if errs:
            raise InstrumentError(f"{self.name}: {context!r} -> {errs}")

    def close(self) -> None:
        try:
            self._res.close()
        except Exception:  # noqa: BLE001 - best effort on shutdown
            log.debug("close failed for %s", self.name, exc_info=True)
