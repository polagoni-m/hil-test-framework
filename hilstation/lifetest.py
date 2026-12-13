"""Time-compressed simulated life test with a synthetic wear model.

See config/lifetest.yaml for the model. The station, firmware and limits are
the real ones; the wear model and its parameters are invented and the
resulting failure times are synthetic.
"""

from __future__ import annotations

import csv
import json
import math
import statistics
import zlib
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml

from .limits import LimitSet
from .station import Station, StationConfig
from .variation import draw_units, load_variation


@dataclass
class LifeUnit:
    serial: str
    plant0: dict
    tau_h: float
    inspections: list[dict] = field(default_factory=list)
    failed_interval: tuple[float, float] | None = None
    censored_at: float | None = None


def aged_params(plant0: dict, hours: float, tau_h: float, wear: dict) -> dict:
    x = (hours / tau_h) ** float(wear["k"])
    p = dict(plant0)
    p["tc"] = plant0["tc"] * (1.0 + float(wear["growth"]) * x)
    p["b"] = plant0["b"] * (1.0 + float(wear["growth"]) * x)
    p["r_motor"] = plant0["r_motor"] * (1.0 + float(wear["r_growth"]) * x)
    return p


def functional_check(station_cfg: StationConfig, params: dict, limits: LimitSet,
                     names: list[str], seed: int) -> dict:
    """Power the unit, run 120 rpm with and without the test load, judge."""
    out: dict = {}
    with Station(station_cfg, unit_params=params, noise_seed=seed) as st:
        st.power_on()
        dut = st.dut
        dut.set_speed(120.0)
        st.wait(0.6)
        out["no_load_current_120rpm"] = statistics.fmean(
            st.dmm.measure_dc_current() for _ in range(5))
        st.set_load(0.004)
        st.wait(0.4)
        out["speed_under_load_dyno"] = statistics.fmean(
            st.dyno.measure_speed_rpm() for _ in range(5))
        out["load_current_120rpm"] = statistics.fmean(
            st.dmm.measure_dc_current() for _ in range(5))
        dut.stop()
        st.set_load(0.0)
    verdicts = {n: limits[n].check(out[n]).value for n in names}
    out["pass"] = all(v == "PASS" for v in verdicts.values())
    out["failed"] = [n for n, v in verdicts.items() if v == "FAIL"]
    return out


def _test_unit(u: LifeUnit, *, station_path: str, limits_path: str, names: list[str],
               dt: float, t_end: float, wear: dict) -> LifeUnit:
    """Inspect one unit every dt hours until it fails or the test ends."""
    station_cfg = StationConfig.load(station_path, overrides={"can_interface": ""})
    limits = LimitSet.load(limits_path)
    prev = 0.0
    k = 1
    while k * dt <= t_end + 1e-9:
        t = k * dt
        res = functional_check(station_cfg, aged_params(u.plant0, t, u.tau_h, wear), limits,
                               names, seed=zlib.crc32(f"{u.serial}/{k}".encode()))
        u.inspections.append({"hours": t, **{n: res[n] for n in names}, "pass": res["pass"],
                              "failed": ";".join(res["failed"])})
        if not res["pass"]:
            u.failed_interval = (prev, t)
            return u
        prev = t
        k += 1
    u.censored_at = t_end
    return u


def run_life_test(cfg_path: Path, variation_path: Path, station_path: Path, limits_path: Path,
                  out_dir: Path, workers: int = 4, progress=print) -> list[LifeUnit]:
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    var = load_variation(variation_path)
    var = {**var, "defects": []}  # life-test units passed EOL: no gross defects
    base = draw_units(var, n=int(cfg["units"]), seed=int(cfg["seed"]), lot="LT")
    rng = np.random.default_rng(int(cfg["seed"]) + 1)
    wear = cfg["wear"]
    units = [
        LifeUnit(u.serial, u.plant,
                 float(wear["tau_median_h"] * math.exp(wear["tau_sigma_ln"] *
                                                         rng.standard_normal())))
        for u in base
    ]
    names = list(cfg["functional_check"])
    dt = float(cfg["inspection_interval_h"])
    t_end = float(cfg["end_of_test_h"])

    # one process per station: PyVISA resource managers are not shared across threads
    args = dict(station_path=str(station_path), limits_path=str(limits_path), names=names,
                dt=dt, t_end=t_end, wear=wear)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_test_unit, u, **args) for u in units]
        units = []
        for fut in futures:
            u = fut.result()
            units.append(u)
            progress(f"{u.serial}: tau {u.tau_h:.0f} h -> "
                     + (f"failed in ({u.failed_interval[0]:.0f}, {u.failed_interval[1]:.0f}] h"
                        if u.failed_interval else f"survived {t_end:.0f} h"))

    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "inspections.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["serial", "tau_h", "hours", *names, "pass", "failed"])
        w.writeheader()
        for u in units:
            for ins in u.inspections:
                w.writerow({"serial": u.serial, "tau_h": round(u.tau_h, 1), **ins})
    (out_dir / "life_data.json").write_text(json.dumps({
        "synthetic": True,
        "note": "Synthetic wear model (config/lifetest.yaml); pass/fail from the real firmware "
                "on native_sim at each inspection. Not measured data.",
        "inspection_interval_h": dt, "end_of_test_h": t_end,
        "units": [{"serial": u.serial, "tau_h": round(u.tau_h, 1),
                   "failed_interval_h": u.failed_interval, "censored_at_h": u.censored_at}
                  for u in units],
    }, indent=1), encoding="utf-8")
    return units
