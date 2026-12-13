#!/usr/bin/env python3
"""Generate the FMEA worksheet (CSV + HTML) and check its links to the EOL
limits. With --batch-db, each detecting measurement is annotated with the
number of units that failed it in that batch.

    python tools/make_fmea.py --out results/fmea --batch-db results/batch/batch.sqlite
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hilstation.analysis.fmea import (  # noqa: E402
    check_links,
    coverage,
    load_fmea,
    write_csv,
    write_html,
)
from hilstation.limits import LimitSet  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fmea", default=str(ROOT / "config" / "fmea" / "motor_controller.yaml"))
    ap.add_argument("--limits", default=str(ROOT / "config" / "limits" / "motor_controller_eol.yaml"))
    ap.add_argument("--batch-db", default=None)
    ap.add_argument("--out", default=str(ROOT / "out" / "fmea"))
    args = ap.parse_args()

    meta, modes = load_fmea(args.fmea)
    limits = LimitSet.load(args.limits)
    problems = check_links(modes, limits.limits.keys())
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    observed = None
    if args.batch_db:
        from hilstation.db import ResultsDB

        db = ResultsDB(args.batch_db)
        observed = {}
        for m in db.measurements():
            if m["verdict"] == "FAIL":
                observed[m["name"]] = observed.get(m["name"], 0) + 1
        db.close()
    out = Path(args.out)
    write_csv(modes, out / "fmea.csv")
    write_html(meta, modes, out / "fmea.html", observed=observed)
    cov = coverage(modes)
    top = sorted(modes, key=lambda m: -m.rpn)[:3]
    summary = {**cov, "top_rpn": [{"id": m.id, "mode": m.mode, "rpn": m.rpn} for m in top],
               "max_severity_modes": [m.id for m in modes if m.severity >= 9]}
    (out / "fmea_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"{cov['n_modes']} failure modes, {cov['n_covered_by_eol']} covered by EOL "
          f"measurements; uncovered: {', '.join(cov['uncovered']) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
