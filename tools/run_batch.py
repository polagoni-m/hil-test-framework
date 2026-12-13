#!/usr/bin/env python3
"""Simulated production run: draw N units, run the EOL sequence on each,
then compute yield, Pareto, Cpk and SPC charts.

    tools/setup_vcan.sh 4
    python tools/run_batch.py --units 200 --workers 4 --out out/batch_L01
    python tools/run_batch.py --analyze-only --out out/batch_L01
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hilstation.analysis.batch_report import analyze  # noqa: E402
from hilstation.batch import run_batch  # noqa: E402
from hilstation.variation import draw_units, load_variation  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--variation", default=str(ROOT / "config" / "variation.yaml"))
    ap.add_argument("--limits", default=str(ROOT / "config" / "limits" / "motor_controller_eol.yaml"))
    ap.add_argument("--units", type=int, default=None, help="override batch.units")
    ap.add_argument("--seed", type=int, default=None, help="override batch.seed")
    ap.add_argument("--workers", type=int, default=4, help="parallel stations (max 8)")
    ap.add_argument("--can-prefix", default="vcan", help="'' to run without CAN")
    ap.add_argument("--out", default=str(ROOT / "out" / "batch"))
    ap.add_argument("--analyze-only", action="store_true")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    cfg = load_variation(args.variation)
    batch_id = cfg.get("batch", {}).get("lot", "L01")
    if not args.analyze_only:
        units = draw_units(cfg, n=args.units, seed=args.seed)
        n_def = sum(1 for u in units if u.defects)
        print(f"batch {batch_id}: {len(units)} units, {n_def} with an injected defect, "
              f"{args.workers} stations")
        run_batch(units, out_dir=out, batch_id=batch_id, workers=min(args.workers, 8),
                  can_prefix=args.can_prefix or None, limits=Path(args.limits))
    m = analyze(out / "batch.sqlite", Path(args.limits), out, batch_id=batch_id,
                units_json=out / "units.json")
    print(f"first-pass yield {m['first_pass_yield_pct']} % of {m['n_units']} units; "
          f"defect detection {m['injected_defect_units_rejected']}/{m['injected_defect_units']}; "
          f"summary: {out / 'summary.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
