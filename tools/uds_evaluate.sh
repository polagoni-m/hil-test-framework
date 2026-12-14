#!/usr/bin/env bash
# Regenerate results/uds/: the UDS diagnostic sequence on one simulated unit
# and the download throughput matrix, both on a vcan interface.
#
#   tools/uds_evaluate.sh                 (vcan0)
#   CAN_IF=vcan_uds0 tools/uds_evaluate.sh
#
# Needs sudo once for the vcan interface and the DUT image
# (firmware/build_dut.sh). Takes about 10 minutes, most of it in the
# STmin 1 ms / 5 ms rows of the throughput matrix.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
CAN_IF="${CAN_IF:-vcan0}"
OUT="out/uds_eval"          # relative: recorded in the result files
RES="$ROOT/results/uds"

tools/setup_vcan.sh 1 "${CAN_IF%[0-9]*}"
[ -x build/dut/zephyr/zephyr.exe ] || firmware/build_dut.sh
rm -rf "$OUT"
mkdir -p "$OUT"

echo "== UDS sequence"
python -m pytest uds_tests -v -p no:cacheprovider --serial MC-UDS-0001 --can-if "$CAN_IF" \
  --db "$OUT/uds.sqlite" --report-dir "$OUT/reports" --noise-seed 1 \
  2>&1 | tee "$OUT/pytest_stdout.txt"

echo "== download throughput"
python tools/run_uds_bench.py --can-if "$CAN_IF" --reps 3 --out "$OUT/bench" \
  2>&1 | tee "$OUT/bench_stdout.txt"

echo "== collect into results/uds/"
python tools/collect_uds_results.py "$OUT" "$RES"
