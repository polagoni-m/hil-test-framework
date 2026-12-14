# The UDS diagnostic sequence runs on the same station sequencer as the
# end-of-line sequence (eol_tests/): `pytest uds_tests --serial ...` takes the
# same options; only the default limits file is the UDS one.
import pytest

from hilstation import pytest_plugin as _plugin
from hilstation.pytest_plugin import *  # noqa: F401,F403
from hilstation.station import REPO_ROOT

EOL_LIMITS = str(REPO_ROOT / "config" / "limits" / "motor_controller_eol.yaml")
UDS_LIMITS = str(REPO_ROOT / "config" / "limits" / "motor_controller_uds.yaml")


def pytest_configure(config):
    if config.getoption("--limits", default=None) == EOL_LIMITS:
        config.option.limits = UDS_LIMITS
    _plugin.pytest_configure(config)


@pytest.fixture(scope="session")
def uds(station, sequence):
    """UDS tester (python-can + can-isotp + udsoncan) on the station's CAN interface."""
    from hilstation.dut.uds_tester import UdsTester

    if not station.can_available():
        pytest.skip(f"CAN interface {station.cfg.can_interface!r} is not available")
    tester = UdsTester(station.cfg.can_interface, serial_len=len(sequence.run.serial))
    try:
        yield tester
    finally:
        _plugin.StepRecorder(sequence, "teardown").attach_text("uds_trace", tester.trace_text())
        tester.close()
