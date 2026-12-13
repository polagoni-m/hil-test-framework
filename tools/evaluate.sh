#!/usr/bin/env bash
# Regenerate everything under results/ from scratch:
#   nominal unit run, 200-unit batch, simulated life test, FMEA, demo GIF,
#   test-suite output. Takes about 20 minutes with 4 parallel stations.
#
#   tools/evaluate.sh            (needs sudo once for the vcan interfaces)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
OUT="$ROOT/out/eval"
RES="$ROOT/results"
WORKERS="${WORKERS:-4}"

tools/setup_vcan.sh "$WORKERS"
[ -x build/dut/zephyr/zephyr.exe ] || firmware/build_dut.sh
rm -rf "$OUT"
mkdir -p "$OUT"

echo "== test suite"
python -m pytest -p no:cacheprovider -v 2>&1 | tee "$OUT/pytest_output.txt"

echo "== nominal unit"
python -m pytest eol_tests -v -p no:cacheprovider --serial MC-NOMINAL-0001 \
  --db "$OUT/nominal.sqlite" --report-dir "$OUT/nominal" --noise-seed 1 \
  2>&1 | tee "$OUT/nominal_stdout.txt"

echo "== batch"
python tools/run_batch.py --workers "$WORKERS" --out "$OUT/batch"

echo "== life test"
python tools/run_lifetest.py --workers "$WORKERS" --out "$OUT/lifetest"

echo "== FMEA"
python tools/make_fmea.py --out "$OUT/fmea" --batch-db "$OUT/batch/batch.sqlite"

echo "== demo GIF"
python tools/make_demo_gif.py --db "$OUT/batch/batch.sqlite" \
  --units-json "$OUT/batch/units.json" --out "$OUT/demo_batch.gif"

echo "== collect into results/"
python tools/collect_results.py "$OUT" "$RES"
