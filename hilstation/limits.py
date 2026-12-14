"""Test limits: load a limits file and judge measurements against it.

A limits file is YAML::

    part: MC-DRV8871-G474
    revision: B
    title: End-of-line test   # optional report heading
    limits:
      supply_voltage:
        lo: 11.8
        hi: 12.2
        units: V
        critical: true      # abort the sequence if this fails
        retries: 0          # re-measure up to N more times before failing
        rationale: "..."    # where the numbers come from
      firmware_version:
        expected: "0.1.0"   # string comparison instead of lo/hi

Bounds are inclusive. A missing bound means "no limit on that side".
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml


class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


@dataclass(frozen=True)
class Limit:
    name: str
    lo: float | None = None
    hi: float | None = None
    units: str = ""
    expected: str | None = None
    critical: bool = False
    retries: int = 0
    rationale: str = ""
    spc: bool = True  # include in Cpk / SPC analysis (numeric limits only)

    def __post_init__(self) -> None:
        if self.expected is None and self.lo is None and self.hi is None:
            raise ValueError(f"limit {self.name!r} has neither lo/hi nor expected")
        if self.lo is not None and self.hi is not None and self.lo > self.hi:
            raise ValueError(f"limit {self.name!r}: lo {self.lo} > hi {self.hi}")
        if self.retries < 0:
            raise ValueError(f"limit {self.name!r}: retries must be >= 0")

    @property
    def numeric(self) -> bool:
        return self.expected is None

    def check(self, value: Any) -> Verdict:
        if self.expected is not None:
            return Verdict.PASS if str(value) == str(self.expected) else Verdict.FAIL
        if value is None or isinstance(value, bool):
            return Verdict.FAIL
        try:
            v = float(value)
        except (TypeError, ValueError):
            return Verdict.FAIL
        if math.isnan(v):
            return Verdict.FAIL
        if self.lo is not None and v < self.lo:
            return Verdict.FAIL
        if self.hi is not None and v > self.hi:
            return Verdict.FAIL
        return Verdict.PASS

    def describe(self) -> str:
        if self.expected is not None:
            return f"== {self.expected}"
        lo = "-inf" if self.lo is None else f"{self.lo:g}"
        hi = "+inf" if self.hi is None else f"{self.hi:g}"
        return f"[{lo}, {hi}] {self.units}".strip()


@dataclass
class LimitSet:
    part: str
    revision: str
    limits: dict[str, Limit] = field(default_factory=dict)
    source: str = ""
    title: str = ""  # report heading (default: end-of-line test report)

    @classmethod
    def from_dict(cls, data: dict, source: str = "") -> "LimitSet":
        if "limits" not in data or not isinstance(data["limits"], dict):
            raise ValueError("limits file needs a 'limits' mapping")
        limits = {}
        for name, spec in data["limits"].items():
            spec = dict(spec or {})
            unknown = set(spec) - {"lo", "hi", "units", "expected", "critical", "retries",
                                   "rationale", "spc"}
            if unknown:
                raise ValueError(f"limit {name!r}: unknown keys {sorted(unknown)}")
            exp = spec.get("expected")
            limits[name] = Limit(
                name=name,
                lo=None if spec.get("lo") is None else float(spec["lo"]),
                hi=None if spec.get("hi") is None else float(spec["hi"]),
                units=str(spec.get("units", "")),
                expected=None if exp is None else str(exp),
                critical=bool(spec.get("critical", False)),
                retries=int(spec.get("retries", 0)),
                rationale=str(spec.get("rationale", "")).strip(),
                spc=bool(spec.get("spc", exp is None)),
            )
        return cls(str(data.get("part", "")), str(data.get("revision", "")), limits, source,
                   str(data.get("title", "")))

    @classmethod
    def load(cls, path: str | Path) -> "LimitSet":
        with open(path, encoding="utf-8") as fh:
            return cls.from_dict(yaml.safe_load(fh), source=str(path))

    def __getitem__(self, name: str) -> Limit:
        try:
            return self.limits[name]
        except KeyError:
            raise KeyError(f"no limit named {name!r} in {self.source or 'limit set'}") from None

    def __contains__(self, name: str) -> bool:
        return name in self.limits

    def __iter__(self):
        return iter(self.limits.values())
