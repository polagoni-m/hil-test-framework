"""pytest plugin that turns a test module into a station test sequence.

Each test function is one *step* of the sequence and runs in file order.
Inside a step, measurements are judged against the limits file through the
``meas`` fixture::

    def test_power_on(station, meas):
        boot = station.power_on()
        meas.check("supply_voltage", station.psu.measure_voltage())
        meas.measure("idle_supply_current", station.psu.measure_current)

* ``meas.check(name, value)`` judges one value.
* ``meas.measure(name, fn)`` calls ``fn`` and, if the result fails, calls it
  again up to the limit's ``retries`` times (re-test on failure).
* ``meas.measure_many(names, fn)``: ``fn`` returns a dict with several
  measurements from one action (e.g. one step response); retried as a group.
* A failed measurement fails the step, but the other measurements of the
  step are still taken. A failed *critical* measurement aborts the
  sequence: later steps are skipped.

Every run gets a unique run id, is written to SQLite as it happens, and
produces an HTML report when the session ends.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from .db import ResultsDB
from .limits import LimitSet
from .report import write_run_report
from .results import RunRecord, StepRecord, make_run_id, utc_now, validate_serial
from .station import REPO_ROOT, Station, StationConfig

STATE_KEY = pytest.StashKey["SequenceState"]()


class SequenceState:
    def __init__(self, config) -> None:
        opt = config.getoption
        self.limits = LimitSet.load(_path(opt("--limits")))
        self.station_cfg = StationConfig.load(
            _path(opt("--station")), overrides={"can_interface": opt("--can-if")}
        )
        params = opt("--unit-params")
        if params and Path(params).exists():
            params = Path(params).read_text(encoding="utf-8")
        unit = json.loads(params) if params else {}
        self.unit_params = unit.get("plant", unit)
        self.unit_meta = {k: v for k, v in unit.items() if k != "plant"}
        serial = opt("--serial") or unit.get("serial") or f"SIM-{int(time.time() * 1000) % 10**9:09d}"
        self.run = RunRecord(
            run_id=make_run_id(self.station_cfg.station_id),
            serial=validate_serial(serial),
            station_id=self.station_cfg.station_id,
            limits=self.limits,
            batch_id=opt("--batch-id"),
            unit_params=unit or None,
        )
        self.noise_seed = opt("--noise-seed")
        self.db = ResultsDB(_path(opt("--db")))
        self.report_dir = _path(opt("--report-dir"))
        self.write_report = not opt("--no-report")
        self.t0 = time.monotonic()
        self.seq = 0
        self.current: "StepRecorder | None" = None
        self.run.on_measurement = lambda m: self.db.add_measurement(self.run.run_id, m)


def _path(p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else (Path.cwd() / q)


# ---------------------------------------------------------------------------
# options and session hooks
# ---------------------------------------------------------------------------

def pytest_addoption(parser):
    g = parser.getgroup("hilstation", "test station")
    g.addoption("--station", default=str(REPO_ROOT / "config" / "station_sim.yaml"),
                help="station config YAML")
    g.addoption("--limits", default=str(REPO_ROOT / "config" / "limits" /
                                        "motor_controller_eol.yaml"), help="limits YAML")
    g.addoption("--serial", default=None, help="unit serial number")
    g.addoption("--unit-params", default=None,
                help="JSON (file or string) with the unit's simulated component values")
    g.addoption("--db", default="out/station.sqlite", help="SQLite results database")
    g.addoption("--report-dir", default="out/reports", help="HTML report directory")
    g.addoption("--batch-id", default=None, help="production batch / lot id")
    g.addoption("--can-if", default=None, help="override the SocketCAN interface")
    g.addoption("--noise-seed", type=int, default=None, help="seed of the instrument noise")
    g.addoption("--no-report", action="store_true", help="skip the HTML report")


def pytest_configure(config):
    config.addinivalue_line("markers", "requires_can: step needs the CAN interface")
    if config.getoption("--collect-only", default=False):
        return
    state = SequenceState(config)
    config.stash[STATE_KEY] = state
    r = state.run
    state.db.start_run(r.run_id, r.serial, r.started_utc, batch_id=r.batch_id,
                       station_id=r.station_id, part=state.limits.part,
                       limits_rev=state.limits.revision, unit_params=r.unit_params)


def pytest_report_header(config):
    state = config.stash.get(STATE_KEY, None)
    if state is None:
        return None
    return [f"station {state.run.station_id}  serial {state.run.serial}  run {state.run.run_id}",
            f"limits {state.limits.source} (part {state.limits.part} rev {state.limits.revision})"]


@pytest.hookimpl(trylast=True)  # after -k / -m deselection
def pytest_collection_modifyitems(session, config, items):
    state = config.stash.get(STATE_KEY, None)
    if state is None:
        return
    for i, item in enumerate(items):
        state.run.steps[item.name] = StepRecord(item.name, i)


def pytest_runtest_setup(item):
    state = item.config.stash[STATE_KEY]
    if state.run.abort_reason:
        pytest.skip(f"sequence aborted: {state.run.abort_reason}")
    if item.get_closest_marker("requires_can"):
        cfg = state.station_cfg
        from .dut.canlink import socketcan_available

        if not cfg.can_interface or not socketcan_available(cfg.can_interface):
            pytest.skip(f"CAN interface {cfg.can_interface!r} is not available")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    state = item.config.stash[STATE_KEY]
    result = yield
    rec = state.current
    if rec is not None and rec.step == item.name and rec.failed:
        raise AssertionError("limit failure: " + "; ".join(rec.failure_texts()))
    return result


def pytest_runtest_logreport(report):
    # called for setup / call / teardown of every step
    state = _STATE_FOR_REPORTS.get("state")
    if state is None:
        return
    step = state.run.steps.get(report.nodeid.split("::")[-1])
    if step is None:
        return
    step.duration_s += report.duration
    if report.when == "setup":
        if report.skipped:
            step.outcome = "SKIPPED"
            step.message = str(report.longrepr[-1]) if isinstance(report.longrepr, tuple) else ""
        elif report.failed:
            step.outcome = "ERROR"
            step.message = report.longreprtext[-500:]
    elif report.when == "call":
        if report.passed:
            step.outcome = "PASS"
        elif report.skipped:
            step.outcome = "SKIPPED"
            step.message = str(report.longrepr[-1]) if isinstance(report.longrepr, tuple) else ""
        else:
            rec = state.current
            limit_fail = rec is not None and rec.step == step.name and rec.failed
            step.outcome = "FAIL" if limit_fail else "ERROR"
            step.message = report.longreprtext.strip().splitlines()[-1][-500:] \
                if report.longreprtext else ""
    elif report.when == "teardown":
        if report.failed and step.outcome == "PASS":
            step.outcome = "ERROR"
            step.message = report.longreprtext[-500:]
        state.db.add_step(state.run.run_id, step.name, step.seq, step.outcome, step.duration_s,
                          step.message)


# pytest_runtest_logreport has no access to config; keep a module-level handle
_STATE_FOR_REPORTS: dict = {}


def pytest_sessionstart(session):
    state = session.config.stash.get(STATE_KEY, None)
    if state is not None:
        _STATE_FOR_REPORTS["state"] = state


def pytest_sessionfinish(session, exitstatus):
    state = session.config.stash.get(STATE_KEY, None)
    if state is None:
        return
    _STATE_FOR_REPORTS.pop("state", None)
    r = state.run
    r.finished_utc = utc_now()
    r.duration_s = time.monotonic() - state.t0
    result = r.result()
    report_path = None
    if state.write_report:
        report_path = write_run_report(r, state.report_dir, result)
    state.db.finish_run(r.run_id, result=result, finished_utc=r.finished_utc,
                        duration_s=r.duration_s, fw_version=r.fw_version,
                        first_fail=r.first_failure(), abort_reason=r.abort_reason,
                        report_path=str(report_path) if report_path else None)
    state.db.close()
    tr = session.config.pluginmanager.get_plugin("terminalreporter")
    if tr is not None:
        tr.write_sep("=", f"UNIT {r.serial}: {result}  (run {r.run_id}, {r.duration_s:.1f} s)",
                     green=result == "PASS", red=result != "PASS")
        if report_path:
            tr.write_line(f"report: {report_path}")


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

class StepRecorder:
    def __init__(self, state: SequenceState, step: str) -> None:
        self.state = state
        self.step = step
        self.failures: list = []

    @property
    def failed(self) -> bool:
        return bool(self.failures)

    def failure_texts(self) -> list[str]:
        out = []
        for m in self.failures:
            val = f"{m.value:.6g}" if isinstance(m.value, float) else repr(m.value)
            lim = self.state.limits[m.name].describe()
            out.append(f"{m.name}={val} not in {lim}")
        return out

    def _final(self, m) -> None:
        if m.verdict == "FAIL":
            self.failures.append(m)
            if m.critical and not self.state.run.abort_reason:
                self.state.run.abort_reason = f"critical measurement '{m.name}' failed"

    def check(self, name: str, value, attempt: int = 1):
        limit = self.state.limits[name]
        m = self.state.run.record(self.step, limit, value, attempt=attempt, final=True)
        self._final(m)
        return m.verdict == "PASS"

    def measure(self, name: str, fn):
        limit = self.state.limits[name]
        value = None
        for attempt in range(1, limit.retries + 2):
            value = fn()
            last = attempt == limit.retries + 1
            if limit.check(value).value == "PASS" or last:
                m = self.state.run.record(self.step, limit, value, attempt, final=True)
                self._final(m)
                return value
            self.state.run.record(self.step, limit, value, attempt, final=False)
        return value

    def measure_many(self, names: list[str], fn) -> dict:
        limits = [self.state.limits[n] for n in names]
        retries = max(lim.retries for lim in limits)
        values: dict = {}
        for attempt in range(1, retries + 2):
            values = fn()
            ok = all(lim.check(values.get(lim.name)).value == "PASS" for lim in limits)
            last = attempt == retries + 1
            for lim in limits:
                m = self.state.run.record(self.step, lim, values.get(lim.name), attempt,
                                          final=ok or last)
                if ok or last:
                    self._final(m)
            if ok or last:
                return values
        return values

    def info(self, key: str, value) -> None:
        """Store a non-judged value in the run record (shown in the report)."""
        self.state.run.info[key] = value

    def attach_figure(self, name: str, fig) -> None:
        run = self.state.run
        d = self.state.report_dir / run.run_id
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.png"
        fig.savefig(path, dpi=90)
        run.attachments[name] = f"{run.run_id}/{name}.png"

    def attach_text(self, name: str, text: str, suffix: str = ".txt") -> None:
        run = self.state.run
        d = self.state.report_dir / run.run_id
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}{suffix}"
        path.write_text(text, encoding="utf-8")
        run.attachments[name] = f"{run.run_id}/{name}{suffix}"


@pytest.fixture(scope="session")
def sequence(request) -> SequenceState:
    return request.config.stash[STATE_KEY]


@pytest.fixture(scope="session")
def station(sequence):
    # the simulated unit reports the station's serial number in UDS DID 0xF18C
    st = Station(sequence.station_cfg, unit_params=sequence.unit_params,
                 noise_seed=sequence.noise_seed,
                 dut_args=[f"-uds_serial={sequence.run.serial}"])
    st.open()
    sequence.run.info["instruments"] = dict(st.identities)
    try:
        yield st
    finally:
        rec = StepRecorder(sequence, "teardown")
        if st.bench is not None and st.bench.dut is not None:
            rec.attach_text("dut_console", st.bench.dut.transport.text())
        scpi = []
        for inst in (st.psu, st.dmm, st.dyno):
            if inst is not None:
                scpi += [f"{inst.name} {d} {s}" for d, s in inst.transcript]
        rec.attach_text("scpi_transcript", "\n".join(scpi))
        st.close()


@pytest.fixture
def meas(request, sequence) -> StepRecorder:
    rec = StepRecorder(sequence, request.node.name)
    sequence.current = rec
    return rec


@pytest.fixture
def dut(station):
    if not station.powered:
        pytest.fail("DUT is not powered (power-on step did not run or failed)")
    return station.dut
