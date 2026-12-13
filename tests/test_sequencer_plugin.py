"""The pytest sequencer plugin, exercised on a small synthetic sequence
(no DUT or instruments involved: the steps only use the ``meas`` fixture)."""

import sqlite3
import textwrap

from hilstation.station import REPO_ROOT

LIMITS = """
part: TEST-PART
revision: Z
limits:
  ok_value: {lo: 0, hi: 10, units: V}
  flaky: {lo: 0, hi: 1, units: A, retries: 2}
  soft_fail: {hi: 5, units: ms}
  must_pass: {lo: 1, units: "-", critical: true}
  after_abort: {lo: 0, hi: 1}
  version: {expected: "1.2.3"}
"""

SEQUENCE = """
import itertools
import pytest

_flaky = itertools.count()

def test_step1(meas):
    assert meas.check("ok_value", 5.0)
    meas.check("version", "1.2.3")

def test_step2_retry(meas):
    # fails twice, passes on the third attempt (retries: 2)
    meas.measure("flaky", lambda: [3.0, 2.0, 0.5][next(_flaky)])

def test_step3_soft_fail(meas):
    meas.check("soft_fail", 7.0)
    meas.check("ok_value", 1.0)   # still measured after a failure in the same step

def test_step4_raises(meas):
    raise RuntimeError("instrument timeout")

def test_step5_critical(meas):
    meas.check("must_pass", 0.0)

def test_step6_skipped_after_abort(meas):
    meas.check("after_abort", 0.5)
"""


def test_sequence_verdicts_retries_abort_db_and_report(pytester, tmp_path):
    pytester.makefile(".yaml", limits=LIMITS)
    pytester.makeconftest("from hilstation.pytest_plugin import *  # noqa\n")
    pytester.makepyfile(test_seq=textwrap.dedent(SEQUENCE))
    db = tmp_path / "r.sqlite"
    res = pytester.runpytest_subprocess(
        "--limits", "limits.yaml", "--station", str(REPO_ROOT / "config" / "station_sim.yaml"),
        "--serial", "TEST-0001", "--db", str(db), "--report-dir", str(tmp_path / "rep"),
        "--batch-id", "B1")
    res.assert_outcomes(passed=2, failed=3, skipped=1)
    res.stdout.fnmatch_lines(["*UNIT TEST-0001: FAIL*"])

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    run = con.execute("select * from runs").fetchone()
    assert run["serial"] == "TEST-0001" and run["batch_id"] == "B1"
    assert run["result"] == "FAIL"
    assert run["first_fail"] == "soft_fail"
    assert run["abort_reason"] == "critical measurement 'must_pass' failed"
    steps = {r["step"]: r["outcome"] for r in con.execute("select * from steps")}
    assert steps == {"test_step1": "PASS", "test_step2_retry": "PASS",
                     "test_step3_soft_fail": "FAIL", "test_step4_raises": "ERROR",
                     "test_step5_critical": "FAIL", "test_step6_skipped_after_abort": "SKIPPED"}
    flaky = con.execute("select attempt, value, verdict, final from measurements "
                        "where name='flaky' order by attempt").fetchall()
    assert [tuple(r) for r in flaky] == [(1, 3.0, "FAIL", 0), (2, 2.0, "FAIL", 0),
                                         (3, 0.5, "PASS", 1)]
    names = [r[0] for r in con.execute("select name from measurements where final=1")]
    assert "after_abort" not in names
    assert names.count("ok_value") == 2
    reports = list((tmp_path / "rep").glob("TEST-0001_*.html"))
    assert len(reports) == 1 and "critical measurement" in reports[0].read_text()
