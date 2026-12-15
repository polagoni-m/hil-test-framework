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
- [SAE J1939 on virtual CAN with a simulated haul truck](#sae-j1939-on-virtual-can-with-a-simulated-haul-truck)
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
the CAN controller at a host SocketCAN interface). On the `j1939` branch
the pin is firmware commit `ec2f302` (its `j1939` branch, which adds the
J1939 node); that branch has to be published to the firmware repository
before `git submodule update` resolves the pin.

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
python -m pytest j1939_tests --serial MC-J1939-0001 --can-if vcan0  # J1939 HIL sequence
CAN_IF=vcan0 tools/j1939_evaluate.sh               # regenerate results/j1939/ (5 runs)
tools/ci_local.sh                                  # the CI steps on a local vcan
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
(only when vcan is available), the J1939 unit tests, one J1939 HIL
sequence run and the traceability matrix, a 6-unit batch and the FMEA, and re-fits the
committed life data against [results/lifetest/weibull_fit.json](results/lifetest/weibull_fit.json).
On the GitHub-hosted `ubuntu-24.04` runner the `vcan` module loads (from
`linux-modules-extra`), so CI runs the whole suite (104 tests at the last
local run; 185 with the J1939 tests, see
[results/j1939/ci_local/](results/j1939/ci_local/)), including the CAN and UDS integration tests, with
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

## SAE J1939 on virtual CAN with a simulated haul truck

A J1939 layer on the same vcan setup, and a requirement-traced HIL
sequence in which a simulated 60 t haul-truck model acts as the engine and
brake controllers. The motor-controller firmware on `native_sim` is a third
J1939 node, and the station acts as the service tool. Everything runs on
SocketCAN `vcan` and in simulation. No truck, no real ECU and no physical
bus were involved.

### Where the J1939 code lives

