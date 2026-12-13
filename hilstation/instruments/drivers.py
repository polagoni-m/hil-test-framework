"""Drivers for the station's bench instruments.

Each driver exposes engineering-unit methods and hides the SCPI strings.
Swapping a simulated instrument for a real one means changing the VISA
resource string in the station config (and, for a different SCPI dialect,
subclassing the driver and overriding the command strings).
"""

from __future__ import annotations

from .base import InstrumentError, ScpiInstrument


class PowerSupply(ScpiInstrument):
    """Single-output programmable DC supply."""

    idn_contains = "PSU"
    v_max = 30.0
    i_max = 3.0

    def set_voltage(self, volts: float) -> None:
        if not 0.0 <= volts <= self.v_max:
            raise ValueError(f"voltage {volts} V outside 0..{self.v_max} V")
        self.write(f"VOLT {volts:.4f}")

    def get_voltage_setpoint(self) -> float:
        return self.query_float("VOLT?")

    def set_current_limit(self, amps: float) -> None:
        if not 0.0 <= amps <= self.i_max:
            raise ValueError(f"current limit {amps} A outside 0..{self.i_max} A")
        self.write(f"CURR {amps:.4f}")

    def get_current_limit(self) -> float:
        return self.query_float("CURR?")

    def output(self, on: bool) -> None:
        self.write(f"OUTP {1 if on else 0}")

    def output_enabled(self) -> bool:
        return self.query("OUTP?").strip() in ("1", "ON")

    def measure_voltage(self) -> float:
        return self.measure("psu.voltage", "MEAS:VOLT?")

    def measure_current(self) -> float:
        return self.measure("psu.current", "MEAS:CURR?")


class Multimeter(ScpiInstrument):
    """Digital multimeter (DC volts / DC amps)."""

    idn_contains = "DMM"

    def configure(self, function: str) -> None:
        if function not in ("VOLT:DC", "CURR:DC"):
            raise ValueError(f"unsupported function {function}")
        self.write(f"FUNC {function}")

    def function(self) -> str:
        return self.query("FUNC?").strip().strip('"')

    def measure_dc_voltage(self) -> float:
        if self.function() != "VOLT:DC":
            self.configure("VOLT:DC")
        return self.measure("dmm.dc_voltage", "MEAS:VOLT:DC?")

    def measure_dc_current(self) -> float:
        if self.function() != "CURR:DC":
            self.configure("CURR:DC")
        return self.measure("dmm.dc_current", "MEAS:CURR:DC?")


class Dynamometer(ScpiInstrument):
    """Brake / dynamometer controller on the motor's output shaft."""

    idn_contains = "DYNO"
    torque_max = 0.05  # N m (motor-shaft referred)

    def set_load_torque(self, nm: float) -> None:
        if not 0.0 <= nm <= self.torque_max:
            raise ValueError(f"torque {nm} N m outside 0..{self.torque_max}")
        self.write(f"LOAD:TORQ {nm:.6f}")

    def load_torque(self) -> float:
        return self.query_float("LOAD:TORQ?")

    def lock(self, locked: bool) -> None:
        self.write(f"LOAD:LOCK {1 if locked else 0}")

    def locked(self) -> bool:
        return self.query("LOAD:LOCK?").strip() in ("1", "ON")

    def measure_speed_rpm(self) -> float:
        return self.measure("dyno.speed", "MEAS:SPEED?")


DRIVERS = {
    "psu": PowerSupply,
    "dmm": Multimeter,
    "dyno": Dynamometer,
}

__all__ = ["PowerSupply", "Multimeter", "Dynamometer", "DRIVERS", "InstrumentError"]
