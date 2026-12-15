"""pytest plugin: requirement markers and a JSON record for the traceability matrix.

    @pytest.mark.req("J1939-TP-001")      links a test to one or more requirement ids

``pytest --req-report out.json`` writes one record per test: node id,
linked requirements, outcome (passed / failed / skipped) and the failure or
skip message. tools/trace_matrix.py joins these records with the
requirements file and the sequencer's measurements.
"""

from __future__ import annotations

import json
import os

import pytest

_RECORDS: list[dict] = []


def pytest_addoption(parser):
    parser.addoption("--req-report", default=None,
                     help="write requirement-linked test results to this JSON file")


def pytest_configure(config):
    config.addinivalue_line("markers", "req(*ids): requirement ids this test verifies")


def _message(rep) -> str:
    if rep.passed:
        return ""
    lr = rep.longrepr
    if isinstance(lr, tuple) and len(lr) == 3:  # skip: (file, line, reason)
        return str(lr[2])
    text = getattr(rep, "longreprtext", "") or str(lr)
    lines = [ln for ln in text.splitlines() if ln.startswith("E ")]
    return "\n".join(lines)[:1000] if lines else text[-1000:]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if not (rep.when == "call" or (rep.when == "setup" and not rep.passed)):
        return
    reqs = [rid for m in item.iter_markers("req") for rid in m.args]
    if reqs:
        _RECORDS.append({"nodeid": item.nodeid, "reqs": reqs, "outcome": rep.outcome,
                         "message": _message(rep)})


def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--req-report")
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"records": _RECORDS}, fh, indent=1)
