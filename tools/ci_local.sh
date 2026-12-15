#!/usr/bin/env bash
# Run the CI workflow's test steps locally (.github/workflows/ci.yml),
# against an existing DUT build and a vcan interface:
#
#   CAN_IF=vcan0 tools/ci_local.sh            (default vcan0)
#
# Needs: pip install -e . (venv active), build/dut/zephyr/zephyr.exe
# (firmware/build_dut.sh), sudo once for the vcan interface. Outputs go to
# out/ci_local/ (not committed). Exits non-zero on the first failing step.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
CAN_IF="${CAN_IF:-vcan0}"
OUT=out/ci_local
rm -rf "$OUT"
mkdir -p "$OUT/j1939"

step() { echo; echo "=== $*"; }

step "vcan"
tools/setup_vcan.sh 2 "${CAN_IF%[0-9]*}"   # <prefix>0 and <prefix>1 (the batch uses two)
[ -x build/dut/zephyr/zephyr.exe ] || { echo "build the DUT first: firmware/build_dut.sh" >&2; exit 1; }

step "unit and integration tests"
HIL_REQUIRE_CAN=1 HIL_CAN_IF="$CAN_IF" python -m pytest -q -p no:cacheprovider

step "end-of-line sequence, nominal unit"
python -m pytest eol_tests -q -p no:cacheprovider --serial CI-NOMINAL-0001 --can-if "$CAN_IF" \
  --db "$OUT/station.sqlite" --report-dir "$OUT/reports" --noise-seed 1

step "UDS sequence and download timing"
python -m pytest uds_tests -q -p no:cacheprovider --serial CI-UDS-0001 --can-if "$CAN_IF" \
  --db "$OUT/uds.sqlite" --report-dir "$OUT/uds_reports" --noise-seed 1
python tools/run_uds_bench.py --can-if "$CAN_IF" --quick --reps 2 --out "$OUT/uds_bench"

step "J1939 unit tests, HIL sequence and traceability matrix"
python -m pytest tests/test_j1939_codec.py tests/test_j1939_tp.py tests/test_j1939_timing.py \
  -q -p no:cacheprovider --req-report "$OUT/j1939/req_unit.json"
python -m pytest j1939_tests -q -p no:cacheprovider --serial CI-J1939-0001 --can-if "$CAN_IF" \
  --db "$OUT/j1939/j1939.sqlite" --report-dir "$OUT/j1939/reports" --noise-seed 1 \
  --req-report "$OUT/j1939/req_hil.json"
python tools/j1939_trace_matrix.py --db "$OUT/j1939/j1939.sqlite" \
  --req-report "$OUT/j1939/req_unit.json" --req-report "$OUT/j1939/req_hil.json" \
  --ztest results/j1939/ztest_j1939.json --out "$OUT/j1939/matrix"

step "small batch and analysis pipeline"
python tools/run_batch.py --units 6 --workers 2 --can-prefix "${CAN_IF%[0-9]*}" --out "$OUT/batch"
python tools/make_fmea.py --out "$OUT/fmea" --batch-db "$OUT/batch/batch.sqlite"
mkdir -p "$OUT/lifetest" && cp results/lifetest/life_data.json "$OUT/lifetest/"
python tools/run_lifetest.py --fit-only --out "$OUT/lifetest"
python - "$OUT" <<'PY'
import json, sys
a = json.load(open("results/lifetest/weibull_fit.json"))
b = json.load(open(f"{sys.argv[1]}/lifetest/weibull_fit.json"))
for k in ("beta", "eta", "b10", "b10_lower", "b10_upper"):
    assert abs(a[k] - b[k]) <= 1e-3 * abs(a[k]), (k, a[k], b[k])
print("Weibull fit reproduced:", {k: b[k] for k in ("beta", "eta", "b10")})
PY

echo; echo "ci_local: all steps passed"
