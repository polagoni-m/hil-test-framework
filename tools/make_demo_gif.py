#!/usr/bin/env python3
"""Animated dashboard of a batch run, built from the batch's SQLite results
(the data shown is the real logged data of that run, replayed in order).

    python tools/make_demo_gif.py --db results/batch/batch.sqlite --out results/demo_batch.gif
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.animation import FuncAnimation, PillowWriter  # noqa: E402

from hilstation.db import ResultsDB  # noqa: E402
from hilstation.limits import LimitSet  # noqa: E402

CHART = ("speed_rise_ms", "no_load_current_120rpm")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True)
    ap.add_argument("--limits", default=str(ROOT / "config" / "limits" / "motor_controller_eol.yaml"))
    ap.add_argument("--units-json", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--step", type=int, default=4, help="units per frame")
    args = ap.parse_args()

    db = ResultsDB(args.db)
    limits = LimitSet.load(args.limits)
    runs = sorted(db.runs(), key=lambda r: r["finished_utc"] or "")
    vals = {name: {m["run_id"]: m["value"] for m in db.measurements(name=name)} for name in CHART}
    defects = {}
    if args.units_json:
        defects = {u["serial"]: u["defects"] for u in
                   json.loads(Path(args.units_json).read_text(encoding="utf-8"))}

    fig = plt.figure(figsize=(9, 5.2))
    gs = fig.add_gridspec(2, 2, height_ratios=[1, 1], width_ratios=[1.1, 1])
    ax_txt = fig.add_subplot(gs[0, 0])
    ax_par = fig.add_subplot(gs[0, 1])
    ax_c1 = fig.add_subplot(gs[1, 0])
    ax_c2 = fig.add_subplot(gs[1, 1])
    frames = list(range(args.step, len(runs) + args.step, args.step))

    def draw(k: int):
        k = min(k, len(runs))
        done = runs[:k]
        for ax in (ax_txt, ax_par, ax_c1, ax_c2):
            ax.clear()
        n_pass = sum(r["result"] == "PASS" for r in done)
        last = done[-1]
        ax_txt.axis("off")
        lines = [
            "End-of-line station EOL-SIM-01 (simulated)",
            "DUT: firmware on Zephyr native_sim, pyvisa-sim instruments",
            "",
            f"units tested   {k:4d} / {len(runs)}",
            f"passed         {n_pass:4d}",
            f"first-pass yield {100 * n_pass / k:5.1f} %",
            "",
            f"last: {last['serial']}  {last['result']}",
        ]
        if last["first_fail"]:
            lines.append(f"      first fail: {last['first_fail']}")
        d = defects.get(last["serial"])
        if d:
            lines.append(f"      injected defect: {', '.join(d)}")
        ax_txt.text(0.0, 1.0, "\n".join(lines), va="top", family="monospace", fontsize=9,
                    color="#1a7f37" if last["result"] == "PASS" else "#cf222e")
        counts: dict[str, int] = {}
        for r in done:
            if r["result"] != "PASS":
                key = r["first_fail"] or r["result"]
                counts[key] = counts.get(key, 0) + 1
        items = sorted(counts.items(), key=lambda kv: -kv[1])
        ax_par.barh([i for i in range(len(items))], [c for _, c in items], color="#C44E52")
        ax_par.set_yticks(range(len(items)))
        ax_par.set_yticklabels([n for n, _ in items], fontsize=7)
        ax_par.invert_yaxis()
        ax_par.set_xlim(0, max(4, max(counts.values(), default=0) + 1))
        ax_par.set_title("failure Pareto (first failing measurement)", fontsize=9)
        ax_par.tick_params(labelsize=7)
        for ax, name in ((ax_c1, CHART[0]), (ax_c2, CHART[1])):
            ys = [vals[name].get(r["run_id"]) for r in done]
            xs = [i + 1 for i, y in enumerate(ys) if y is not None]
            ys = [y for y in ys if y is not None]
            lim = limits[name]
            ax.plot(xs, ys, ".-", ms=3, lw=0.5)
            for v in (lim.lo, lim.hi):
                if v is not None:
                    ax.axhline(v, color="#C44E52", lw=1)
            lo = lim.lo if lim.lo is not None else min(ys)
            hi = lim.hi if lim.hi is not None else max(ys)
            pad = 0.3 * (hi - lo)
            ax.set_ylim(lo - pad, hi + pad)
            ax.set_xlim(0, len(runs) + 1)
            ax.set_title(f"{name} [{lim.units}] (red: limits)", fontsize=9)
            ax.tick_params(labelsize=7)
            ax.set_xlabel("unit", fontsize=8)
        fig.tight_layout()

    anim = FuncAnimation(fig, draw, frames=frames + [len(runs)] * 8, interval=150)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    anim.save(out, writer=PillowWriter(fps=6), dpi=70)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.2f} MB, {len(frames) + 8} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
