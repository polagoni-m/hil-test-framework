"""Simulated bench wiring between the pyvisa-sim instruments and the DUT.

On a physical station, cables do this job: the supply's output powers the
board, the meter is in series with the motor lead, the dynamometer is
coupled to the output shaft. Here the "cables" are code:

* supply output ON/OFF  -> start / stop the firmware process (power cycle)
* supply voltage        -> ``fixture vm`` (plant supply voltage)
* dyno torque / lock    -> ``fixture load`` / ``fixture lock``
* before each measurement query, the plant ground truth (``fixture truth``)
  plus the instrument's noise model is written into the simulated
  instrument with its SIM: backdoor command, then the driver reads it with
  the normal SCPI query.

The noise sigmas are assumptions chosen to look like ordinary bench
instruments; they are not taken from any datasheet.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

from ..dut.motor_dut import MotorControllerDut


@dataclass(frozen=True)
class Noise:
    sigma_abs: float = 0.0
    sigma_rel: float = 0.0

    def apply(self, rng: random.Random, value: float) -> float:
        sigma = self.sigma_abs + self.sigma_rel * abs(value)
        return value + (rng.gauss(0.0, sigma) if sigma > 0 else 0.0)


DEFAULT_NOISE = {
    "psu.voltage": Noise(0.002, 0.0002),
    "psu.current": Noise(0.0005, 0.0005),
    "dmm.dc_current": Noise(0.0001, 0.0002),
    "dmm.dc_voltage": Noise(0.00005, 0.00005),
    "dyno.speed": Noise(0.05, 0.0),
}


class SimulatedBench:
    def __init__(self, instruments: dict, dut_exe: str | Path, can_if: str | None,
                 unit_params: dict | None = None, noise: dict | None = None,
                 seed: int | None = None, dut_args: list[str] | None = None) -> None:
        self.inst = instruments
        self.dut_exe = str(dut_exe)
        self.can_if = can_if
        self.unit_params = dict(unit_params or {})
        self.dut_args = list(dut_args or [])
        self.noise = {**DEFAULT_NOISE, **(noise or {})}
        self.rng = random.Random(seed)
        self.dut: MotorControllerDut | None = None
        for inst in instruments.values():
            inst.pre_measure = self.pre_measure

    # -- wiring events ---------------------------------------------------
    def on_supply_output(self, on: bool, volts: float) -> MotorControllerDut | None:
        if on and self.dut is None:
            self.dut = MotorControllerDut.launch_native_sim(
                self.dut_exe, can_if=self.can_if, vm=volts, params=self.unit_params,
                extra_args=self.dut_args,
            )
        elif not on and self.dut is not None:
            self.dut.close()
            self.dut = None
        return self.dut

    def on_supply_voltage(self, volts: float) -> None:
        if self.dut is not None:
            self.dut.fixture_vm(volts)

    def on_load(self, nm: float) -> None:
        if self.dut is not None:
            self.dut.fixture_load(nm)

    def on_lock(self, locked: bool) -> None:
        if self.dut is not None:
            self.dut.fixture_lock(locked)

    # -- measurement injection -------------------------------------------
    def pre_measure(self, quantity: str) -> None:
        truth = self.dut.truth() if self.dut is not None else None
        if truth is None:
            raw = {"psu.voltage": 0.0, "psu.current": 0.0, "dmm.dc_current": 0.0,
                   "dmm.dc_voltage": 0.0, "dyno.speed": 0.0}[quantity]
        else:
            raw = {
                "psu.voltage": truth["vm"],
                "psu.current": truth["ibus"],
                "dmm.dc_current": truth["i"],
                "dmm.dc_voltage": truth["vterm"],
                "dyno.speed": truth["rpm"],
            }[quantity]
        value = self.noise[quantity].apply(self.rng, float(raw))
        cmd = {
            "psu.voltage": "SIM:MEAS:VOLT",
            "psu.current": "SIM:MEAS:CURR",
            "dmm.dc_current": "SIM:CURR:DC",
            "dmm.dc_voltage": "SIM:VOLT:DC",
            "dyno.speed": "SIM:SPEED",
        }[quantity]
        owner = self.inst[quantity.split(".")[0]]
        owner.sim_inject(f"{cmd} {value:.9f}")

    def close(self) -> None:
        if self.dut is not None:
            self.dut.close()
            self.dut = None
