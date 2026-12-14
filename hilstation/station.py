"""Test station: instruments + DUT + (in simulation) the bench wiring.

The station config (YAML) names every instrument by VISA resource string.
With ``visa_backend: sim`` the resources resolve to pyvisa-sim devices and
a :class:`~hilstation.sim.bench.SimulatedBench` couples them to the
firmware running on native_sim. A physical bench would use
``visa_backend: py`` (or ``ivi``), real resource strings, ``bench: none``
and a serial DUT console; the test sequence does not change.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .dut.canlink import CanLink, socketcan_available
from .dut.motor_dut import MotorControllerDut
from .dut.transport import SerialTransport
from .instruments import open_instrument, open_resource_manager
from .sim.bench import Noise, SimulatedBench

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class StationConfig:
    station_id: str
    visa_backend: str
    sim_yaml: str | None
    instruments: dict[str, str]
    dut_kind: str
    dut_exe: str | None
    dut_serial_url: str | None
    can_interface: str | None
    can_node: int
    bench: str
    noise: dict[str, Noise] = field(default_factory=dict)
    supply_v: float = 12.0
    supply_i_limit: float = 3.0

    @classmethod
    def load(cls, path: str | Path, overrides: dict | None = None) -> "StationConfig":
        with open(path, encoding="utf-8") as fh:
            d = yaml.safe_load(fh)
        st = d["station"]
        dut = d["dut"]
        bench = d.get("bench", {}) or {}
        supply = d.get("supply", {}) or {}

        def resolve(p):
            """Expand $VARS; relative paths are relative to the repository root."""
            if p is None:
                return None
            q = Path(os.path.expandvars(str(p)))
            return str(q if q.is_absolute() else REPO_ROOT / q)

        cfg = cls(
            station_id=str(st["id"]),
            visa_backend=str(st.get("visa_backend", "sim")),
            sim_yaml=resolve(st.get("sim_yaml")),
            instruments={k: str(v["resource"]) for k, v in d["instruments"].items()},
            dut_kind=str(dut.get("kind", "native_sim")),
            dut_exe=resolve(dut.get("exe")),
            dut_serial_url=dut.get("serial_url"),
            can_interface=dut.get("can_interface"),
            can_node=int(dut.get("node_id", 1)),
            bench=str(bench.get("kind", "simulated")),
            noise={k: Noise(**v) for k, v in (bench.get("noise") or {}).items()},
            supply_v=float(supply.get("nominal_v", 12.0)),
            supply_i_limit=float(supply.get("current_limit_a", 3.0)),
        )
        for k, v in (overrides or {}).items():
            if v is not None:
                setattr(cfg, k, v)
        return cfg


class Station:
    def __init__(self, cfg: StationConfig, unit_params: dict | None = None,
                 noise_seed: int | None = None, dut_args: list[str] | None = None) -> None:
        self.cfg = cfg
        self.dut_args = list(dut_args or [])
        self.unit_params = unit_params or {}
        self.noise_seed = noise_seed
        self.rm = None
        self.psu = self.dmm = self.dyno = None
        self.bench: SimulatedBench | None = None
        self._dut: MotorControllerDut | None = None
        self._can: CanLink | None = None
        self.identities: dict[str, str] = {}

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> "Station":
        self.rm = open_resource_manager(self.cfg.visa_backend, self.cfg.sim_yaml)
        insts = {}
        for kind, resource in self.cfg.instruments.items():
            inst = open_instrument(self.rm, kind, resource)
            self.identities[kind] = inst.verify_identity()
            inst.reset()
            insts[kind] = inst
        self.psu, self.dmm, self.dyno = insts["psu"], insts["dmm"], insts["dyno"]
        if self.cfg.bench == "simulated":
            if self.cfg.dut_kind != "native_sim":
                raise ValueError("the simulated bench needs a native_sim DUT")
            if not self.cfg.dut_exe or not Path(self.cfg.dut_exe).exists():
                raise FileNotFoundError(
                    f"DUT image {self.cfg.dut_exe} not found (run firmware/build_dut.sh)"
                )
            self.bench = SimulatedBench(insts, self.cfg.dut_exe, self.cfg.can_interface,
                                        self.unit_params, self.cfg.noise, self.noise_seed,
                                        dut_args=self.dut_args)
        return self

    def close(self) -> None:
        try:
            if self.psu is not None:
                self.power_off()
        finally:
            if self._can is not None:
                self._can.close()
                self._can = None
            if self.bench is not None:
                self.bench.close()
            for inst in (self.psu, self.dmm, self.dyno):
                if inst is not None:
                    inst.close()
            if self.rm is not None:
                self.rm.close()

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    # -- DUT ---------------------------------------------------------------
    @property
    def dut(self) -> MotorControllerDut:
        if self._dut is None:
            raise RuntimeError("DUT is not powered (call power_on first)")
        return self._dut

    @property
    def powered(self) -> bool:
        return self._dut is not None

    def power_on(self, volts: float | None = None, boot_timeout: float = 10.0):
        volts = self.cfg.supply_v if volts is None else volts
        self.psu.set_current_limit(self.cfg.supply_i_limit)
        self.psu.set_voltage(volts)
        self.dyno.lock(False)
        self.dyno.set_load_torque(0.0)
        self.psu.output(True)
        if self.bench is not None:
            self._dut = self.bench.on_supply_output(True, volts)
        elif self.cfg.dut_kind == "serial":
            self._dut = MotorControllerDut(SerialTransport(self.cfg.dut_serial_url),
                                           has_fixture=False, prompt="uart:~$ ")
        else:
            raise ValueError(f"unsupported DUT kind {self.cfg.dut_kind!r} without a sim bench")
        return self._dut.wait_boot(boot_timeout)

    def power_off(self) -> None:
        self.psu.output(False)
        if self.bench is not None:
            self.bench.on_supply_output(False, 0.0)
        elif self._dut is not None:
            self._dut.close()
        self._dut = None

    # -- fixture actions (instrument + wiring) -----------------------------
    def set_supply(self, volts: float) -> None:
        self.psu.set_voltage(volts)
        if self.bench is not None:
            self.bench.on_supply_voltage(volts)

    def set_load(self, nm: float) -> None:
        self.dyno.set_load_torque(nm)
        if self.bench is not None:
            self.bench.on_load(nm)

    def lock_rotor(self, locked: bool) -> None:
        self.dyno.lock(locked)
        if self.bench is not None:
            self.bench.on_lock(locked)

    def wait(self, seconds: float) -> None:
        """Wait in the DUT's time base when it has one (native_sim)."""
        if self._dut is not None and self._dut.has_fixture:
            self._dut.wait_sim(seconds)
        else:
            import time

            time.sleep(seconds)

    # -- CAN ---------------------------------------------------------------
    def can_available(self) -> bool:
        return bool(self.cfg.can_interface) and socketcan_available(self.cfg.can_interface)

    @property
    def can(self) -> CanLink:
        if self._can is None:
            if not self.can_available():
                raise RuntimeError(f"CAN interface {self.cfg.can_interface!r} is not up")
            self._can = CanLink(self.cfg.can_interface, node_id=self.cfg.can_node)
        return self._can
