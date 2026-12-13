"""Run the end-of-line sequence on a batch of simulated units.

Each unit is one pytest session (one station run) in its own process, as a
station PC would run one sequence per unit. ``workers`` stations run in
parallel, each with its own SocketCAN interface (vcan0..vcanN-1) so their
CAN traffic does not mix. All runs write to one SQLite database.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .variation import Unit

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_unit(unit: Unit, *, out_dir: Path, db: Path, batch_id: str, can_if: str | None,
             station: Path | None = None, limits: Path | None = None,
             timeout_s: float = 300.0) -> dict:
    params_dir = out_dir / "units"
    params_dir.mkdir(parents=True, exist_ok=True)
    pfile = params_dir / f"{unit.serial}.json"
    pfile.write_text(json.dumps(unit.to_json_dict(), indent=1), encoding="utf-8")
    cmd = [sys.executable, "-m", "pytest", str(REPO_ROOT / "eol_tests"), "-q", "-p",
           "no:cacheprovider", "--serial", unit.serial, "--unit-params", str(pfile),
           "--db", str(db), "--report-dir", str(out_dir / "reports"), "--batch-id", batch_id,
           "--noise-seed", str(unit.noise_seed)]
    if can_if:
        cmd += ["--can-if", can_if]
    if station:
        cmd += ["--station", str(station)]
    if limits:
        cmd += ["--limits", str(limits)]
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=timeout_s)
    log = out_dir / "logs" / f"{unit.serial}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
    return {"serial": unit.serial, "exit": proc.returncode, "wall_s": time.monotonic() - t0}


def run_batch(units: list[Unit], *, out_dir: Path, batch_id: str, workers: int = 4,
              can_prefix: str | None = "vcan", progress=print, **kw) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    db = out_dir / "batch.sqlite"
    (out_dir / "units.json").write_text(
        json.dumps([u.to_json_dict() for u in units], indent=1), encoding="utf-8")
    free: queue.Queue = queue.Queue()
    for i in range(workers):
        free.put(f"{can_prefix}{i}" if can_prefix else None)
    done: list[dict] = []

    def job(unit: Unit) -> dict:
        can_if = free.get()
        try:
            r = run_unit(unit, out_dir=out_dir, db=db, batch_id=batch_id, can_if=can_if, **kw)
        finally:
            free.put(can_if)
        done.append(r)
        progress(f"[{len(done):4d}/{len(units)}] {r['serial']} exit={r['exit']} "
                 f"{r['wall_s']:.1f} s")
        return r

    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(job, units))
    return results
