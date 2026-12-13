/*
 * End-of-line test fixture for the native_sim build of the motor
 * controller firmware.
 *
 * On a physical test station the fixture is hardware: a programmable
 * supply, a dynamometer/brake on the output shaft, meters wired to the
 * motor terminals, and a scope. On native_sim the "hardware" is the plant
 * model inside the firmware process, so this file exposes it to the
 * station through two channels:
 *
 *  1. native_sim command-line options (-eol_*) that override the plant's
 *     nominal parameters before it is initialised. The station uses them
 *     to give every simulated unit its own component values (winding
 *     resistance, torque constant, sense-amplifier gain, divider ratio,
 *     DRV8871 current limit, ...). Implemented by wrapping
 *     plant_default_params() at link time (-Wl,--wrap).
 *
 *  2. A 'fixture' shell command group:
 *       fixture params              effective plant parameters
 *       fixture truth               plant ground truth (what bench meters see)
 *       fixture vm <V>              supply voltage seen by the board
 *       fixture load <N m>          load torque at the motor shaft
 *       fixture lock <0|1>          locked rotor (brake engaged)
 *       fixture capture <n> [dec]   start recording n control-loop samples,
 *                                   one every <dec> ticks (10 kHz tick)
 *       fixture dump                print the finished capture as CSV
 *       fixture sync <token>        print "sync <token>" (command framing)
 *
 * Copyright (c) 2026 polagoni-m
 * SPDX-License-Identifier: MIT
 */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include <cmdline.h>
#include <posix_native_task.h>
#include <zephyr/kernel.h>
#include <zephyr/shell/shell.h>
#include <zephyr/sys/atomic.h>

#include "hal_sim.h"
#include "motor.h"

/* ---------------------------------------------------------------------- */
/* 1. Per-unit plant parameters from the command line                      */
/* ---------------------------------------------------------------------- */

static struct {
	double r_motor;
	double l;
	double ke; /* applied to Ke and Kt together (same constant in SI) */
	double j;
	double b;
	double tc;
	double i_trip;
	double isense_gain;
	double isense_offset_v;
	double vdiv_ratio;
	double adc_noise_lsb;
	double vm;
	double gear_ratio;
	int32_t enc_cpr;
	uint32_t seed;
} opt;

static int n_overrides;

static void eol_add_options(void)
{
	static struct args_struct_t options[] = {
		{.option = "eol_r_motor", .name = "ohm", .type = 'd', .dest = &opt.r_motor,
		 .descript = "plant winding resistance"},
		{.option = "eol_l", .name = "H", .type = 'd', .dest = &opt.l,
		 .descript = "plant winding inductance"},
		{.option = "eol_ke", .name = "Vs/rad", .type = 'd', .dest = &opt.ke,
		 .descript = "plant back-EMF / torque constant"},
		{.option = "eol_j", .name = "kgm2", .type = 'd', .dest = &opt.j,
		 .descript = "plant inertia"},
		{.option = "eol_b", .name = "Nms", .type = 'd', .dest = &opt.b,
		 .descript = "plant viscous friction"},
		{.option = "eol_tc", .name = "Nm", .type = 'd', .dest = &opt.tc,
		 .descript = "plant Coulomb friction"},
		{.option = "eol_i_trip", .name = "A", .type = 'd', .dest = &opt.i_trip,
		 .descript = "DRV8871 current-regulation threshold"},
		{.option = "eol_isense_gain", .name = "V/A", .type = 'd',
		 .dest = &opt.isense_gain, .descript = "current-sense gain"},
		{.option = "eol_isense_offset", .name = "V", .type = 'd',
		 .dest = &opt.isense_offset_v, .descript = "current-sense output offset"},
		{.option = "eol_vdiv_ratio", .name = "ratio", .type = 'd',
		 .dest = &opt.vdiv_ratio, .descript = "VM divider ratio"},
		{.option = "eol_adc_noise", .name = "LSB", .type = 'd',
		 .dest = &opt.adc_noise_lsb, .descript = "ADC noise sigma"},
		{.option = "eol_vm", .name = "V", .type = 'd', .dest = &opt.vm,
		 .descript = "supply voltage at power-on"},
		{.option = "eol_gear_ratio", .name = "ratio", .type = 'd',
		 .dest = &opt.gear_ratio, .descript = "plant gear ratio"},
		{.option = "eol_enc_cpr", .name = "counts", .type = 'i', .dest = &opt.enc_cpr,
		 .descript = "plant encoder counts per motor rev"},
		{.option = "eol_seed", .name = "n", .type = 'u', .dest = &opt.seed,
		 .descript = "plant noise seed"},
		ARG_TABLE_ENDMARKER,
	};

	native_add_command_line_opts(options);
}

