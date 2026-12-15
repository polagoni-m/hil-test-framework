# J1939 sequence: 5 runs

| Run | Serial | Result | Duration |
|---|---|---|---|
| EOLSIM01-20261215T042825-41582c56 | MC-J1939-0001 | PASS | 36.8 s |
| EOLSIM01-20261215T042904-741f21d7 | MC-J1939-0002 | PASS | 36.8 s |
| EOLSIM01-20261215T042943-e5a7f037 | MC-J1939-0003 | PASS | 35.9 s |
| EOLSIM01-20261215T043022-fc26a935 | MC-J1939-0004 | PASS | 36.0 s |
| EOLSIM01-20261215T043100-476eb2df | MC-J1939-0005 | PASS | 36.9 s |

| Measurement | Runs passed | Min | Max | Text values | Limit |
|---|---|---|---|---|---|
| firmware_version | 5/5 |  |  | 0.1.0 | == 0.1.0  |
| fw_boot_claim_seen | 5/5 |  |  | yes | == yes  |
| fw_claimed_address | 5/5 |  |  | 0x80 | == 0x80  |
| fw_name_identity | 5/5 |  |  | 0x1a4b | == 0x1a4b  |
| fw_name_arbitrary | 5/5 |  |  | 0 | == 0  |
| eec1_period_mean_ms | 5/5 | 20 | 20 |  | >= 19.6 <= 20.4 ms |
| eec1_period_p99_dev_ms | 5/5 | 0.4229 | 0.7246 |  | <= 10 ms |
| vdc2_period_mean_ms | 5/5 | 10 | 10 |  | >= 9.8 <= 10.2 ms |
| vdc2_period_p99_dev_ms | 5/5 | 0.3128 | 0.5843 |  | <= 5 ms |
| ccvs1_period_mean_ms | 5/5 | 100 | 100 |  | >= 98 <= 102 ms |
| ccvs1_period_p99_dev_ms | 5/5 | 0.3956 | 2.075 |  | <= 50 ms |
| ebc1_period_mean_ms | 5/5 | 100 | 100 |  | >= 98 <= 102 ms |
| ebc1_period_p99_dev_ms | 5/5 | 0.4031 | 2.126 |  | <= 50 ms |
| veh_value_max_err_lsb | 5/5 | 0.4999 | 0.4999 |  | <= 0.5 LSB |
| veh_value_frames_compared | 5/5 | 1700 | 1701 |  | >= 1000 frames |
| veh_value_unmatched_frames | 5/5 | 0 | 0 |  | <= 0 frames |
| veh_dm1_healthy_dtc_count | 5/5 | 0 | 0 |  | >= 0 <= 0  |
| veh_dm1_healthy_lamps_on | 5/5 | 0 | 0 |  | >= 0 <= 0  |
| veh_dm1_rate_hz | 5/5 | 1 | 1 |  | >= 0.9 <= 1.1 Hz |
| veh_yaw_dtc_latency_s | 5/5 | 0.5101 | 0.5103 |  | >= 0 <= 1 s |
| veh_yaw_dtc | 5/5 |  |  | 1808/2 | == 1808/2  |
| veh_yaw_dtc_lamp_amber | 5/5 |  |  | 1 | == 1  |
| veh_vdc2_yaw_error_indicator | 5/5 |  |  | yes | == yes  |
| veh_yaw_dtc_cleared_s | 5/5 | 1.01 | 1.01 |  | >= 0 <= 2 s |
| fw_status_period_mean_ms | 5/5 | 99.93 | 100 |  | >= 99 <= 101 ms |
| fw_status_period_max_dev_ms | 5/5 | 4.19 | 7.927 |  | <= 10 ms |
| fw_status_supply_error_v | 5/5 | 0 | 0 |  | <= 0.1 V |
| fw_dm1_period_mean_ms | 5/5 | 999.1 | 1001 |  | >= 990 <= 1010 ms |
| fw_dm1_healthy_dtc_count | 5/5 | 0 | 0 |  | >= 0 <= 0  |
| fw_dm1_healthy_lamps_on | 5/5 | 0 | 0 |  | >= 0 <= 0  |
| fw_soft_cmdt_data | 5/5 |  |  | match | == match  |
| fw_request_response_ms | 5/5 | 0.1524 | 0.6982 |  | >= 0 <= 200 ms |
| fw_soft_bam_data | 5/5 |  |  | match | == match  |
| fw_bam_gap_min_ms | 5/5 | 48.32 | 50.28 |  | >= 48 ms |
| fw_bam_gap_max_ms | 5/5 | 51.74 | 53.54 |  | <= 200 ms |
| fw_ci_data | 5/5 |  |  | match | == match  |
| fw_nack_control | 5/5 |  |  | 1 | == 1  |
| py_bam_gap_min_ms | 5/5 | 50.03 | 50.11 |  | >= 50 ms |
| py_bam_gap_max_ms | 5/5 | 50.19 | 50.24 |  | <= 200 ms |
| py_bam_data | 5/5 |  |  | match | == match  |
| fw_uv_dm1_latency_ms | 5/5 | -7.131 | 0.819 |  | >= -10 <= 50 ms |
| fw_uv_dtc | 5/5 |  |  | 168/1/1 | == 168/1/1  |
| fw_uv_lamp_amber | 5/5 |  |  | 1 | == 1  |
| fw_uv_lamp_red | 5/5 |  |  | 0 | == 0  |
| fw_dm11_ack | 5/5 |  |  | 0 | == 0  |
| fw_dm1_after_clear_dtcs | 5/5 |  |  | 0 | == 0  |
| fw_dm2_dtc | 5/5 |  |  | 168/1/1 | == 168/1/1  |
| fw_dm1_bam_dtcs | 5/5 |  |  | 168/1/2,520194/9/1 | == 168/1/2,520194/9/1  |
| fw_dm1_bam_lamp_amber | 5/5 |  |  | 1 | == 1  |
| fw_cmdt_after_loss_data | 5/5 |  |  | match | == match  |
| fw_cmdt_retransmits_delta | 5/5 |  |  | 1 | == 1  |
| fw_dt_after_abort | 5/5 |  |  | 0 | == 0  |
| fw_cmdt_aborted_rx_delta | 5/5 |  |  | 1 | == 1  |
| fw_t3_abort_reason | 5/5 |  |  | 3 | == 3  |
| fw_t3_abort_ms | 5/5 | 1248 | 1254 |  | >= 1248 <= 1300 ms |
| py_cmdt_1785_data | 5/5 |  |  | match | == match  |
| py_cmdt_1785_retransmit_requests | 5/5 |  |  | 1 | == 1  |
