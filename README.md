# hil-test-framework

[![CI](https://github.com/polagoni-m/hil-test-framework/actions/workflows/ci.yml/badge.svg)](https://github.com/polagoni-m/hil-test-framework/actions/workflows/ci.yml)

An end-of-line (EOL) test-station framework in Python: SCPI instrument
automation (simulated instruments via pyvisa-sim), a pytest-based test
sequencer with a limits file, SQLite logging and HTML reports, run against
the [motor-controller-firmware](https://github.com/polagoni-m/motor-controller-firmware)
running on Zephyr `native_sim`, a UDS (ISO 14229) diagnostic sequence over
ISO-TP on virtual CAN (python-can, can-isotp, udsoncan) with a firmware
download into the second image slot, plus batch statistics (yield, Pareto,
Cpk, SPC), Weibull life analysis and an FMEA worksheet generator.

![Simulated 200-unit batch on 4 parallel stations](results/demo_batch.gif)

*Replay of the simulated 200-unit batch from its SQLite database: running
yield, failure Pareto and an I-MR chart. Rendered by
[tools/make_demo_gif.py](tools/make_demo_gif.py) from
[results/batch/batch.sqlite](results/batch/batch.sqlite).*

**What this is and is not.** The device under test is real firmware (the
same C code as the STM32G474 build) running on Zephyr's `native_sim` POSIX
target against its built-in motor/H-bridge plant model. The power supply,
DMM and dynamometer are pyvisa-sim instruments whose readings are fed from
that plant. No real instruments were connected and nothing here was run on
hardware. The life-test data is synthetic (a wear model defined in this
repo), and the unit-to-unit tolerances and defect rates are assumptions.

## Contents

- [Architecture](#architecture)
- [How to run](#how-to-run)
- [The EOL test plan](#the-eol-test-plan)
- [UDS diagnostics over CAN](#uds-diagnostics-over-can)
- [Results](#results)
- [Design decisions and trade-offs](#design-decisions-and-trade-offs)
- [Limitations](#limitations)
- [Next steps](#next-steps)

## Architecture

```mermaid
flowchart LR
  subgraph seq["Test sequencer (pytest plugin)"]
    T["eol_tests/test_motor_controller_eol.py<br/>11 steps"] --> L["limits engine<br/>config/limits/*.yaml"]
    L --> DB[("SQLite<br/>runs / steps / measurements")]
    L --> R["HTML reports<br/>per run + batch summary"]
  end
  subgraph inst["Instrument layer (SCPI over PyVISA)"]
    PSU["PowerSupply"]
    DMM["Multimeter"]
    DYN["Dynamometer"]
  end
  subgraph dut["DUT interface"]
    SH["ShellClient<br/>(stdin/stdout or serial)"]
    CAN["CanLink<br/>(SocketCAN vcan)"]
    UDS["UdsTester<br/>(can-isotp + udsoncan)"]
  end
  T --> inst
  T --> dut
  inst -- "@sim backend<br/>(pyvisa-sim YAML)" --> BENCH["SimulatedBench<br/>wires instruments to the plant"]
  BENCH -- "fixture shell: vm / load / lock / truth" --> FW
  SH --> FW["P1 firmware on Zephyr native_sim<br/>+ eol_fixture module"]
  CAN --> FW
  UDS -- "ISO-TP 0x7E0 / 0x7E8" --> FW
  U["uds_tests/test_uds_sequence.py<br/>14 steps"] --> L
  U --> UDS
  BATCH["tools/run_batch.py<br/>N units x varied plant params"] --> seq
  DB --> AN["analysis: yield, Pareto,<br/>Cpk/Ppk, I-MR SPC"]
  LIFE["tools/run_lifetest.py<br/>synthetic wear + EOL re-test"] --> WB["Weibull MLE<br/>interval censoring"]
  FMEA["config/fmea/*.yaml"] --> FW2["FMEA worksheet<br/>RPN, EOL coverage"]
```

| Layer | Code | Notes |
|---|---|---|
| Instruments | [hilstation/instruments/](hilstation/instruments/) | `ScpiInstrument` base (writes check `SYST:ERR?`), `PowerSupply`, `Multimeter`, `Dynamometer`. Resource strings come from the station YAML, so `@sim` and a real VISA backend use the same code. |
| Simulated instruments | [hilstation/sim/instruments.yaml](hilstation/sim/instruments.yaml), [hilstation/sim/bench.py](hilstation/sim/bench.py) | pyvisa-sim definitions. Before each `MEAS?`, the bench reads the plant's true values from the DUT fixture, adds instrument noise and sets them through a `SIM:` backdoor command (logged separately from the SCPI transcript). |
| DUT | [hilstation/dut/](hilstation/dut/) | Launches `zephyr.exe` with per-unit plant options, talks to the firmware shell (with a sync-token framing so replies cannot be mismatched) and records CAN frames with python-can. [uds_tester.py](hilstation/dut/uds_tester.py) is the UDS client: can-isotp for ISO-TP, udsoncan for typed services, raw requests for the negative tests. |
| Fixture firmware module | [firmware/eol_fixture/](firmware/eol_fixture/) | Out-of-tree Zephyr module built with the pinned firmware: per-unit plant parameters via `-eol_*` command-line options (link-time `--wrap` of `plant_default_params`), and a `fixture` shell command for supply voltage, load torque, rotor lock, ground-truth readout and a 10 kHz capture buffer (scope stand-in). |
| Sequencer | [hilstation/pytest_plugin.py](hilstation/pytest_plugin.py), [hilstation/limits.py](hilstation/limits.py) | Station and DUT fixtures, `measure(name, value)` against the limits file, retries per step, abort on critical failure, run IDs, SQLite + HTML. |
| Analysis | [hilstation/analysis/](hilstation/analysis/) | Cpk/Ppk, I-MR charts, Pareto, Weibull MLE with interval and right censoring, FMEA. |

The firmware is a git submodule (pinned at a commit with its UDS server;
the UDS results below were produced with firmware commit `77ae5d5`, and the
only server change since then, an ECUReset no longer ending a running
security-access lockout, is not exercised by the sequence; the EOL batch
and life-test results were produced with the earlier pin `2da67fc`, before
UDS existed) and is not modified; everything station-specific is added at build time
(`EXTRA_ZEPHYR_MODULES`, `EXTRA_CONF_FILE`, a devicetree overlay that points
the CAN controller at a host SocketCAN interface).

## How to run

Tested on Ubuntu 24.04 with Python 3.12. Host packages: the Zephyr
[getting-started dependencies](https://docs.zephyrproject.org/latest/develop/getting_started/index.html)
(cmake, ninja, dtc, ...) plus `gcc-multilib`, because `native_sim` builds a
32-bit host executable (the DUT is compiled with the host gcc; Zephyr's
toolchain variant is `host`).

```bash
sudo apt install cmake ninja-build device-tree-compiler gcc-multilib g++-multilib python3-venv
git clone --recursive https://github.com/polagoni-m/hil-test-framework.git
cd hil-test-framework
python3 -m venv .venv && . .venv/bin/activate
pip install -e .

# Zephyr workspace for the firmware (or set ZEPHYR_BASE to an existing one
# at the revision pinned in external/motor-controller-firmware/west.yml)
pip install west
west init -l external/motor-controller-firmware && (cd external && west update)
pip install -r external/zephyr/scripts/requirements-base.txt

firmware/build_dut.sh             # -> build/dut/zephyr/zephyr.exe
sudo tools/setup_vcan.sh 4        # vcan0..vcan3 for the CAN tests (optional)
                                  # (tools/setup_vcan.sh 1 vcan_uds -> vcan_uds0)
```

Then:

```bash
python -m pytest                                   # unit + native_sim integration tests
python -m pytest eol_tests --serial SN0001 -v      # one unit through the EOL sequence
python -m pytest uds_tests --serial SN0001 -v      # UDS diagnostic sequence (needs vcan)
python tools/run_uds_bench.py --can-if vcan0       # download time / throughput matrix
tools/uds_evaluate.sh                              # regenerate results/uds/ (~8 min)
python tools/run_batch.py --units 200 --workers 4  # simulated batch + analysis
python tools/run_lifetest.py --workers 4           # synthetic life test + Weibull fit
python tools/make_fmea.py --batch-db out/batch/batch.sqlite
tools/evaluate.sh                                  # regenerate all of results/ (~20 min)
```

Without vcan interfaces the CAN steps are skipped and the integration tests
run the shell-only path; set `HIL_REQUIRE_CAN=1` to make missing CAN an error
(CI does), and `HIL_CAN_IF=<name>` to use another interface than vcan0.
`--can-if` does the same for a sequence run. To use real instruments, copy
[config/station_bench.example.yaml](config/station_bench.example.yaml), set
the VISA resource strings and pass `--station`; the drivers and sequence are
unchanged (this path was not exercised, since no instruments were available).

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) sets up the Zephyr
workspace and SDK, builds the DUT, creates vcan interfaces, runs the test
suite, a nominal EOL run, the UDS sequence plus a short download-timing run
(only when vcan is available), a 6-unit batch and the FMEA, and re-fits the
committed life data against [results/lifetest/weibull_fit.json](results/lifetest/weibull_fit.json).
On the GitHub-hosted `ubuntu-24.04` runner the `vcan` module loads (from
`linux-modules-extra`), so CI runs the whole suite (104 tests at the last
local run), including the CAN and UDS integration tests, with
`HIL_REQUIRE_CAN=1`, and the nominal EOL run includes both CAN steps. If `vcan` cannot be loaded, the workflow prints a warning and
the CAN steps are skipped instead of failing. CI does not re-run the 200-unit
batch or the full life test (about 20 minutes); those numbers come from
`tools/evaluate.sh` runs.

## The EOL test plan

[eol_tests/test_motor_controller_eol.py](eol_tests/test_motor_controller_eol.py),
limits in [config/limits/motor_controller_eol.yaml](config/limits/motor_controller_eol.yaml).
Every limit carries a rationale tagged `[P1]` (the firmware's documented
behaviour or Kconfig), `[NOM]` (nominal plant value) or `[ENG]` (engineering
judgement, stated).

| # | Step | What it checks | Example limit |
|---|---|---|---|
| 1 | power_on | supply set to 12 V, idle current, calibration state | idle current < 20 mA |
| 2 | firmware_identity | version and board over the shell, no latched faults | version = 0.1.0 |
| 3 | shell_responsiveness | worst-case shell round trip over 20 commands | < 250 ms |
| 4 | supply_sense_and_undervoltage | VM sense vs DMM; ramp the supply down to find the UV trip, then recover | UV trip 9.0 V +-0.25 V |
| 5 | current_sense_locked_rotor | lock the rotor, 0.8 A current command; DMM current vs firmware current sense | 0.76-0.84 A |
| 6 | speed_step_response | 0 -> 120 rpm step, 10 kHz capture, rise / overshoot / settling | rise 40-80 ms, settling < 200 ms |
| 7 | load_regulation | dynamometer load 4 mN m, speed held | 117.6-122.4 rpm |
| 8 | overcurrent_trip | locked rotor at open-loop duty 0.6, trip time and peak current; critical | trip < 3 ms |
| 9 | stall_detection | locked rotor below the OC threshold | 480-540 ms |
| 10 | can_telemetry | TELEM rate, heartbeat period, lost frames, TELEM VM vs supply | 98-102 Hz |
| 11 | can_control_crc_and_watchdog | CAN speed command, 3 bad-CRC frames rejected, command-watchdog trip | watchdog 180-230 ms |

Timing measurements use the DUT clock (sample indices of the 10 kHz capture,
CAN uptime stamps), because `native_sim` runs at about 0.7x real time and
host timestamps would be wrong.

![Speed step from the nominal run](results/nominal_run/EOLSIM01-20261213T034537-28d6d525/speed_step.png)

## UDS diagnostics over CAN

[uds_tests/test_uds_sequence.py](uds_tests/test_uds_sequence.py), limits in
[config/limits/motor_controller_uds.yaml](config/limits/motor_controller_uds.yaml).
It runs on the same sequencer as the EOL plan (same options, SQLite, HTML
report with the limits file's title). The firmware runs on Zephyr
`native_sim` with its CAN controller on a host virtual CAN interface (vcan);
the tester is python-can + can-isotp (ISO 15765-2) + udsoncan, with raw
requests where udsoncan refuses to build a malformed one. Every response is
judged as a code (`pos`, `none` for a suppressed response, or the NRC), so
each positive and negative path is a line in the report.

| # | Step | What it checks |
|---|---|---|
| 1 | power_on | boot, firmware version |
| 2 | identity | DIDs 0xF195 version, 0xF18C serial (the station passes its serial to the unit), 0xF186 session |
| 3 | response_time | worst of 20 TesterPresent round trips against P2 = 50 ms |
| 4 | session_control | default / extended / programming transitions, 0x12, 0x13, 0x22, SPRMIB, unknown service 0x11 |
| 5 | read_all_dids | all 9 DIDs (speed, VM, current, faults, calibration, slot state, ...) against the supply and plant; 0x31, 0x13 |
| 6 | s3_session_timeout | TesterPresent keeps the extended session; S3 fall-back time on the DUT clock |
| 7 | security_access | 0x7F, 0x24, 0x12, 0x13, 0x35, 0x35, 0x36, 0x37, lockout time on the DUT clock, unlock, zero seed when unlocked |
| 8 | calibration_write | 0x7F, 0x33, 0x31 (read-only DID, out of range), 0x13, write + read back, 0x22 with the motor turning |
| 9 | routines | self-test (result record checked), 0x24, 0x12, 0x31, 0x7F |
| 10 | programming_session_inhibits_motion | 0x22 while turning; in programming, CAN speed commands are refused and the motor stays at rest |
| 11 | download_sequence_errors | 0x7F, 0x33, 0x70, 0x31 (DFI, address, size, ALFID), 0x13, 0x24, 0x78 count, 0x21 during an erase, 0x22, 0x73, 0x71, repeated block, CRC exit |
| 12 | download_64k_image | erase + 64 KiB download + CRC-32: 0x77 with the CRC, slot state valid, length and CRC in DID 0xF1A0, throughput |
| 13 | corrupted_image_rejected | one flipped bit after the CRC was computed: 0x72, slot state invalid |
| 14 | ecu_reset | 0x12, reset, then default session, calibration back to default, slot state unknown, no ISO-TP errors |

Security access uses the firmware's demonstration seed/key transform
(XOR / rotate / add); it is **not cryptographic**. Services, DIDs and NRCs
of the server are listed in the firmware's README.

**Results** ([results/uds/](results/uds/), from one run of
[tools/uds_evaluate.sh](tools/uds_evaluate.sh) on vcan_uds0):

- Sequence **PASS: 14 of 14 steps, 108 of 108 judged values**, 45.3 s.
  Report: [results/uds/sequence/MC-UDS-0001_EOLSIM01-20261214T040551-9e59405a.html](results/uds/sequence/MC-UDS-0001_EOLSIM01-20261214T040551-9e59405a.html),
  values: [measurements.csv](results/uds/sequence/measurements.csv),
  request/response trace: [uds_trace.txt](results/uds/sequence/EOLSIM01-20261214T040551-9e59405a/uds_trace.txt),
  summary: [summary.json](results/uds/sequence/summary.json).
- Services passing: 0x10, 0x11, 0x22, 0x27, 0x2E, 0x31, 0x34, 0x36, 0x37,
  0x3E. Negative response codes exercised and matched: 0x11, 0x12, 0x13,
  0x21, 0x22, 0x24, 0x31, 0x33, 0x35, 0x36, 0x37, 0x70, 0x71, 0x72, 0x73,
  0x7F, plus 0x78 (response pending) counted on the erase and the CRC check.
- TesterPresent round trip at most 2.9 ms; S3 5.02 s and security lockout
  10.01 s on the firmware clock (limits 5.0-5.2 s, 10.0-10.3 s).
- 64 KiB download in the sequence: 1.795 s, 35.6 KiB/s, 17 blocks of 4000
  bytes, CRC 0x490F3EA2 echoed and stored.

Download time and throughput
([results/uds/throughput/throughput.md](results/uds/throughput/throughput.md);
median of 3 downloads, RequestDownload to the RequestTransferExit response
including the server's read-back CRC check, host wall clock; the ISO-TP
block size and STmin are the ones the server announces in its flow-control
frames):

| Image | BS / STmin | Time | Throughput | 500 kbit/s bus alone (computed) |
|---|---|---|---|---|
| 64 KiB | 8 / 0 ms (default) | 1.777 s | 36.0 KiB/s | 2.348 s |
| 256 KiB | 8 / 0 ms (default) | 6.601 s | 38.8 KiB/s | 9.386 s |
| 64 KiB | 32 / 0 ms | 0.497 s | 128.8 KiB/s | 2.151 s |
| 256 KiB | 32 / 0 ms | 1.898 s | 134.9 KiB/s | 8.600 s |
| 64 KiB | 0 / 0 ms | 0.180 s | 355.0 KiB/s | 2.090 s |
| 256 KiB | 0 / 0 ms | 0.700 s (2 of 3 passed) | 365.6 KiB/s | 8.353 s |
| 64 KiB | 8 / 1 ms | 11.271 s | 5.7 KiB/s | 2.348 s |
| 256 KiB | 8 / 1 ms | 45.233 s | 5.7 KiB/s | 9.386 s |
| 64 KiB | 8 / 5 ms | 50.082 s | 1.3 KiB/s | 2.348 s |

![UDS download throughput](results/uds/throughput/throughput.png)

What the numbers say: vcan has no bit timing, so at STmin 0 the transfer
is faster than a real 500 kbit/s bus could carry it (last column: frame
count x 111 bit, no stuff bits; computed, not measured). The block size
sets the number of flow-control round trips through the firmware's ISO-TP
stack, which dominates at BS 8. BS 0 removes receiver flow control: one of
the three 256 KiB downloads lost a frame and the TransferData request got
no response (the firmware counted one ISO-TP receive error), which is why
the server announces BS 8. Any non-zero STmin dominates (the tester sleeps
between consecutive frames on the host clock).

## Results

All numbers below come from one run of `tools/evaluate.sh` (with the
earlier firmware pin `2da67fc`), except the test suite, which was re-run
with the UDS firmware; the files are committed under [results/](results/).

**Test suite.** 104 tests passed (96 unit tests, 8 integration tests against
the native_sim firmware with CAN, including the full EOL and UDS sequences),
71.3 s: [results/tests/pytest_output.txt](results/tests/pytest_output.txt).
Weibull and Cpk math are checked against reference values (values from the `reliability`
package and hand-computed cases) in [tests/test_weibull.py](tests/test_weibull.py)
and [tests/test_spc.py](tests/test_spc.py).

**Nominal unit.** All 11 steps passed in 11.8 s: rise time 56 ms,
overshoot 0.27 %, settling 125 ms, OC trip 1.1 ms at 2.13 A peak, stall trip
501.8 ms, TELEM 100 Hz, watchdog trip 200 ms, matching the firmware's own SIL
results. Report:
[results/nominal_run/MC-NOMINAL-0001_EOLSIM01-20261213T034537-28d6d525.html](results/nominal_run/MC-NOMINAL-0001_EOLSIM01-20261213T034537-28d6d525.html),
values: [results/nominal_run/measurements.csv](results/nominal_run/measurements.csv).

**Simulated batch L01 (200 units).** Each unit gets its own plant
parameters drawn from [config/variation.yaml](config/variation.yaml)
(winding R, L, Ke, inertia, friction, DRV8871 current limit, sense gain and
offset, VM divider ratio), and 5 kinds of gross defects are injected at an
assumed 1-1.5 % rate each. Summary: [results/batch/metrics.md](results/batch/metrics.md),
[results/batch/summary.html](results/batch/summary.html).

| Metric | Value | Source |
|---|---|---|
| First-pass yield | 93.5 % (187 pass / 13 fail) | [metrics.json](results/batch/metrics.json) |
| Injected-defect units rejected | 13 of 13 | [metrics.md](results/batch/metrics.md) |
| Defect-free units rejected (false rejects) | 0 of 187 | [metrics.md](results/batch/metrics.md) |
| Test time per unit | mean 11.78 s, p95 13.36 s (host clock, 4 stations in parallel) | [metrics.json](results/batch/metrics.json), [test_time.png](results/batch/plots/test_time.png) |
| Longest steps | speed_step 2.45 s, can_control 2.42 s, undervoltage ramp 1.66 s | [metrics.json](results/batch/metrics.json) |

Failure Pareto (first failing measurement): oc_trip_time_ms 5,
speed_rise_ms 3, no_load_current_120rpm 2, vm_sense_error_pct 2,
locked_rotor_current 1 ([pareto.png](results/batch/plots/pareto.png)). Each
injected defect failed at the measurement expected for it (for example a
too-large R_ILIM shows up as a missing OC trip, a wrong encoder as a
rise-time failure).

Capability (Cpk, defect-free units, from
[capability.csv](results/batch/capability.csv)). Cpk uses the within
sigma from the moving range (MR-bar / 1.128) over units in test order; Ppk,
with the overall sample standard deviation, is in the same file. Both
columns below are Cpk; "all units" includes the injected-defect units:

| Measurement | Limits | Cpk | Cpk all units |
|---|---|---|---|
| vm_sense_error_pct | +-2 % | 1.65 | 0.86 |
| uv_trip_voltage | 8.75-9.25 V | 1.91 | 1.94 |
| locked_rotor_current | 0.76-0.84 A | 3.45 | 1.55 |
| speed_rise_ms | 40-80 ms | 6.81 | 3.47 |
| speed_settling_ms | < 200 ms | 2.53 | 2.17 |
| no_load_current_120rpm | 0.10-0.30 A | 1.25 | 1.00 |
| load_current_120rpm | 0.40-0.70 A | 2.14 | 1.73 |
| oc_peak_current | < 2.4 A | 1.38 | 1.09 |
| oc_trip_time_ms | < 3 ms | 13.6 | 12.2 |

Lowest-capability measurements are no-load current (Cpk 1.25, driven by the
assumed +-30 % friction tolerance) and OC peak current (1.38, driven by the
+-10 % I_TRIP tolerance). SPC: [spc_imr.png](results/batch/plots/spc_imr.png),
[capability_hist.png](results/batch/plots/capability_hist.png). Example
per-unit reports (one pass and one per failure type):
[results/batch/example_reports/](results/batch/example_reports/index.json).

**Life test (synthetic data).** 30 simulated units with a wear model
([config/lifetest.yaml](config/lifetest.yaml): gearbox friction and
winding resistance grow as a power law of operating hours, with a
unit-specific characteristic time drawn from a lognormal distribution). Every
250 h up to 5000 h, each unit's aged parameters are loaded into the firmware
plant and the station re-runs the load-test measurements with the EOL limits. A unit fails at the first inspection where it fails that check, so failures
are interval-censored. Fit by maximum likelihood with interval and right
censoring, 90 % Fisher-matrix bounds
([results/lifetest/weibull_fit.json](results/lifetest/weibull_fit.json)):

| Parameter | Estimate | 90 % CI |
|---|---|---|
| beta (shape) | 3.34 | 2.48-4.49 |
| eta (scale) | 4457 h | 4012-4952 h |
| B10 life | 2270 h | 1815-2839 h |

22 failures and 8 suspensions at 5000 h. beta > 1 indicates wear-out, which
is what the wear model was built to produce; the point of the exercise is the
censoring-aware fitting, not the numbers.
Plot: [weibull_probability.png](results/lifetest/plots/weibull_probability.png),
data: [inspections.csv](results/lifetest/inspections.csv).

**FMEA.** 18 failure modes for the board and firmware in
[config/fmea/motor_controller.yaml](config/fmea/motor_controller.yaml), each
with S/O/D and the EOL measurements that detect it. 15 of 18 are covered by
an EOL measurement; the 3 uncovered ones are also the highest RPN
(FM18 intermittent connector contact 168, FM16 bulk capacitor ESR 144, FM17
thermal-pad voids 144), which points at where the test plan would need
additions (vibration, ripple and thermal tests). Worksheet:
[results/fmea/fmea.html](results/fmea/fmea.html),
[fmea.csv](results/fmea/fmea.csv),
[fmea_summary.json](results/fmea/fmea_summary.json).

## Design decisions and trade-offs

- **Do not modify the DUT firmware.** Per-unit variation and the bench
  hooks live in a separate Zephyr module linked in at build time. The plant
  defaults are replaced with `-Wl,--wrap=plant_default_params`, so the
  firmware's own sources stay at the pinned commit.
- **Instruments read the plant, not a script.** pyvisa-sim only returns
  stored values, so the bench sets those values from the plant truth (plus
  noise) just before each measurement. The SCPI transcript is still exactly
  what would go to a real instrument; the `SIM:` backdoor writes are kept out
  of it.
- **A dynamometer instead of an electronic load.** For a motor controller
  the load that matters is shaft torque, so the third instrument is a
  SCPI-controlled dynamometer (torque setpoint, speed readback). The firmware
  capture buffer acts as the oscilloscope.
- **DUT-clock timing.** `native_sim` does not run in real time, so every
  timing limit is computed from DUT-side timestamps.
- **One process per station.** PyVISA's sim backend shares a session
  table, so the batch and life test run stations in separate processes,
  each with its own vcan interface.
- **Sequencer on pytest.** Steps are ordinary pytest tests; the plugin adds
  limits, retries, critical-step abort and logging. That keeps the sequence
  readable and lets the same tooling run unit tests and EOL runs.

## Limitations

- No hardware and no real instruments. Real VISA resources would go through
  the same drivers, but that path is untested, and real instruments would
  need settling times, ranges and timeouts tuned.
- The plant has no thermal model, no quiescent board current and no supply
  ripple, so the corresponding failure modes (FM16, FM17) cannot be
  detected here, and idle current reads near zero.
- Tolerances, defect rates and the wear model are assumptions, not data.
  Yield, Cpk and the Weibull parameters describe this simulation only.
- Runs are reproducible statistically but not bit-for-bit: parameter
  draws and instrument noise are seeded, but the station polls a firmware
  that runs at a wall-clock-dependent speed.
- The station is an ordinary (not real-time) host process: it paces the
  CAN commands and polls the firmware. Test time grows with host load
  (verdicts did not change in a re-run of the batch on a busy machine), and
  under very heavy
  CPU and disk load the CAN-watchdog and over-current steps can fail
  spuriously when the host misses its timing.
- RPN follows the AIAG 4th-edition S x O x D; the AIAG-VDA action-priority
  table is not implemented.
- UDS runs on vcan only: no bit timing, arbitration or error frames, so the
  download times are software-path figures (the computed 500 kbit/s column
  is the bus floor). The firmware has no bootloader, so the sequence checks
  that the image is written and verified in slot 2, not that it boots.
  ECUReset on native_sim re-initialises the application in place. Only
  physical addressing (0x7E0 / 0x7E8) and one security level are tested.

## Next steps

1. Connect a real bench supply and DMM through `station_bench.example.yaml`
   and run the electrical steps against the firmware on a NUCLEO-G474RE.
2. Add AIAG-VDA action priority to the FMEA and a ripple/thermal model to
   cover FM16 and FM17.
3. Gauge R&R study on the simulated measurements (repeat runs per unit) to
   separate measurement variation from unit variation.
4. UDS over a real CAN adapter (e.g. a USB-CAN interface at 500 kbit/s
   against the NUCLEO-G474RE build) to measure the download on a real bus,
   and functional addressing (0x7DF) in the sequence.

## License

MIT, see [LICENSE](LICENSE).
