"""In-memory run record: measurements, steps, verdicts, run IDs."""

from __future__ import annotations

import datetime as _dt
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .limits import Limit, LimitSet, Verdict


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def make_run_id(station_id: str, when: _dt.datetime | None = None) -> str:
    """Globally unique, sortable run id: <station>-<UTC timestamp>-<random>."""
    when = when or _dt.datetime.now(_dt.timezone.utc)
    station = re.sub(r"[^A-Za-z0-9]+", "", station_id) or "STATION"
    return f"{station}-{when:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"


SERIAL_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{3,31}$")


def validate_serial(serial: str) -> str:
    if not SERIAL_RE.match(serial):
        raise ValueError(
            f"serial {serial!r} must be 4-32 chars of A-Z, 0-9 and '-', starting alphanumeric"
        )
    return serial


@dataclass
class Measurement:
    step: str
    name: str
    value: Any
    units: str
    lo: float | None
    hi: float | None
    expected: str | None
    verdict: str
    critical: bool
    attempt: int
    final: bool
    t_utc: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class StepRecord:
    name: str
    seq: int
    outcome: str = "NOT RUN"  # PASS / FAIL / ERROR / SKIPPED
    duration_s: float = 0.0
    message: str = ""


@dataclass
class RunRecord:
    run_id: str
    serial: str
    station_id: str
    limits: LimitSet
    batch_id: str | None = None
    unit_params: dict | None = None
    started_utc: str = field(default_factory=utc_now)
    finished_utc: str | None = None
    duration_s: float = 0.0
    fw_version: str | None = None
    measurements: list[Measurement] = field(default_factory=list)
    steps: dict[str, StepRecord] = field(default_factory=dict)
    abort_reason: str | None = None
    attachments: dict[str, str] = field(default_factory=dict)  # name -> relative path
    info: dict[str, Any] = field(default_factory=dict)
    on_measurement: Callable[[Measurement], None] | None = None

    # -- recording ---------------------------------------------------------
    def record(self, step: str, limit: Limit, value: Any, attempt: int, final: bool) -> Measurement:
        verdict = limit.check(value)
        if isinstance(value, float):
            value = float(value)
        m = Measurement(
            step=step, name=limit.name, value=value, units=limit.units, lo=limit.lo,
            hi=limit.hi, expected=limit.expected, verdict=verdict.value,
            critical=limit.critical, attempt=attempt, final=final, t_utc=utc_now(),
        )
        self.measurements.append(m)
        if self.on_measurement is not None:
            self.on_measurement(m)
        return m

    def final_measurements(self) -> list[Measurement]:
        return [m for m in self.measurements if m.final]

    def first_failure(self) -> str | None:
        for m in self.final_measurements():
            if m.verdict == Verdict.FAIL.value:
                return m.name
        for s in sorted(self.steps.values(), key=lambda s: s.seq):
            if s.outcome == "ERROR":
                return f"error:{s.name}"
        return None

    def result(self) -> str:
        """PASS only if every step passed and every final measurement passed."""
        if any(m.verdict == "FAIL" for m in self.final_measurements()):
            return "FAIL"
        outcomes = [s.outcome for s in self.steps.values()]
        if any(o == "ERROR" for o in outcomes):
            return "ERROR"
        if self.abort_reason or any(o in ("SKIPPED", "NOT RUN", "FAIL") for o in outcomes):
            return "INCOMPLETE" if not any(o == "FAIL" for o in outcomes) else "FAIL"
        if not outcomes:
            return "INCOMPLETE"
        return "PASS"
