import csv

import pytest
import yaml

from hilstation.analysis.fmea import (
    FailureMode,
    check_links,
    coverage,
    load_fmea,
    rows,
    write_csv,
    write_html,
)
from hilstation.limits import LimitSet
from hilstation.station import REPO_ROOT


def fm(id_, s, o, d, detected_by=()):
    return FailureMode(id=id_, item="i", function="f", mode="m", effect="e", cause="c",
                       severity=s, occurrence=o, detection=d, detected_by=list(detected_by))


def test_rpn_and_sorting():
    modes = [fm("A", 5, 2, 2), fm("B", 9, 2, 2), fm("C", 4, 5, 5)]
    assert [m.rpn for m in modes] == [20, 36, 100]
    r = rows(modes)
    assert [x["id"] for x in r] == ["C", "B", "A"]
    assert modes[1].high_severity and not modes[0].high_severity


def test_tie_broken_by_severity():
    r = rows([fm("low", 2, 5, 4), fm("high", 8, 5, 1)])  # both RPN 40
    assert [x["id"] for x in r] == ["high", "low"]


@pytest.mark.parametrize("bad", [0, 11, 2.5, "3"])
def test_ratings_validated(bad):
    with pytest.raises(ValueError):
        fm("X", bad, 1, 1)


def test_links_and_coverage():
    modes = [fm("A", 5, 2, 2, ["speed_rise_ms"]), fm("B", 5, 2, 8), fm("C", 5, 2, 2, ["nope"])]
    assert check_links(modes, {"speed_rise_ms"}) == [
        "C: 'nope' is not a measurement in the limits file"]
    cov = coverage(modes)
    assert cov["n_covered_by_eol"] == 2 and cov["uncovered"] == ["B"]


def test_duplicate_ids_rejected(tmp_path):
    p = tmp_path / "f.yaml"
    d = {"title": "t", "failure_modes": [fm("A", 1, 1, 1).__dict__, fm("A", 2, 2, 2).__dict__]}
    p.write_text(yaml.safe_dump(d))
    with pytest.raises(ValueError, match="duplicate"):
        load_fmea(p)


def test_repository_fmea_links_to_real_limits(tmp_path):
    meta, modes = load_fmea(REPO_ROOT / "config" / "fmea" / "motor_controller.yaml")
    limits = LimitSet.load(REPO_ROOT / "config" / "limits" / "motor_controller_eol.yaml")
    assert check_links(modes, limits.limits.keys()) == []
    assert len(modes) >= 15
    out_csv = write_csv(modes, tmp_path / "fmea.csv")
    with open(out_csv, newline="") as fh:
        data = list(csv.DictReader(fh))
    assert len(data) == len(modes)
    assert int(data[0]["rpn"]) == max(m.rpn for m in modes)
    html = write_html(meta, modes, tmp_path / "fmea.html", observed={"oc_trip_time_ms": 2})
    text = html.read_text()
    assert "oc_trip_time_ms (2)" in text and "<table>" in text
