#!/usr/bin/env python3
"""Copy the evaluation outputs worth keeping from out/eval into results/.

Per-unit HTML reports of the whole batch are not kept (hundreds of files);
one passing unit and the first unit of every failure category are.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path


def copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)


def copy_report(report: Path, dst_dir: Path) -> str:
    """Copy one run report and its attachment folder (named after the run id)."""
    run_id = report.stem.split("_", 1)[1]
    copy(report, dst_dir / report.name)
    att = report.parent / run_id
    if att.exists():
        copy(att, dst_dir / run_id)
    return report.name


def main(src: Path, dst: Path) -> int:
    # test suite + nominal unit
    copy(src / "pytest_output.txt", dst / "tests" / "pytest_output.txt")
    nom = dst / "nominal_run"
    if nom.exists():
        shutil.rmtree(nom)
    for rep in (src / "nominal").glob("*.html"):
        copy_report(rep, nom)
    copy(src / "nominal_stdout.txt", nom / "pytest_stdout.txt")
    con = sqlite3.connect(src / "nominal.sqlite")
    rows = con.execute("select name, value, text_value, lo, hi, units, verdict, attempt from "
                       "measurements where final=1 order by id").fetchall()
    with open(nom / "measurements.csv", "w", encoding="utf-8") as fh:
        fh.write("name,value,text_value,lo,hi,units,verdict,attempt\n")
        for r in rows:
            fh.write(",".join("" if v is None else str(v) for v in r) + "\n")

    # batch
    b = dst / "batch"
    if b.exists():
        shutil.rmtree(b)
    for name in ("metrics.json", "metrics.md", "capability.csv", "runs.csv", "measurements.csv",
                 "summary.html", "units.json", "batch.sqlite"):
        copy(src / "batch" / name, b / name)
    copy(src / "batch" / "plots", b / "plots")
    runs = json.loads((src / "batch" / "metrics.json").read_text(encoding="utf-8"))
    con = sqlite3.connect(src / "batch" / "batch.sqlite")
    picked = {}
    for serial, result, first_fail, path in con.execute(
            "select serial, result, first_fail, report_path from runs order by serial"):
        key = "PASS" if result == "PASS" else (first_fail or result)
        if key not in picked and path:
            picked[key] = Path(path)
    examples = {k: copy_report(p, b / "example_reports") for k, p in sorted(picked.items())}
    (b / "example_reports" / "index.json").write_text(json.dumps(examples, indent=1),
                                                      encoding="utf-8")
    print(f"batch: {runs['n_units']} units, kept {len(examples)} example reports")

    # life test, FMEA, GIF
    lt = dst / "lifetest"
    if lt.exists():
        shutil.rmtree(lt)
    for name in ("life_data.json", "inspections.csv", "weibull_fit.json", "plots"):
        copy(src / "lifetest" / name, lt / name)
    fm = dst / "fmea"
    if fm.exists():
        shutil.rmtree(fm)
    copy(src / "fmea", fm)
    copy(src / "demo_batch.gif", dst / "demo_batch.gif")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
