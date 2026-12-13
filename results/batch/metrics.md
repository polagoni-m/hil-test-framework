# Batch L01 (simulated units)

- Units tested: 200
- Results: {'FAIL': 13, 'PASS': 187}
- First-pass yield: 93.5 %
- Injected-defect units rejected: 13 of 13 (100.0 %)
- Defect-free units rejected: 0 of 187
- Test time per unit: mean 11.78 s, p95 13.36 s (host wall clock, 4 stations in parallel)

## Failure Pareto (first failing measurement)

| Failure | Units | Cumulative % |
|---|---|---|
| oc_trip_time_ms | 5 | 38.5 |
| speed_rise_ms | 3 | 61.5 |
| no_load_current_120rpm | 2 | 76.9 |
| vm_sense_error_pct | 2 | 92.3 |
| locked_rotor_current | 1 | 100.0 |

## Injected defects

| Serial | Defect | Result | First failure |
|---|---|---|---|
| MCL01-0015 | ilim_resistor_too_large | FAIL | oc_trip_time_ms |
| MCL01-0060 | sense_amp_wrong_gain_variant | FAIL | locked_rotor_current |
| MCL01-0063 | tight_gearbox | FAIL | no_load_current_120rpm |
| MCL01-0078 | ilim_resistor_too_large | FAIL | oc_trip_time_ms |
| MCL01-0086 | ilim_resistor_too_large | FAIL | oc_trip_time_ms |
| MCL01-0092 | wrong_encoder_cpr | FAIL | speed_rise_ms |
| MCL01-0095 | ilim_resistor_too_large | FAIL | oc_trip_time_ms |
| MCL01-0098 | vm_divider_wrong_resistor | FAIL | vm_sense_error_pct |
| MCL01-0130 | vm_divider_wrong_resistor | FAIL | vm_sense_error_pct |
| MCL01-0135 | wrong_encoder_cpr | FAIL | speed_rise_ms |
| MCL01-0155 | tight_gearbox | FAIL | no_load_current_120rpm |
| MCL01-0165 | ilim_resistor_too_large | FAIL | oc_trip_time_ms |
| MCL01-0193 | wrong_encoder_cpr | FAIL | speed_rise_ms |

## Capability

| Measurement | Units | LSL | USL | n | Mean | Cpk | Ppk | Out of spec | Cpk w/o injected defects |
|---|---|---|---|---|---|---|---|---|---|
| supply_voltage | V | 11.9 | 12.1 | 200 | 12.00022 | 7.528 | 7.819 | 0 | 7.588 |
| idle_supply_current | A | None | 0.02 | 200 | 1e-05 | 31.6 | 31.199 | 0 | 32.493 |
| shell_latency_max_ms | ms | None | 250.0 | 200 | 22.7948 | 9.945 | 8.024 | 0 | 9.76 |
| vm_sense_error_pct | % | -2.0 | 2.0 | 200 | 0.17543 | 0.855 | 0.333 | 2 | 1.648 |
| uv_trip_voltage | V | 8.75 | 9.25 | 198 | 8.97286 | 1.942 | 1.957 | 0 | 1.907 |
| locked_rotor_current | A | 0.76 | 0.84 | 200 | 0.79741 | 1.552 | 0.386 | 1 | 3.447 |
| bus_current_sense_error_ma | mA | -12.0 | 12.0 | 200 | 0.2837 | 3.022 | 1.246 | 1 | 4.492 |
| armature_estimate_error_pct | % | -5.0 | 5.0 | 200 | 0.698 | 0.859 | 0.154 | 1 | 3.438 |
| speed_rise_ms | ms | 40.0 | 80.0 | 197 | 56.53299 | 3.471 | 1.047 | 1 | 6.811 |
| speed_overshoot_pct | % | None | 5.0 | 200 | 0.32477 | 12.759 | 2.199 | 1 | 58.976 |
| speed_settling_ms | ms | None | 200.0 | 197 | 123.02538 | 2.172 | 1.483 | 1 | 2.529 |
| speed_120rpm_dyno | rpm | 118.0 | 122.0 | 200 | 119.55315 | 0.615 | 0.142 | 3 | 15.448 |
| speed_estimate_error_rpm | rpm | -2.0 | 2.0 | 200 | 0.46315 | 0.496 | 0.141 | 3 | 2.655 |
| no_load_current_120rpm | A | 0.1 | 0.3 | 200 | 0.15341 | 1.003 | 0.637 | 2 | 1.246 |
| speed_under_load_dyno | rpm | 117.6 | 122.4 | 200 | 119.55513 | 0.775 | 0.178 | 3 | 19.62 |
| load_current_120rpm | A | 0.4 | 0.7 | 200 | 0.51031 | 1.73 | 1.163 | 2 | 2.139 |
| oc_trip_time_ms | ms | None | 3.0 | 195 | 1.14359 | 12.199 | 10.613 | 0 | 13.637 |
| oc_peak_current | A | None | 2.4 | 200 | 2.11834 | 1.089 | 0.885 | 0 | 1.378 |
| stall_trip_time_ms | ms | 480.0 | 540.0 | 195 | 501.7159 | 88.991 | 73.131 | 0 | 93.747 |
| can_telem_rate_hz | Hz | 98.0 | 102.0 | 195 | 100.0 | None | None | 0 | None |
| can_heartbeat_period_ms | ms | 98.0 | 102.0 | 195 | 100.0 | None | None | 0 | None |
| can_telem_vm_error_pct | % | -2.0 | 2.0 | 195 | 0.17613 | 0.841 | 0.33 | 2 | 1.627 |
| can_speed_tracking_rpm | rpm | 57.0 | 63.0 | 195 | 59.994 | 7.158 | 7.39 | 0 | 7.109 |
| watchdog_trip_time_ms | ms | 180.0 | 230.0 | 195 | 200.05128 | 73.131 | 9.333 | 0 | None |
| coast_speed_after_timeout | rpm | None | 5.0 | 195 | 0.0385 | 53.33 | 57.303 | 0 | 52.694 |
