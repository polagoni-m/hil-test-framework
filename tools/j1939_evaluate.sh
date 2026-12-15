#!/usr/bin/env bash
# Regenerate results/j1939/: J1939 unit tests, the J1939 HIL sequence (the
# haul-truck model + the motor controller firmware on native_sim, one vcan
# bus) repeated RUNS times, and the requirements traceability matrix.
#
#   tools/j1939_evaluate.sh                         (vcan0, 5 runs)
#   CAN_IF=vcan_j0 RUNS=3 tools/j1939_evaluate.sh
#   TWISTER_JSON=../fw/build/twister-out/twister.json tools/j1939_evaluate.sh
#
# TWISTER_JSON: a firmware twister run that includes tests/j1939; its
# motorctl.j1939 results are copied into results/j1939/ztest_j1939.json.
# Without it the committed ztest_j1939.json is kept.
# Needs sudo once for the vcan interface and the DUT image
# (firmware/build_dut.sh). Takes about 4 minutes.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
CAN_IF="${CAN_IF:-vcan0}"
RUNS="${RUNS:-5}"
OUT="out/j1939_eval"          # relative: recorded in the result files
RES="$ROOT/results/j1939"

tools/setup_vcan.sh 1 "${CAN_IF%[0-9]*}"
[ -x build/dut/zephyr/zephyr.exe ] || firmware/build_dut.sh
rm -rf "$OUT"
mkdir -p "$OUT"

echo "== J1939 unit tests (codec, transport protocol)"
python -m pytest tests/test_j1939_codec.py tests/test_j1939_tp.py tests/test_j1939_timing.py -v -p no:cacheprovider \
  --req-report "$OUT/req_unit.json" 2>&1 | tee "$OUT/unit_stdout.txt"

echo "== J1939 HIL sequence x $RUNS"
: > "$OUT/pytest_stdout.txt"
for i in $(seq 1 "$RUNS"); do
  req=/dev/null
  [ "$i" = 1 ] && req="$OUT/req_hil.json"
  python -m pytest j1939_tests -v -p no:cacheprovider --serial "MC-J1939-000$i" \
    --can-if "$CAN_IF" --db "$OUT/j1939.sqlite" --report-dir "$OUT/reports" --noise-seed "$i" \
    --req-report "$req" 2>&1 | tee -a "$OUT/pytest_stdout.txt" || true
done

echo "== collect into results/j1939/"
python tools/collect_j1939_results.py "$OUT" "$RES" ${TWISTER_JSON:+--twister "$TWISTER_JSON"}
