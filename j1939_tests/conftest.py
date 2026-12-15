# The J1939 HIL sequence runs on the same station sequencer as the EOL and
# UDS sequences: `pytest j1939_tests --serial ... --can-if vcan0` takes the
# same options; only the default limits file is the J1939 one. Each step is
# linked to requirements/j1939_hil.yaml with @pytest.mark.req.
import pytest

from hilstation import pytest_plugin as _plugin
from hilstation.pytest_plugin import *  # noqa: F401,F403
from hilstation.station import REPO_ROOT

EOL_LIMITS = str(REPO_ROOT / "config" / "limits" / "motor_controller_eol.yaml")
J1939_LIMITS = str(REPO_ROOT / "config" / "limits" / "j1939_hil.yaml")
TESTER_SA = 0xF9  # off-board diagnostic / service tool


def pytest_configure(config):
    if config.getoption("--limits", default=None) == EOL_LIMITS:
        config.option.limits = J1939_LIMITS
    _plugin.pytest_configure(config)


@pytest.fixture(scope="session")
def tester(station, sequence):
    """J1939 node of the station (service tool, SA 0xF9) on the station's vcan."""
    from hilstation.j1939.node import J1939Node

    if not station.can_available():
        pytest.skip(f"CAN interface {station.cfg.can_interface!r} is not available")
    node = J1939Node(station.cfg.can_interface, TESTER_SA)
    try:
        yield node
    finally:
        import json

        from hilstation.j1939.trace import format_trace

        rec = _plugin.StepRecorder(sequence, "teardown")
        rec.attach_text("j1939_trace", format_trace(node, skip_periodic=True))
        sequence.run.info["tester_max_rx_lag_s"] = round(node.max_rx_lag, 4)
        sequence.run.info["tester_wall_clock_steps_seen"] = node.clock_steps_seen
        sequence.run.info["tester_rx_lag_over_200ms"] = [
            (round(t - node.frames[0].t, 3), round(lag, 3)) for t, lag in node.rx_lag_log[::20]]
        rec.attach_text("run_info", json.dumps(sequence.run.info, indent=1, default=str),
                        suffix=".json")
        node.close()


@pytest.fixture(scope="session")
def truck(station, tester, sequence):
    """The haul-truck model as engine (0x00) and brake (0x0B) controllers."""
    from hilstation.plant.truck_ecus import TruckSim

    sim = TruckSim(station.cfg.can_interface)
    try:
        yield sim
    finally:
        sim.stop()
        sequence.run.info["truck_sim"] = sim.stats
