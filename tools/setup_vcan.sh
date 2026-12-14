#!/usr/bin/env bash
# Create virtual SocketCAN interfaces for the simulated station.
#   tools/setup_vcan.sh [count] [prefix]
#     count   default 1; batch runs use one per worker
#     prefix  default vcan (vcan0, vcan1, ...); e.g. "vcan_uds" for vcan_uds0
set -euo pipefail
N="${1:-1}"
P="${2:-vcan}"
sudo modprobe vcan
for i in $(seq 0 $((N - 1))); do
  if ! ip link show "$P$i" >/dev/null 2>&1; then
    sudo ip link add dev "$P$i" type vcan
  fi
  sudo ip link set up "$P$i"
done
ip -brief link show type vcan
