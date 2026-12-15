#!/usr/bin/env python3
"""Copy the J1939 evaluation outputs (tools/j1939_evaluate.sh) into results/j1939/.

    tools/collect_j1939_results.py out/j1939_eval results/j1939 [--twister path/twister.json]

The first sequence run is the reference run (report, measurements.csv);
the matrix judges every measurement over all runs, and repeats.md lists
the spread.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# numbers quoted in the README, by measurement or info key
KEY_MEASUREMENTS = [
    "eec1_period_mean_ms", "eec1_period_p99_dev_ms", "vdc2_period_mean_ms",
    "vdc2_period_p99_dev_ms", "ccvs1_period_mean_ms", "ebc1_period_mean_ms",
    "veh_value_max_err_lsb", "veh_value_frames_compared", "veh_yaw_dtc_latency_s",
    "veh_yaw_dtc_cleared_s", "fw_status_period_mean_ms", "fw_status_period_max_dev_ms",
    "fw_dm1_period_mean_ms", "fw_request_response_ms", "fw_bam_gap_min_ms", "fw_bam_gap_max_ms",
    "py_bam_gap_min_ms", "py_bam_gap_max_ms", "fw_uv_dm1_latency_ms", "fw_t3_abort_ms",
]
KEY_INFO = [
    "fw_clock_rate", "fw_clock_fit_residual_ms", "fw_soft_cmdt_bytes_per_s",
    "fw_soft_bam_host_seconds", "py_bam_100_frames", "py_bam_100_seconds",
    "py_cmdt_1785_seconds", "py_cmdt_1785_bytes_per_s", "veh_speed_range_kmh",
    "veh_value_worst_parameter", "eec1_frames", "vdc2_frames",
    "fw_status_period_max_dev_mapped_ms", "fw_bam_gap_min_mapped_ms", "fw_t3_abort_mapped_ms",
]


def trim_twister(src: Path, dst: Path) -> None:
    data = json.loads(src.read_text(encoding="utf-8"))
    keep = {"environment": {k: data.get("environment", {}).get(k)
                            for k in ("zephyr_version", "toolchain", "run_date", "os")},
            "testsuites": [{k: ts.get(k) for k in ("name", "platform", "status", "testcases")}
                           for ts in data["testsuites"] if ts["name"] == "motorctl.j1939"]}
    dst.write_text(json.dumps(keep, indent=1), encoding="utf-8")


def pytest_counts(text: str) -> dict:
    m = re.findall(r"=+ (.*?) in [\d.]+s", text)
    out = {}
    if m:
        for part in m[-1].split(","):
            n, what = part.strip().split(" ", 1)
            out[what] = int(n)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--twister", type=Path, help="firmware twister.json (motorctl.j1939)")
    a = ap.parse_args(argv)
    src, dst = a.src, a.dst

    ztest = dst / "ztest_j1939.json"
    saved = ztest.read_bytes() if ztest.exists() else None
    if dst.exists():
        shutil.rmtree(dst)
    seq = dst / "sequence"
    seq.mkdir(parents=True)
    if a.twister:
        trim_twister(a.twister, ztest)
    elif saved is not None:
        ztest.write_bytes(saved)

    con = sqlite3.connect(src / "j1939.sqlite")
    con.row_factory = sqlite3.Row
    runs = [dict(r) for r in con.execute(
        "select run_id, serial, result, duration_s, fw_version, report_path from runs "
        "order by started_utc")]
    ref = runs[0]
    rep = Path(ref["report_path"])
    shutil.copy2(rep, seq / rep.name)
    shutil.copytree(rep.parent / ref["run_id"], seq / ref["run_id"])
    shutil.copy2(src / "pytest_stdout.txt", seq / "pytest_stdout.txt")

    rows = con.execute("select step, name, value, text_value, lo, hi, expected, units, verdict, "
                       "attempt from measurements where final=1 and run_id=? order by id",
                       (ref["run_id"],)).fetchall()
    with open(seq / "measurements.csv", "w", encoding="utf-8") as fh:
        fh.write("step,name,value,text_value,lo,hi,expected,units,verdict,attempt\n")
        for r in rows:
            fh.write(",".join("" if v is None else str(v) for v in r) + "\n")
    info = json.loads((seq / ref["run_id"] / "run_info.json").read_text(encoding="utf-8"))
    steps = dict(con.execute("select outcome, count(*) from steps where run_id=? group by outcome",
                             (ref["run_id"],)).fetchall())
    verdicts = dict(con.execute("select verdict, count(*) from measurements where final=1 and "
                                "run_id=? group by verdict", (ref["run_id"],)).fetchall())

    # spread over all runs
    rep_rows = []
    names = [r["name"] for r in rows]
    for n in names:
        ms = con.execute("select m.value, m.text_value, m.verdict, m.lo, m.hi, m.expected, "
                         "m.units from measurements m where m.final=1 and m.name=?",
                         (n,)).fetchall()
        vals = [m["value"] for m in ms if m["value"] is not None]
        lim = ms[0]
        if lim["expected"] is not None:
            limit = f"== {lim['expected']}"
        else:
            limit = ("" if lim["lo"] is None else f">= {lim['lo']:g} ") + \
                    ("" if lim["hi"] is None else f"<= {lim['hi']:g}")
        rep_rows.append({
            "name": n, "runs": len(ms), "pass": sum(m["verdict"] == "PASS" for m in ms),
            "min": min(vals) if vals else None, "max": max(vals) if vals else None,
            "texts": sorted({m["text_value"] for m in ms if m["text_value"] is not None}),
            "limit": limit.strip(), "units": lim["units"] or ""})
    with open(dst / "repeats.csv", "w", encoding="utf-8") as fh:
        fh.write("name,runs,pass,min,max,values,limit,units\n")
        for r in rep_rows:
            fh.write(f"{r['name']},{r['runs']},{r['pass']},{'' if r['min'] is None else r['min']},"
                     f"{'' if r['max'] is None else r['max']},\"{' / '.join(r['texts'])}\","
                     f"\"{r['limit']}\",{r['units']}\n")
    md = [f"# J1939 sequence: {len(runs)} runs", "",
          "| Run | Serial | Result | Duration |", "|---|---|---|---|"]
    md += [f"| {r['run_id']} | {r['serial']} | {r['result']} | {r['duration_s']:.1f} s |"
           for r in runs]
    md += ["", "| Measurement | Runs passed | Min | Max | Text values | Limit |",
           "|---|---|---|---|---|---|"]
    for r in rep_rows:
        mn = "" if r["min"] is None else f"{r['min']:.4g}"
        mx = "" if r["max"] is None else f"{r['max']:.4g}"
        md.append(f"| {r['name']} | {r['pass']}/{r['runs']} | {mn} | {mx} | "
                  f"{' / '.join(r['texts'])} | {r['limit']} {r['units']} |")
    (dst / "repeats.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    # unit tests
    unit = dst / "unit"
    unit.mkdir()
    for f in ("unit_stdout.txt", "req_unit.json"):
        shutil.copy2(src / f, unit / f)
    shutil.copy2(src / "req_hil.json", seq / "req_hil.json")
    unit_counts = pytest_counts((src / "unit_stdout.txt").read_text(encoding="utf-8"))

    # traceability matrix (reference run)
    cmd = [sys.executable, str(ROOT / "tools" / "j1939_trace_matrix.py"),
           "--db", str(src / "j1939.sqlite"),
           "--req-report", str(unit / "req_unit.json"), "--req-report", str(seq / "req_hil.json"),
           "--out", str(dst)]
    if ztest.exists():
        cmd += ["--ztest", str(ztest)]
    matrix = json.loads(subprocess.check_output(cmd, text=True).strip().splitlines()[-1])

    by_name = {r["name"]: r for r in rows}
    summary = {
        "overall": "PASS" if all(r["result"] == "PASS" for r in runs)
                   and matrix.get("FAIL", 0) == 0 and matrix.get("NOT TESTED", 0) == 0 else "FAIL",
        "reference_run": ref["run_id"], "result": ref["result"],
        "duration_s": round(ref["duration_s"], 1), "fw_version": ref["fw_version"],
        "steps": steps, "measurements": verdicts,
        "runs": {"total": len(runs), "passed": sum(r["result"] == "PASS" for r in runs)},
        "unit_tests": unit_counts, "traceability": matrix,
        "key_measurements": {k: by_name[k]["value"] for k in KEY_MEASUREMENTS if k in by_name},
        "key_info": {k: info.get(k) for k in KEY_INFO if k in info},
        "truck_sim": info.get("truck_sim"),
    }
    (dst / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps({"overall": summary["overall"], "reference_run_result": ref["result"],
                      "runs": summary["runs"], "matrix": matrix,
                      "unit": unit_counts}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
