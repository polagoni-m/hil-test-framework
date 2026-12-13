#!/usr/bin/env bash
# Build the device-under-test firmware (P1, pinned as a git submodule) for
# native_sim with the station's fixture module and CAN overlay.
#
#   firmware/build_dut.sh [build-dir]        (default: build/dut)
#
# Needs a Zephyr environment: either ZEPHYR_BASE set (an existing
# workspace at the revision pinned in the firmware's west.yml) or a
# workspace created next to the submodule with
#   west init -l external/motor-controller-firmware && west update
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
DUT_SRC="${DUT_SRC:-$ROOT/external/motor-controller-firmware}"
BUILD_DIR="${1:-$ROOT/build/dut}"

if [ ! -f "$DUT_SRC/app/CMakeLists.txt" ]; then
  echo "DUT firmware not found at $DUT_SRC (git submodule update --init)" >&2
  exit 1
fi
if [ -z "${ZEPHYR_BASE:-}" ] && [ -d "$ROOT/external/zephyr" ]; then
  export ZEPHYR_BASE="$ROOT/external/zephyr"
fi
if [ -z "${ZEPHYR_BASE:-}" ]; then
  echo "ZEPHYR_BASE is not set and external/zephyr does not exist" >&2
  exit 1
fi

west build -p auto -b native_sim "$DUT_SRC/app" -d "$BUILD_DIR" -- \
  -DEXTRA_ZEPHYR_MODULES="$HERE/eol_fixture" \
  -DEXTRA_CONF_FILE="$HERE/eol.conf" \
  -DEXTRA_DTC_OVERLAY_FILE="$HERE/eol_native_sim.overlay"

echo "DUT image: $BUILD_DIR/zephyr/zephyr.exe"
