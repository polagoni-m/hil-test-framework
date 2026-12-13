"""Instrument abstraction layer (SCPI over PyVISA)."""

from __future__ import annotations

from pathlib import Path

from .base import InstrumentError, ScpiInstrument, parse_scpi_error
from .drivers import DRIVERS, Dynamometer, Multimeter, PowerSupply

SIM_YAML = Path(__file__).resolve().parent.parent / "sim" / "instruments.yaml"


def open_resource_manager(backend: str = "sim", sim_yaml: str | Path | None = None):
    """Return a PyVISA ResourceManager.

    backend "sim": pyvisa-sim with the station's YAML instrument definitions.
    backend "py": the pure-Python pyvisa-py backend (real LAN/USB/serial).
    backend "ivi": the system VISA library (NI-VISA, Keysight IO Libraries).
    """
    import pyvisa

    if backend == "sim":
        return pyvisa.ResourceManager(f"{Path(sim_yaml or SIM_YAML)}@sim")
    if backend == "py":
        return pyvisa.ResourceManager("@py")
    if backend == "ivi":
        return pyvisa.ResourceManager()
    raise ValueError(f"unknown VISA backend {backend!r}")


def open_instrument(rm, kind: str, resource: str, name: str | None = None, **kw):
    """Open ``resource`` with the driver class registered for ``kind``."""
    cls = DRIVERS[kind]
    res = rm.open_resource(resource, read_termination="\n", write_termination="\n")
    return cls(res, name=name or kind, **kw)


__all__ = [
    "InstrumentError",
    "ScpiInstrument",
    "parse_scpi_error",
    "PowerSupply",
    "Multimeter",
    "Dynamometer",
    "DRIVERS",
    "open_resource_manager",
    "open_instrument",
    "SIM_YAML",
]
