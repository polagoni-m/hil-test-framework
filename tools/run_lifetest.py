#!/usr/bin/env python3
"""Run the time-compressed simulated life test and fit a Weibull model.

    python tools/run_lifetest.py --out out/lifetest          # run + fit
    python tools/run_lifetest.py --out out/lifetest --fit-only

The wear model is synthetic (config/lifetest.yaml); see the README.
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
import numpy as np  # noqa: E402

from hilstation.analysis.weibull import fit_mle, median_ranks  # noqa: E402
from hilstation.lifetest import run_life_test  # noqa: E402


def fit_and_plot(out: Path) -> dict:
    data = json.loads((out / "life_data.json").read_text(encoding="utf-8"))
    intervals = [tuple(u["failed_interval_h"]) for u in data["units"] if u["failed_interval_h"]]
    censored = [u["censored_at_h"] for u in data["units"] if u["censored_at_h"]]
    fit = fit_mle(intervals=intervals, right_censored=censored, ci=0.90)
    s = fit.summary()
    s["synthetic"] = True
    s["data"] = "interval-censored inspection data from a synthetic wear model"
    s["n_units"] = len(data["units"])
    s["inspection_interval_h"] = data["inspection_interval_h"]
    s["end_of_test_h"] = data["end_of_test_h"]
    # for comparison: same data with each failure placed at its interval midpoint
    mid = [0.5 * (a + b) for a, b in intervals]
    fit_mid = fit_mle(failures=mid, right_censored=censored, ci=0.90)
    s["midpoint_approximation"] = {k: fit_mid.summary()[k] for k in ("beta", "eta", "b10")}
    rounded = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items()}
    (out / "weibull_fit.json").write_text(json.dumps(rounded, indent=1), encoding="utf-8")

    # Weibull probability plot: interval midpoints at Johnson/Bernard ranks
    t, F = median_ranks(mid, censored)
    fig, ax = plt.subplots(figsize=(6.5, 5))
    yt = lambda p: np.log(-np.log(1 - np.asarray(p)))  # noqa: E731
    ax.plot(np.log(t), yt(F), "o", label="failures (interval midpoints, median ranks)")
    tt = np.linspace(np.log(min(t) * 0.6), np.log(data["end_of_test_h"] * 1.5), 200)
    ax.plot(tt, yt(fit.cdf(np.exp(tt))), "-",
            label=f"MLE (interval-censored): beta {fit.beta:.2f}, eta {fit.eta:.0f} h")
    lo, hi = fit.b_life_bounds(0.10)
    ax.errorbar([np.log(fit.b_life(0.10))], [yt(0.10)],
                xerr=[[np.log(fit.b_life(0.10)) - np.log(lo)], [np.log(hi) -
                                                                np.log(fit.b_life(0.10))]],
                fmt="s", color="C3", capsize=4,
                label=f"B10 {fit.b_life(0.10):.0f} h ({lo:.0f}-{hi:.0f} h, 90 % CI)")
    ticks_p = [0.01, 0.05, 0.1, 0.2, 0.5, 0.632, 0.9, 0.99]
    ax.set_yticks(yt(ticks_p))
    ax.set_yticklabels([f"{100 * p:g}" for p in ticks_p])
    ticks_t = [500, 1000, 2000, 3000, 5000, 8000]
    ax.set_xticks(np.log(ticks_t))
    ax.set_xticklabels([str(x) for x in ticks_t])
    ax.set_xlabel("operating hours (simulated)")
    ax.set_ylabel("unreliability F(t) [%]")
    ax.set_title(f"Weibull plot, SYNTHETIC life test ({len(intervals)} failures, "
                 f"{len(censored)} suspensions)", fontsize=10)
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, loc="upper left")
    fig.tight_layout()
    (out / "plots").mkdir(exist_ok=True)
    fig.savefig(out / "plots" / "weibull_probability.png", dpi=110)
    plt.close(fig)
    return rounded


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=str(ROOT / "config" / "lifetest.yaml"))
    ap.add_argument("--variation", default=str(ROOT / "config" / "variation.yaml"))
    ap.add_argument("--station", default=str(ROOT / "config" / "station_sim.yaml"))
    ap.add_argument("--limits", default=str(ROOT / "config" / "limits" / "motor_controller_eol.yaml"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=str(ROOT / "out" / "lifetest"))
    ap.add_argument("--fit-only", action="store_true")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    if not args.fit_only:
        run_life_test(Path(args.config), Path(args.variation), Path(args.station),
                      Path(args.limits), out, workers=args.workers)
    s = fit_and_plot(out)
    print(f"beta {s['beta']} [{s['beta_lower']}, {s['beta_upper']}], "
          f"eta {s['eta']} h [{s['eta_lower']}, {s['eta_upper']}], "
          f"B10 {s['b10']} h [{s['b10_lower']}, {s['b10_upper']}] (90 % CI)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
