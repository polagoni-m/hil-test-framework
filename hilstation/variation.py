"""Draw simulated units: per-unit plant parameters and injected defects."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml

# fixture option names (eol_fixture.c) of the parameters that may vary
KNOWN_PARAMS = {"r_motor", "l", "ke", "j", "b", "tc", "i_trip", "isense_gain",
                "isense_offset", "vdiv_ratio", "adc_noise", "gear_ratio", "enc_cpr"}


@dataclass
class Unit:
    serial: str
    plant: dict
    defects: list[str] = field(default_factory=list)
    noise_seed: int = 0

    def to_json_dict(self) -> dict:
        return {"serial": self.serial, "plant": self.plant, "defects": self.defects,
                "noise_seed": self.noise_seed}


def load_variation(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    for name in cfg.get("parameters", {}):
        if name not in KNOWN_PARAMS:
            raise ValueError(f"unknown plant parameter {name!r}")
    for d in cfg.get("defects", []):
        for name in list((d.get("set") or {})) + list((d.get("scale") or {})):
            if name not in KNOWN_PARAMS:
                raise ValueError(f"defect {d['name']}: unknown parameter {name!r}")
        if not 0.0 <= float(d["probability"]) <= 1.0:
            raise ValueError(f"defect {d['name']}: probability outside 0..1")
    return cfg


def truncated_normal(rng: np.random.Generator, mean: float, sigma: float, k: float = 3.0) -> float:
    if sigma <= 0:
        return mean
    while True:
        z = rng.standard_normal()
        if abs(z) <= k:
            return mean + sigma * z


def draw_units(cfg: dict, n: int | None = None, seed: int | None = None,
               lot: str | None = None) -> list[Unit]:
    batch = cfg.get("batch", {})
    n = int(n if n is not None else batch.get("units", 100))
    seed = int(seed if seed is not None else batch.get("seed", 0))
    lot = str(lot if lot is not None else batch.get("lot", "L01"))
    rng = np.random.default_rng(seed)
    units = []
    for i in range(1, n + 1):
        plant: dict = {}
        for name, spec in cfg.get("parameters", {}).items():
            nom = float(spec["nominal"])
            sigma = float(spec.get("abs_sigma", 0.0)) + float(spec.get("rel_sigma", 0.0)) * abs(nom)
            plant[name] = truncated_normal(rng, nom, sigma)
        defects = []
        for d in cfg.get("defects", []):
            if rng.random() < float(d["probability"]):
                defects.append(d["name"])
                for k, v in (d.get("set") or {}).items():
                    plant[k] = v
                for k, f in (d.get("scale") or {}).items():
                    plant[k] = plant[k] * float(f)
        plant["seed"] = int(rng.integers(1, 2**31 - 1))
        plant = {k: (round(v, 9) if isinstance(v, float) else v) for k, v in plant.items()}
        units.append(Unit(f"MC{lot}-{i:04d}", plant, defects, int(rng.integers(1, 2**31 - 1))))
    return units
