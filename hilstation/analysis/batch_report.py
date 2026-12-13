"""Batch analysis: yield, failure Pareto, Cpk/Ppk, SPC charts, test time,
and (because the batch is simulated and the injected defects are known)
the end-of-line test's defect detection rate."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from ..db import ResultsDB  # noqa: E402
from ..limits import LimitSet  # noqa: E402
from ..report import write_summary_report  # noqa: E402
from .spc import capability, first_pass_yield, imr_chart, pareto  # noqa: E402

SPC_FOCUS = ["speed_rise_ms", "speed_settling_ms", "no_load_current_120rpm",
             "load_current_120rpm", "bus_current_sense_error_ma", "vm_sense_error_pct",
             "uv_trip_voltage", "oc_trip_time_ms"]


def _r(x, nd=3):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(x, nd)


def analyze(db_path: Path, limits_path: Path, out_dir: Path, batch_id: str | None = None,
            units_json: Path | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    plots = out_dir / "plots"
    plots.mkdir(exist_ok=True)
    db = ResultsDB(db_path)
    limits = LimitSet.load(limits_path)
    runs = db.runs(batch_id)
    units = {}
    if units_json and units_json.exists():
        units = {u["serial"]: u for u in json.loads(units_json.read_text(encoding="utf-8"))}
    defect_serials = {s for s, u in units.items() if u.get("defects")}

    results = [r["result"] for r in runs]
    fpy = first_pass_yield(results)
    fails = [r["first_fail"] or r["result"] for r in runs if r["result"] != "PASS"]
    par = pareto(fails)

    # -- capability per numeric measurement --------------------------------
    cap_rows = []
    series = {}
    for lim in limits:
        if not lim.numeric or not lim.spc:
            continue
        rows = db.measurements(name=lim.name, batch_id=batch_id)
        vals = [(r["serial"], r["value"]) for r in rows if r["value"] is not None]
        if len(vals) < 10:
            continue
        x = [v for _, v in vals]
        series[lim.name] = vals
        c = capability(x, lim.lo, lim.hi)
        clean = [v for s, v in vals if s not in defect_serials]
        cc = capability(clean, lim.lo, lim.hi) if len(clean) >= 10 else None
        cap_rows.append({
            "measurement": lim.name, "units": lim.units, "lsl": lim.lo, "usl": lim.hi,
            "n": c.n, "mean": _r(c.mean, 5), "sigma_within": _r(c.sigma_within, 5),
            "sigma_overall": _r(c.sigma_overall, 5), "cpk": _r(c.cpk), "ppk": _r(c.ppk),
            "out_of_spec": c.n_out_of_spec,
            "cpk_no_injected_defects": _r(cc.cpk) if cc else None,
            "ppk_no_injected_defects": _r(cc.ppk) if cc else None,
        })

    # -- defect detection (known only because the batch is simulated) --------
    by_serial = {r["serial"]: r for r in runs}
    detection = []
    for s, u in sorted(units.items()):
        if s not in by_serial:
            continue
        for d in u.get("defects", []):
            r = by_serial[s]
            detection.append({"serial": s, "defect": d, "result": r["result"],
                              "first_fail": r["first_fail"]})
    n_def_units = len({d["serial"] for d in detection})
    n_def_caught = len({d["serial"] for d in detection if d["result"] != "PASS"})
    clean_runs = [r for r in runs if r["serial"] not in defect_serials]
    false_rejects = [r for r in clean_runs if r["result"] != "PASS"]

    # -- test time ----------------------------------------------------------
    durations = np.array([r["duration_s"] for r in runs if r["duration_s"] is not None])
    step_times: dict[str, list[float]] = {}
    for r in runs:
        for s in db.steps(r["run_id"]):
            step_times.setdefault(s["step"], []).append(s["duration_s"])
    step_mean = {k: float(np.mean(v)) for k, v in step_times.items()}

    metrics = {
        "batch_id": batch_id,
        "n_units": len(runs),
        "results": {k: results.count(k) for k in sorted(set(results))},
        "first_pass_yield_pct": _r(100 * fpy, 2),
        "pareto_first_failure": [{"failure": n, "count": c, "cum_pct": _r(p, 1)}
                                 for n, c, p in par],
        "injected_defect_units": n_def_units,
        "injected_defect_units_rejected": n_def_caught,
        "defect_detection_pct": _r(100 * n_def_caught / n_def_units, 1) if n_def_units else None,
        "defect_free_units": len(clean_runs),
        "defect_free_units_rejected": len(false_rejects),
        "defect_free_rejects": [{"serial": r["serial"], "first_fail": r["first_fail"]}
                                for r in false_rejects],
        "defects": detection,
        "test_time_s": {"mean": _r(float(np.mean(durations)), 2),
                        "p95": _r(float(np.percentile(durations, 95)), 2),
                        "min": _r(float(np.min(durations)), 2),
                        "max": _r(float(np.max(durations)), 2)},
        "step_time_mean_s": {k: _r(v, 3) for k, v in step_mean.items()},
        "capability": cap_rows,
    }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    _write_csv(out_dir / "capability.csv", cap_rows)
    _export_tables(db, batch_id, out_dir)
    _plot_pareto(par, plots / "pareto.png")
    _plot_spc(series, limits, defect_serials, plots / "spc_imr.png")
    _plot_capability(series, limits, cap_rows, plots / "capability_hist.png")
    _plot_step_times(step_mean, plots / "test_time.png")
    _write_markdown(metrics, out_dir / "metrics.md")
    write_summary_report(out_dir / "summary.html", {
        "m": metrics, "plots": ["plots/pareto.png", "plots/spc_imr.png",
                                "plots/capability_hist.png", "plots/test_time.png"],
        "runs": runs, "units": units,
    })
    db.close()
    return metrics


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def _export_tables(db: ResultsDB, batch_id, out_dir: Path) -> None:
    runs = db.runs(batch_id)
    keep = ["run_id", "serial", "batch_id", "station_id", "fw_version", "started_utc",
            "duration_s", "result", "first_fail", "abort_reason"]
    _write_csv(out_dir / "runs.csv", [{k: r[k] for k in keep} for r in runs])
    meas = db.measurements(batch_id=batch_id, final_only=False)
    keepm = ["serial", "run_id", "step", "name", "attempt", "final", "value", "text_value",
             "lo", "hi", "expected", "units", "verdict"]
    _write_csv(out_dir / "measurements.csv", [{k: m[k] for k in keepm} for m in meas])


def _plot_pareto(par, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(8, 4))
    if par:
        names = [p[0] for p in par]
        counts = [p[1] for p in par]
        ax.bar(range(len(par)), counts, color="#4C72B0")
        ax.set_xticks(range(len(par)))
        ax.set_xticklabels(names, rotation=30, ha="right", fontsize=8)
        ax.set_ylabel("units (first failing measurement)")
        ax2 = ax.twinx()
        ax2.plot(range(len(par)), [p[2] for p in par], "o-", color="#C44E52")
        ax2.set_ylim(0, 105)
        ax2.set_ylabel("cumulative %")
    else:
        ax.text(0.5, 0.5, "no failures", ha="center", va="center")
    ax.set_title("Failure Pareto (simulated batch)")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _plot_spc(series, limits, defect_serials, path: Path) -> None:
    names = [n for n in SPC_FOCUS if n in series]
    if not names:
        return
    fig, axes = plt.subplots(len(names), 1, figsize=(9, 1.9 * len(names)), sharex=True)
    axes = np.atleast_1d(axes)
    for ax, name in zip(axes, names):
        serials = [s for s, _ in series[name]]
        x = np.array([v for _, v in series[name]])
        ch = imr_chart(x)
        lim = limits[name]
        # axis range: control and spec limits plus the bulk of the data; points
        # outside (gross defects) are drawn clipped at the edge
        ref = [ch.lcl, ch.ucl, np.percentile(x, 1), np.percentile(x, 99)]
        ref += [v for v in (lim.lo, lim.hi) if v is not None]
        span = max(ref) - min(ref)
        y0, y1 = min(ref) - 0.15 * span, max(ref) + 0.15 * span
        xc = np.clip(x, y0, y1)
        idx = np.arange(1, len(x) + 1)
        ax.plot(idx, xc, "-", lw=0.6, color="#4C72B0")
        d = np.array([s in defect_serials for s in serials])
        ax.plot(idx[~d], xc[~d], ".", ms=3, color="#4C72B0")
        ax.plot(idx[d], xc[d], "x", ms=6, color="#C44E52", label="injected defect")
        ax.axhline(ch.center, color="k", lw=0.7)
        ax.axhline(ch.ucl, color="#DD8452", lw=0.8, ls="--")
        ax.axhline(ch.lcl, color="#DD8452", lw=0.8, ls="--")
        for v in (lim.lo, lim.hi):
            if v is not None:
                ax.axhline(v, color="#C44E52", lw=1.0)
        ax.set_ylim(y0, y1)
        ax.set_ylabel(f"{name}\n[{lim.units}]", fontsize=7)
        ax.tick_params(labelsize=7)
    axes[0].set_title("Individuals charts, batch order (dashed: 3-sigma control limits, "
                      "red: spec limits, x: injected defect)", fontsize=9)
    axes[-1].set_xlabel("unit")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _plot_capability(series, limits, cap_rows, path: Path) -> None:
    names = [n for n in SPC_FOCUS if n in series]
    if not names:
        return
    cpk = {r["measurement"]: r for r in cap_rows}
    cols = 4
    rows = math.ceil(len(names) / cols)
    fig, axes = plt.subplots(rows, cols, figsize=(12, 2.8 * rows))
    for ax, name in zip(np.ravel(axes), names):
        x = np.array([v for _, v in series[name]])
        lim = limits[name]
        ref = [np.percentile(x, 1), np.percentile(x, 99)]
        ref += [v for v in (lim.lo, lim.hi) if v is not None]
        span = max(ref) - min(ref)
        rng = (min(ref) - 0.1 * span, max(ref) + 0.1 * span)
        n_out = int(np.sum((x < rng[0]) | (x > rng[1])))
        ax.hist(x, bins=40, range=rng, color="#4C72B0", alpha=0.8)
        for v in (lim.lo, lim.hi):
            if v is not None:
                ax.axvline(v, color="#C44E52")
        r = cpk[name]
        extra = f", {n_out} off-scale" if n_out else ""
        ax.set_title(f"{name} [{lim.units}]\nCpk {r['cpk']}  Ppk {r['ppk']}{extra}", fontsize=8)
        ax.tick_params(labelsize=7)
    for ax in np.ravel(axes)[len(names):]:
        ax.axis("off")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _plot_step_times(step_mean, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(8, 3.5))
    names = list(step_mean)
    ax.barh(range(len(names)), [step_mean[n] for n in names], color="#55A868")
    ax.set_yticks(range(len(names)))
    ax.set_yticklabels([n.replace("test_", "") for n in names], fontsize=8)
    ax.invert_yaxis()
    ax.set_xlabel("mean step duration [s] (host wall clock)")
    ax.set_title("Test time per step")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _write_markdown(m: dict, path: Path) -> None:
    L = [f"# Batch {m['batch_id']} (simulated units)", ""]
    L.append(f"- Units tested: {m['n_units']}")
    L.append(f"- Results: {m['results']}")
    L.append(f"- First-pass yield: {m['first_pass_yield_pct']} %")
    L.append(f"- Injected-defect units rejected: {m['injected_defect_units_rejected']} of "
             f"{m['injected_defect_units']} ({m['defect_detection_pct']} %)")
    L.append(f"- Defect-free units rejected: {m['defect_free_units_rejected']} of "
             f"{m['defect_free_units']}")
    tt = m["test_time_s"]
    L.append(f"- Test time per unit: mean {tt['mean']} s, p95 {tt['p95']} s "
             f"(host wall clock, 4 stations in parallel)")
    L += ["", "## Failure Pareto (first failing measurement)", "",
          "| Failure | Units | Cumulative % |", "|---|---|---|"]
    for p in m["pareto_first_failure"]:
        L.append(f"| {p['failure']} | {p['count']} | {p['cum_pct']} |")
    L += ["", "## Injected defects", "", "| Serial | Defect | Result | First failure |",
          "|---|---|---|---|"]
    for d in m["defects"]:
        L.append(f"| {d['serial']} | {d['defect']} | {d['result']} | {d['first_fail']} |")
    L += ["", "## Capability", "",
          "| Measurement | Units | LSL | USL | n | Mean | Cpk | Ppk | Out of spec |"
          " Cpk w/o injected defects |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in m["capability"]:
        L.append(f"| {r['measurement']} | {r['units']} | {r['lsl']} | {r['usl']} | {r['n']} | "
                 f"{r['mean']} | {r['cpk']} | {r['ppk']} | {r['out_of_spec']} | "
                 f"{r['cpk_no_injected_defects']} |")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
