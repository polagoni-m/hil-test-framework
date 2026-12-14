# UDS download into slot 2 on vcan: time and throughput

Measured 2026-12-14 04:13 UTC on Linux 6.18.58.1-microsoft-standard-WSL2 (x86_64) with `tools/run_uds_bench.py --can-if vcan_uds0 --reps 3 --out out/uds_eval/bench`.
Zephyr native_sim firmware, virtual CAN (vcan, no bit timing), python-can +
can-isotp + udsoncan tester. Each row: median of 3 downloads (erase, RequestDownload, TransferData x n, RequestTransferExit with CRC-32 read-back check).

| image | BS | STmin | transfer (median, min-max) | throughput | DUT clock | erase | frames | 500 kbit/s bus alone (computed) | STmin floor (computed) | CRC ok |
|---|---|---|---|---|---|---|---|---|---|---|
| 64 KiB | 0 | 0 ms | 0.180 s (0.174-0.200) | 355.0 KiB/s | 0.120 s | 0.404 s | 9412 | 2.090 s (30.6 KiB/s) | 0.000 s | 3/3 |
| 64 KiB | 8 | 0 ms | 1.777 s (1.760-1.782) | 36.0 KiB/s | 1.220 s | 0.418 s | 10575 | 2.348 s (27.3 KiB/s) | 0.000 s | 3/3 |
| 64 KiB | 8 | 1 ms | 11.271 s (11.269-11.543) | 5.7 KiB/s | 8.670 s | 0.428 s | 10575 | 2.348 s (27.3 KiB/s) | 8.175 s | 3/3 |
| 64 KiB | 8 | 5 ms | 50.082 s (49.019-50.502) | 1.3 KiB/s | 39.780 s | 0.392 s | 10575 | 2.348 s (27.3 KiB/s) | 40.875 s | 3/3 |
| 64 KiB | 32 | 0 ms | 0.497 s (0.496-0.498) | 128.8 KiB/s | 0.330 s | 0.413 s | 9690 | 2.151 s (29.8 KiB/s) | 0.000 s | 3/3 |
| 256 KiB | 0 | 0 ms | 0.700 s (0.698-0.702) | 365.6 KiB/s | 0.460 s | 1.690 s | 37625 | 8.353 s (30.6 KiB/s) | 0.000 s | 2/3 |
| 256 KiB | 8 | 0 ms | 6.601 s (6.564-7.007) | 38.8 KiB/s | 4.850 s | 1.635 s | 42278 | 9.386 s (27.3 KiB/s) | 0.000 s | 3/3 |
| 256 KiB | 8 | 1 ms | 45.233 s (44.940-45.339) | 5.7 KiB/s | 34.770 s | 1.605 s | 42278 | 9.386 s (27.3 KiB/s) | 32.702 s | 3/3 |
| 256 KiB | 32 | 0 ms | 1.898 s (1.818-1.907) | 134.9 KiB/s | 1.310 s | 1.613 s | 38739 | 8.600 s (29.8 KiB/s) | 0.000 s | 3/3 |

Transfer = RequestDownload request to RequestTransferExit response, host wall
clock. DUT clock = the same span on the firmware's simulated clock. Erase
includes the modelled 20 ms per 4 KiB block (CONFIG_MOTOR_UDS_ERASE_DELAY_MS).
The two computed columns are not measurements: frames x 111 bit at 500 kbit/s
(8-byte frames, no stuff bits) and consecutive-frame gaps x STmin.
STmin is applied by the tester (can-isotp) on the host clock. native_sim paces
its simulated clock to real time but falls behind when the host is busy, so
the DUT-clock column can come out below the STmin floor in the long runs.
Medians are over the downloads that passed; failed downloads are listed below.

- 256 KiB, BS 0, STmin 0 ms: 1 of 3 failed: `TransferData failed: no response within P2`