NATIVE_TASK(eol_add_options, PRE_BOOT_1, 20);

static void set_if(double *dst, double v)
{
	if (!isnan(v)) {
		*dst = v;
		n_overrides++;
	}
}

void __real_plant_default_params(struct plant_params *p);

void __wrap_plant_default_params(struct plant_params *p)
{
	__real_plant_default_params(p);
	n_overrides = 0;
	set_if(&p->r_motor, opt.r_motor);
	set_if(&p->l, opt.l);
	set_if(&p->ke, opt.ke);
	set_if(&p->kt, opt.ke);
	set_if(&p->j, opt.j);
	set_if(&p->b, opt.b);
	set_if(&p->tc, opt.tc);
	set_if(&p->i_trip, opt.i_trip);
	set_if(&p->isense_gain, opt.isense_gain);
	set_if(&p->isense_offset_v, opt.isense_offset_v);
	set_if(&p->vdiv_ratio, opt.vdiv_ratio);
	set_if(&p->adc_noise_lsb, opt.adc_noise_lsb);
	set_if(&p->vm, opt.vm);
	set_if(&p->gear_ratio, opt.gear_ratio);
	if (opt.enc_cpr != INT32_MAX) {
		p->enc_cpr = opt.enc_cpr;
		n_overrides++;
	}
	if (opt.seed != UINT32_MAX) {
		p->seed = opt.seed;
		n_overrides++;
	}
}

/* ---------------------------------------------------------------------- */
/* 2. Triggered capture of the control loop                                */
/* ---------------------------------------------------------------------- */

struct cap_sample {
	uint32_t tick;
	float i_ref;
	float i_hat;
	float i_bus;
	float duty;
	float w_ref;
	float omega;
	float vm;
	float rpm_true;
	float i_true;
	uint8_t mode;
	uint8_t faults;
};

static struct cap_sample cap_buf[CONFIG_EOL_FIXTURE_CAPTURE_LEN];
static uint32_t cap_len;
static uint32_t cap_dec;
static uint32_t cap_phase;
static atomic_t cap_count;
static atomic_t cap_armed;

static void cap_probe(const struct motor_probe_sample *s)
{
	if (!atomic_get(&cap_armed)) {
		return;
	}
	if (cap_phase++ % cap_dec != 0U) {
		return;
	}
	const atomic_val_t n = atomic_get(&cap_count);

	if ((uint32_t)n >= cap_len) {
		atomic_clear(&cap_armed);
		return;
	}
	struct sim_truth t;

	sim_get_truth(&t);
	cap_buf[n] = (struct cap_sample){
		.tick = s->tick,
		.i_ref = s->i_ref,
		.i_hat = s->i_hat,
		.i_bus = s->i_bus,
		.duty = s->duty,
		.w_ref = s->w_ref,
		.omega = s->omega,
		.vm = s->vm,
		.rpm_true = (float)t.rpm_out,
		.i_true = (float)t.i,
		.mode = s->mode,
		.faults = s->faults,
	};
	atomic_inc(&cap_count);
	if ((uint32_t)n + 1U >= cap_len) {
		atomic_clear(&cap_armed);
	}
}

/* ---------------------------------------------------------------------- */
/* Shell                                                                   */
/* ---------------------------------------------------------------------- */

static int parse_double(const struct shell *sh, const char *s, double *out)
{
	char *end;
	const double v = strtod(s, &end);

	if (end == s || *end != '\0') {
		shell_error(sh, "not a number: %s", s);
		return -EINVAL;
	}
	*out = v;
	return 0;
}

static int cmd_truth(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	struct sim_truth t;

	sim_get_truth(&t);
	shell_print(sh,
		    "truth t=%.6f i=%.5f rpm=%.4f ibus=%.5f vterm=%.5f vm=%.4f load=%.6f "
		    "itrip=%d",
		    t.t, t.i, t.rpm_out, t.i_bus, t.v_term, t.vm, t.tau_load, t.itrip ? 1 : 0);
	return 0;
}

