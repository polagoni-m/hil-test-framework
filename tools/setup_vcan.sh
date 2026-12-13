#!/usr/bin/env bash
# Create virtual SocketCAN interfaces for the simulated station.
#   tools/setup_vcan.sh [count]     (default 1: vcan0; batch runs use one per worker)
set -euo pipefail
N="${1:-1}"
sudo modprobe vcan
for i in $(seq 0 $((N - 1))); do
  if ! ip link show "vcan$i" >/dev/null 2>&1; then
    sudo ip link add dev "vcan$i" type vcan
  fi
  sudo ip link set up "vcan$i"
done
ip -brief link show type vcan