| Part | Where | Why there |
|---|---|---|
| Firmware node (C) | [motor-controller-firmware `j1939` branch](https://github.com/polagoni-m/motor-controller-firmware/tree/j1939): `lib/j1939/`, `app/src/j1939_if.c` | The ECU side has to run in the firmware: address claim (SA 0x80), motor status PGN 65296 every 100 ms, DM1 every 1 s and on change from the fault manager, DM2/DM11, answers to requests (software and component identification, NACK), and BAM and RTS/CTS senders. It has no transport receiver: nothing it accepts is longer than 8 bytes, so an incoming RTS is refused with Connection Abort (reason 2). 25 Ztest cases cover the codec and transport. `motor j1939` also prints a timing record on the firmware clock (status period, BAM gaps, last T3). |
| Station stack (Python) | [hilstation/j1939/](hilstation/j1939/) | The test side: 29-bit ID and PDU1/PDU2 codec, parameter scaling, DM1/DM2, the BAM/CMDT transport with T1–T4 timeouts, a node on python-can, the firmware-clock mapping and trace output. A station needs its own stack anyway, both to check the firmware's and to stand in for nodes that are not there. |
| Plant | [hilstation/plant/](hilstation/plant/) | `haul_truck.py` is the dynamic bicycle model from vehicle-state-estimation-sysid (vendored unchanged). `truck_ecus.py` runs it in its own process and publishes EEC1 (20 ms), VDC2 (10 ms), CCVS1 and EBC1 (100 ms) and DM1 from SA 0x00 (engine) and 0x0B (brakes), with injectable sensor faults. |

Parameters used (scaling from public descriptions of the parameters):

| PGN | Parameter (SPN) | Resolution / offset |
|---|---|---|
| EEC1 61444 | engine speed (190) | 0.125 rpm/bit, 0 |
| EEC1 61444 | driver's demand / actual torque (512, 513) | 1 %/bit, −125 % |
| CCVS1 65265 | wheel-based vehicle speed (84) | 1/256 km/h/bit, 0 |
| EBC1 61441 | brake pedal position (521) | 0.4 %/bit, 0 |
| VDC2 61449 | steering wheel angle (1807) | 1/1024 rad/bit, −31.374 rad |
| VDC2 61449 | yaw rate (1808) | 1/8192 rad/s/bit, −3.92 rad/s |
| VDC2 61449 | lateral acceleration (1809) | 1/2048 m/s² per bit, −15.687 m/s² |
| VDC2 61449 | longitudinal acceleration (1810) | 0.1 m/s² per bit, −12.5 m/s² |
| MC_STATUS 65296 (proprietary B) | motor speed / current / supply voltage | 0.125 rpm, −4000 / 0.001 A, −32 / 0.05 V, 0 |

The full list with field positions is in [hilstation/j1939/params.py](hilstation/j1939/params.py)
and in the firmware's `docs/j1939.md`.

### Requirements and the sequence

[requirements/j1939_hil.yaml](requirements/j1939_hil.yaml) has 16
requirements. The first 15 and their limits were committed together with
the sequence (`a03314d`), after the first evaluation runs, so the history
cannot show that they came first; J1939-FW-009 and the timing-limit change
described below were added on 2026-12-15 by an independent verification.
[config/limits/j1939_hil.yaml](config/limits/j1939_hil.yaml)
holds one limit per measurement, and each rationale names its requirement.
The [j1939_tests/](j1939_tests/) sequence has 11 steps: power-on and address
claim; vehicle broadcast periods and decoded values against the model's own
values; an injected yaw-rate sensor offset and its DM1; firmware status and
DM1 periods; requests (RTS/CTS, BAM, NACK); an under-voltage DM1, DM11 and
DM2; two DTCs in one DM1 by BAM; the firmware's RTS/CTS with a lost packet,
a receiver abort and T3; a 1785-byte RTS/CTS transfer with a lost packet;
and, last, an address-claim conflict (defend against a higher NAME, lose to
a lower one, Cannot Claim).
[tools/j1939_trace_matrix.py](tools/j1939_trace_matrix.py) joins the
requirements with the sequencer database (every run), the pytest
requirement markers and the firmware Ztest results into
[results/j1939/traceability_matrix.md](results/j1939/traceability_matrix.md)
(also [html](results/j1939/traceability_matrix.html) and [csv](results/j1939/traceability_matrix.csv)).

### Results

From `tools/j1939_evaluate.sh` with 5 sequence runs
([results/j1939/summary.json](results/j1939/summary.json),
[repeats.md](results/j1939/repeats.md)):

- **Traceability: 16 requirements, 16 PASS, 0 FAIL, 0 NOT TESTED**, judged
  over all 5 runs. 5/5 runs passed. The reference run took 37.9 s with
  11/11 steps and 62/62 measurements passing. Firmware `ec2f302`
  (code as `4586ef0`), quiet host apart from the run itself.
- Station unit tests: 81 passed (codec, transport, clock mapping). Firmware:
  `motorctl.j1939` 25/25 Ztest cases.

| Measurement | Reference run | 5 runs (min..max) | Limit |
|---|---|---|---|
| EEC1 period, mean / p99 \|dev\| | 20.0008 / 0.643 ms | p99 0.643..1.18 ms | 19.6..20.4 / ≤ 10 ms |
| VDC2 period, mean / p99 \|dev\| | 10.0001 / 0.481 ms | p99 0.481..1.148 ms | 9.8..10.2 / ≤ 5 ms |
| Decoded value vs model, worst | 0.4999 LSB over 1700 frames | 0.4999 LSB | ≤ 0.5 LSB |
| Yaw-rate DTC (SPN 1808 FMI 2) set / cleared | 0.510 s / 1.010 s | 0.5103..0.5105 s / 1.01 s | ≤ 1 s / ≤ 2 s |
| Firmware status period, mean (mapped) / max \|dev\| (record) | 99.96 / 1.02 ms | max 1.02 ms | 99..101 / ≤ 10 ms |
| Firmware DM1 period, mean | 1000.54 ms | 997.3..1001 ms | 990..1010 ms |
| Firmware request → first response | 0.119 ms | 0.119..1.024 ms | ≤ 200 ms |
| Firmware under-voltage → DM1 (SPN 168 FMI 1) | −3.58 ms | −3.58..−2.23 ms | −10..50 ms |
| Firmware BAM packet gap, min / max (record) | 51.51 / 52.52 ms | min 51.51 ms | ≥ 50 / ≤ 200 ms |
| Station BAM packet gap, min / max | 50.09 / 50.27 ms | min 50.04..50.12 ms | ≥ 50 / ≤ 200 ms |
| Firmware T3 abort (no CTS, record) | 1250.43 ms | 1250..1251 ms | 1250..1300 ms |
| Address conflict: defended / Cannot Claim / answered on request | yes / yes / yes | 5/5 | yes |

"Record" values come from the firmware's own timing record (`motor j1939`,
microseconds on its clock). The other firmware times are mapped from the
heartbeat (see below). The vehicle and station times use the host's
monotonic clock.

Transport throughput on vcan (reference run, `key_info`): a 1785-byte
RTS/CTS transfer to the simulated engine with one lost packet took
0.0871 s (20,498 B/s, 1 retransmission request). The firmware's software
identification by RTS/CTS ran at 4,118.8 B/s. A 100-byte BAM (16 frames)
took 0.7528 s, set by the 50 ms packet spacing. vcan has no bit timing, so
these are software-path figures, not bus figures.

**Measurement notes.**
- `native_sim` runs at about 0.78× host time in the reference run
  (`fw_clock_rate`), and the rate drifts with host load. Firmware times
  are mapped from the 10 Hz heartbeat, which carries the uptime, with a
  least-squares line through the heartbeats within ±0.5 s. One line over
  a whole window left 13.6 ms RMS residual (`fw_clock_fit_residual_ms`).
