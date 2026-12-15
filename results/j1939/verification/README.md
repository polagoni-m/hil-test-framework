# Independent verification, 2026-12-15

Done on fresh clones of both `j1939` branches, WSL2 Ubuntu 24.04, vcan,
with no other test or build running during the timing runs. The 1-minute
load average was 20.8 at the start of the baseline evaluation (decaying
from the DUT build that had just finished) and 2.5 at its end; 5.7 -> 2.6
for the evaluation after the fixes.

## Original firmware `c11a4c4`, original limits

`tools/j1939_evaluate.sh`, 5 runs: **2 of 5 runs passed**, matrix 13 PASS /
2 FAIL ([baseline_c11a4c4_repeats.md](baseline_c11a4c4_repeats.md)).
Failures: `fw_status_period_max_dev_ms` 11.98 ms (limit 10) and
`fw_t3_abort_ms` 1247 ms (limit 1248), both mapped from the heartbeat. An
earlier attempt of the same verification (data not kept) gave 3 of 5.

## Ground truth on the firmware clock

An instrumented build printed `k_uptime_ticks()` (10 us) after every J1939
send. 20 s idle, 30 global requests for SOFT (30 BAMs, 150 gaps) and 5
unanswered RTS; not committed (printk in `send_frame*`).

| Firmware | Status period max \|dev\| | BAM gaps < 50 ms | Smallest BAM gap | T3 (RTS -> Abort) |
|---|---|---|---|---|
| `c11a4c4` | 1.02 ms | 15 of 150 | 49.49 ms | 1250.36..1250.52 ms (earlier probe: 1249.31..1250.47) |
| `4586ef0` | 1.02 ms | 0 of 150 | 50.50 ms | 1251.04..1251.70 ms |

So the firmware's status timing was fine and the 12 ms came from the
heartbeat mapping, while the BAM gap was really up to 0.51 ms short of
50 ms: the next packet was timed from the truncated millisecond uptime.

## After the fixes (`4586ef0`, limits on the firmware's timing record)

5 runs, 5 passed, 16 / 16 requirements: [../summary.json](../summary.json),
[../repeats.md](../repeats.md).