static int cmd_params(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	struct plant_params p;

	/* The wrapped function returns exactly what hal_init() used. */
	__wrap_plant_default_params(&p);
	shell_print(sh,
		    "params r_motor=%.5f l=%.6g ke=%.6g j=%.6g b=%.6g tc=%.6g i_trip=%.4f "
		    "isense_gain=%.5f isense_offset=%.5f vdiv_ratio=%.6f adc_noise=%.3f "
		    "gear_ratio=%.3f enc_cpr=%d seed=%u overrides=%d",
		    p.r_motor, p.l, p.ke, p.j, p.b, p.tc, p.i_trip, p.isense_gain,
		    p.isense_offset_v, p.vdiv_ratio, p.adc_noise_lsb, p.gear_ratio,
		    (int)p.enc_cpr, (unsigned int)p.seed, n_overrides);
	return 0;
}

static int cmd_vm(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	double v;

	if (parse_double(sh, argv[1], &v) != 0) {
		return -EINVAL;
	}
	if (v < 0.0 || v > 40.0) {
		shell_error(sh, "out of range");
		return -EINVAL;
	}
	sim_set_vm(v);
	shell_print(sh, "ok");
	return 0;
}

static int cmd_load(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	double v;

	if (parse_double(sh, argv[1], &v) != 0) {
		return -EINVAL;
	}
	sim_set_load(v);
	shell_print(sh, "ok");
	return 0;
}

static int cmd_lock(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	sim_set_locked(strcmp(argv[1], "0") != 0);
	shell_print(sh, "ok");
	return 0;
}

static int cmd_capture(const struct shell *sh, size_t argc, char **argv)
{
	const long n = strtol(argv[1], NULL, 10);
	const long dec = (argc > 2) ? strtol(argv[2], NULL, 10) : 1;

	if (n <= 0 || n > CONFIG_EOL_FIXTURE_CAPTURE_LEN || dec <= 0) {
		shell_error(sh, "n must be 1..%d, dec >= 1", CONFIG_EOL_FIXTURE_CAPTURE_LEN);
		return -EINVAL;
	}
	atomic_clear(&cap_armed);
	cap_len = (uint32_t)n;
	cap_dec = (uint32_t)dec;
	cap_phase = 0U;
	atomic_set(&cap_count, 0);
	motor_set_probe(cap_probe);
	atomic_set(&cap_armed, 1);
	shell_print(sh, "armed %ld x %ld", n, dec);
	return 0;
}

static int cmd_dump(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	const uint32_t n = (uint32_t)atomic_get(&cap_count);

	if (atomic_get(&cap_armed)) {
		shell_error(sh, "busy %u/%u", n, cap_len);
		return -EBUSY;
	}
	shell_print(sh, "cap_begin n=%u dec=%u", n, cap_dec);
	for (uint32_t k = 0; k < n; k++) {
		const struct cap_sample *c = &cap_buf[k];

		shell_print(sh, "cap,%u,%u,%u,%.4f,%.4f,%.4f,%.4f,%.3f,%.3f,%.3f,%.3f,%.4f", c->tick,
			    c->mode, c->faults, (double)c->i_ref, (double)c->i_hat,
			    (double)c->i_bus, (double)c->duty, (double)c->w_ref,
			    (double)c->omega, (double)c->vm, (double)c->rpm_true,
			    (double)c->i_true);
	}
	shell_print(sh, "cap_end");
	return 0;
}

static int cmd_sync(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	shell_print(sh, "sync %s", argv[1]);
	return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(sub_fixture,
	SHELL_CMD(params, NULL, "effective plant parameters", cmd_params),
	SHELL_CMD(truth, NULL, "plant ground truth", cmd_truth),
	SHELL_CMD_ARG(vm, NULL, "<V> supply voltage", cmd_vm, 2, 0),
	SHELL_CMD_ARG(load, NULL, "<N m> load torque at the motor shaft", cmd_load, 2, 0),
	SHELL_CMD_ARG(lock, NULL, "<0|1> locked rotor", cmd_lock, 2, 0),
	SHELL_CMD_ARG(capture, NULL, "<n> [dec] record control-loop samples", cmd_capture, 2, 1),
	SHELL_CMD(dump, NULL, "print the last capture", cmd_dump),
	SHELL_CMD_ARG(sync, NULL, "<token> echo a framing token", cmd_sync, 2, 0),
	SHELL_SUBCMD_SET_END);

SHELL_CMD_REGISTER(fixture, &sub_fixture, "EOL test fixture (native_sim)", NULL);
