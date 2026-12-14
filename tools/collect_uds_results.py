#!/usr/bin/env python3
"""Copy the UDS evaluation outputs (tools/uds_evaluate.sh) into results/uds/.

    tools/collect_uds_results.py out/uds_eval results/uds
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path


def main(src: Path, dst: Path) -> int:
    if dst.exists():
        shutil.rmtree(dst)
    seq = dst / "sequence"
    seq.mkdir(parents=True)
    reports = sorted((src / "reports").glob("*.html"))
    if len(reports) != 1:
        raise SystemExit(f"expected one sequence report in {src / 'reports'}, got {len(reports)}")
    rep = reports[0]
    run_id = rep.stem.split("_", 1)[1]
    shutil.copy2(rep, seq / rep.name)
    shutil.copytree(src / "reports" / run_id, seq / run_id)
    shutil.copy2(src / "pytest_stdout.txt", seq / "pytest_stdout.txt")

    con = sqlite3.connect(src / "uds.sqlite")
    rows = con.execute("select step, name, value, text_value, lo, hi, units, verdict, attempt "
                       "from measurements where final=1 order by id").fetchall()
    with open(seq / "measurements.csv", "w", encoding="utf-8") as fh:
        fh.write("step,name,value,text_value,lo,hi,units,verdict,attempt\n")
        for r in rows:
            fh.write(",".join("" if v is None else str(v) for v in r) + "\n")
    run = con.execute("select result, duration_s, fw_version from runs").fetchone()
    steps = con.execute("select outcome, count(*) from steps group by outcome").fetchall()
    verdicts = dict(con.execute("select verdict, count(*) from measurements where final=1 "
                                "group by verdict").fetchall())
    nrcs = sorted({r[3] for r in rows if r[7] == "PASS" and r[3] and r[3].startswith("0x")
                   and len(r[3]) == 4
                   and r[1] not in ("did_fault_flags", "rc_selftest_flags",
                                    "uds_active_session_at_boot", "dsc_session_after_suppressed",
                                    "s3_kept_alive_by_tester_present",
                                    "er_session_after_reset")})
    # 0x78 (responsePending) is judged as a count, not as a response code
    if any(r[1] == "erase_small_pending" and r[7] == "PASS" for r in rows):
        nrcs = sorted(set(nrcs) | {"0x78"})
    summary = {
        "result": run[0], "duration_s": round(run[1], 1), "fw_version": run[2],
        "steps": dict(steps), "measurements": verdicts, "nrcs_exercised": nrcs,
    }
    (seq / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")

    bench = dst / "throughput"
    bench.mkdir()
    for name in ("throughput.csv", "throughput.json", "throughput.md", "throughput.png"):
        shutil.copy2(src / "bench" / name, bench / name)
    shutil.copy2(src / "bench_stdout.txt", bench / "bench_stdout.txt")
    print(f"sequence {run[0]}: {verdicts} measurements, NRCs {', '.join(nrcs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
