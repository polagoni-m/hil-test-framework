import sqlite3

import pytest

from hilstation.db import ResultsDB
from hilstation.limits import LimitSet
from hilstation.report import write_run_report, write_summary_report
from hilstation.results import RunRecord, StepRecord, make_run_id, validate_serial

LIMITS = LimitSet.from_dict({"part": "P-1", "revision": "B", "limits": {
    "v": {"lo": 11.9, "hi": 12.1, "units": "V", "critical": True},
    "fw": {"expected": "0.1.0"},
    "i": {"hi": 0.02, "units": "A", "retries": 1},
}})


def make_run(db=None):
    run = RunRecord(run_id=make_run_id("EOL-SIM-01"), serial="SN-0001", station_id="EOL-SIM-01",
                    limits=LIMITS, batch_id="L01", unit_params={"plant": {"r_motor": 2.1}})
    if db is not None:
        db.start_run(run.run_id, run.serial, run.started_utc, batch_id="L01",
                     unit_params=run.unit_params)
        run.on_measurement = lambda m: db.add_measurement(run.run_id, m)
    run.steps["test_a"] = StepRecord("test_a", 0, "PASS", 0.5)
    run.steps["test_b"] = StepRecord("test_b", 1, "FAIL", 0.7, "limit failure")
    run.record("test_a", LIMITS["v"], 12.003, 1, True)
    run.record("test_a", LIMITS["fw"], "0.1.0", 1, True)
    run.record("test_b", LIMITS["i"], 0.05, 1, False)
    run.record("test_b", LIMITS["i"], 0.03, 2, True)
    return run


def test_run_ids_unique_and_station_prefixed():
    ids = {make_run_id("EOL SIM/01") for _ in range(200)}
    assert len(ids) == 200
    assert all(i.startswith("EOLSIM01-") for i in ids)


@pytest.mark.parametrize("s", ["SN-0001", "MCL01-0042", "ABCD"])
def test_serial_ok(s):
    assert validate_serial(s) == s


@pytest.mark.parametrize("s", ["sn-1", "-ABC", "AB", "A B C D", "X" * 40])
def test_serial_rejected(s):
    with pytest.raises(ValueError):
        validate_serial(s)


def test_run_verdict_logic():
    run = make_run()
    assert run.result() == "FAIL"
    assert run.first_failure() == "i"
    assert [m.final for m in run.measurements] == [True, True, False, True]
    ok = RunRecord("r", "SN-0002", "S", LIMITS)
    ok.steps["s"] = StepRecord("s", 0, "PASS")
    ok.record("s", LIMITS["v"], 12.0, 1, True)
    assert ok.result() == "PASS"
    ok.steps["t"] = StepRecord("t", 1, "SKIPPED")
    assert ok.result() == "INCOMPLETE"
    ok.steps["t"].outcome = "ERROR"
    assert ok.result() == "ERROR" and ok.first_failure() == "error:t"


def test_db_roundtrip(tmp_path):
    db = ResultsDB(tmp_path / "r.sqlite")
    run = make_run(db)
    for s in run.steps.values():
        db.add_step(run.run_id, s.name, s.seq, s.outcome, s.duration_s, s.message)
    db.finish_run(run.run_id, result=run.result(), finished_utc="t", duration_s=1.2,
                  fw_version="0.1.0", first_fail=run.first_failure())
    r = db.run(run.run_id)
    assert r["result"] == "FAIL" and r["first_fail"] == "i" and '"r_motor": 2.1' in r["unit_params"]
    final = db.measurements(run_id=run.run_id)
    assert [m["name"] for m in final] == ["v", "fw", "i"]
    assert final[1]["text_value"] == "0.1.0" and final[1]["value"] is None
    assert len(db.measurements(run_id=run.run_id, final_only=False)) == 4
    assert [s["outcome"] for s in db.steps(run.run_id)] == ["PASS", "FAIL"]
    assert len(db.runs("L01")) == 1 and db.runs("other") == []
    db.close()
    # plain sqlite readers see the same data (WAL mode)
    con = sqlite3.connect(tmp_path / "r.sqlite")
    assert con.execute("select count(*) from measurements").fetchone()[0] == 4


def test_html_run_report(tmp_path):
    run = make_run()
    run.attachments["speed_step"] = f"{run.run_id}/speed_step.png"
    run.attachments["dut_console"] = f"{run.run_id}/dut_console.txt"
    path = write_run_report(run, tmp_path)
    html = path.read_text()
    assert path.name.startswith("SN-0001_")
    assert "SN-0001" in html and ">FAIL<" in html
    assert "speed_step.png" in html and "dut_console.txt" in html
    assert "no hardware was connected" in html
    assert "(retried)" in html


def test_html_summary(tmp_path):
    m = {"batch_id": "L01", "n_units": 2, "results": {"PASS": 1, "FAIL": 1},
         "first_pass_yield_pct": 50.0, "injected_defect_units_rejected": 1,
         "injected_defect_units": 1, "defect_free_units_rejected": 0, "defect_free_units": 1,
         "test_time_s": {"mean": 12.0, "p95": 13.0},
         "pareto_first_failure": [{"failure": "i", "count": 1, "cum_pct": 100.0}],
         "defects": [], "capability": []}
    p = write_summary_report(tmp_path / "s.html", {"m": m, "plots": [], "runs": [], "units": {}})
    assert "50.0 %" in p.read_text()