- The mapping is not good enough for millisecond limits. On the original
  firmware (`c11a4c4`) and a quiet host, the verification's 5-run
  evaluation passed only 2 of 5 runs: status deviation up to 11.98 ms and
  T3 down to 1247 ms (mapped). An instrumented build of the same firmware
  printing its own send times measured a status deviation of at most
  1.02 ms and T3 of at least 1249.4 ms. In the reference run above the
  mapped status deviation was again 11.24 ms against 1.02 ms recorded.
- Since 2026-12-15 the status deviation, the firmware BAM gaps and T3 are
  therefore judged on the firmware's timing record, with the requirement's
  numbers and no allowance (BAM ≥ 50 ms instead of ≥ 48 ms, T3 ≥ 1250 ms
  instead of ≥ 1248 ms). The mapped values are still logged
  (`*_mapped_ms`). Means, the request response and the under-voltage
  latency are still mapped; they have wide margins.
- An earlier evaluation (not kept) interpolated between the two
  neighbouring heartbeats, and its firmware BAM gap minimum fell below the
  limit in some runs. That led to the local fit.

**Found by the sequence.**
- The firmware's BAM sender timed each packet from before a blocking send,
  so its gaps came out short of 50 ms on its own clock. It now times the next
  packet from the end of the send (firmware commit `caa17b1`, with a
  Ztest), and the station sender does the same.
- Found by the verification: the gap was still counted from the truncated
  millisecond uptime, so 15 of 150 gaps measured by an instrumented build
  lay between 49.49 and 50 ms, and T3 could end up to 1 ms early. Fixed in
  firmware `258b1a6` / `4586ef0` (rounded-up reference clock, two Ztests on
  a microsecond time base); the same build then measured 50.50 ms as the
  smallest gap.
- Found by the verification: after losing its address the firmware ignored
  a request for Address Claimed instead of answering Cannot Claim. Fixed in
  `4586ef0`; J1939-FW-009 and the last sequence step check the conflict.
- Under WSL2 the host wall clock was seen to step during runs. The
  station therefore converts kernel receive timestamps to
  `CLOCK_MONOTONIC` and counts any steps it sees
  (`tester_wall_clock_steps_seen`, 0 in the reference run).

### Running it

```bash
sudo tools/setup_vcan.sh 1                 # vcan0
python -m pytest tests/test_j1939_codec.py tests/test_j1939_tp.py tests/test_j1939_timing.py
python -m pytest j1939_tests --serial MC-J1939-0001 --can-if vcan0 -v
CAN_IF=vcan0 RUNS=5 tools/j1939_evaluate.sh  # regenerate results/j1939/
tools/ci_local.sh                          # the CI workflow's steps on a local vcan
```

The firmware pin for this branch is the `j1939` branch of
motor-controller-firmware (commit `ec2f302`; results/j1939/ was produced
with `4586ef0`, which differs from it only in documentation and
results). **That branch has to be
published to the firmware repository before `git submodule update` can
resolve this pin.**

### Local CI

[tools/ci_local.sh](tools/ci_local.sh) runs the CI workflow's steps on a
local vcan. The runs are kept in
[results/j1939/ci_local/](results/j1939/ci_local/). In each, the full
pytest suite passed 185 tests, the nominal EOL run passed 11, the UDS
sequence 14, and the J1939 unit tests 81.
- **First run: one failure.** In the J1939 sequence,
  `fw_status_period_max_dev_ms` was 12.50 ms against the ≤ 10 ms limit
  (J1939-FW-002). Another build was running on the same machine at the
  time. The data kept from that run cannot show whether the firmware sent
  late on its own clock or the heartbeat mapping was off. Over the five
  evaluation runs, the same value was 4.19..7.93 ms.
- **Unchanged re-run: every step passed**, with 6.77 ms for the same
  measurement.

- **Third run, after the verification's changes** (firmware `4586ef0`,
  status deviation judged on the firmware's timing record): every step
  passed, the J1939 sequence with 11 steps
  ([run3_after_fixes.log](results/j1939/ci_local/run3_after_fixes.log)).

The 10 ms limit was not changed. What changed is how the deviation is
measured: the verification showed that the heartbeat mapping alone can
report about 12 ms while the firmware's own record stays near 1 ms (see
the measurement notes above).

The matrix header names commit `e8bcb9a` because the evaluation ran on the
verification's uncommitted changes on top of it (test, limits,
requirement, node and collector); those files were committed unchanged
afterwards.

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
- J1939 runs on vcan only, between simulated nodes: no bit timing,
  arbitration, error frames or bus load, and no real J1939 ECU. The
  vehicle ECUs are a Python model of a haul truck, not a vehicle. The
  firmware has no transport receiver, and it does not delay its Cannot
  Claim answer pseudo-randomly. Firmware timing limits rely on the
  firmware's own timing record; the heartbeat mapping used for the other
  firmware times can be off by several milliseconds under host load.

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
