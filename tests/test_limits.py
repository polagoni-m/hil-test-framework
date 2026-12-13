import math

import pytest

from hilstation.limits import Limit, LimitSet, Verdict


def test_two_sided_inclusive_bounds():
    lim = Limit("v", lo=11.9, hi=12.1, units="V")
    assert lim.check(11.9) is Verdict.PASS
    assert lim.check(12.1) is Verdict.PASS
    assert lim.check(12.0) is Verdict.PASS
    assert lim.check(12.1000001) is Verdict.FAIL
    assert lim.check(11.8999999) is Verdict.FAIL


def test_one_sided_limits():
    assert Limit("i", hi=0.02).check(-5.0) is Verdict.PASS
    assert Limit("i", hi=0.02).check(0.021) is Verdict.FAIL
    assert Limit("t", lo=480).check(1e9) is Verdict.PASS


@pytest.mark.parametrize("bad", [None, math.nan, "abc", True])
def test_missing_or_invalid_value_fails(bad):
    assert Limit("x", lo=0, hi=1).check(bad) is Verdict.FAIL


def test_string_expected():
    lim = Limit("fw", expected="0.1.0")
    assert lim.check("0.1.0") is Verdict.PASS
    assert lim.check("0.1.1") is Verdict.FAIL
    assert not lim.numeric
    assert lim.describe() == "== 0.1.0"


def test_invalid_definitions():
    with pytest.raises(ValueError):
        Limit("x")
    with pytest.raises(ValueError):
        Limit("x", lo=2, hi=1)
    with pytest.raises(ValueError):
        Limit("x", lo=0, retries=-1)


def test_limitset_from_dict_and_unknown_keys():
    ls = LimitSet.from_dict({"part": "P", "revision": "A", "limits": {
        "a": {"lo": 1, "hi": 2, "units": "V", "critical": True, "retries": 2},
        "b": {"expected": 3},
    }})
    assert ls["a"].critical and ls["a"].retries == 2 and ls["a"].spc
    assert ls["b"].expected == "3" and not ls["b"].spc
    assert "a" in ls and len(list(ls)) == 2
    with pytest.raises(KeyError):
        ls["zzz"]
    with pytest.raises(ValueError, match="unknown keys"):
        LimitSet.from_dict({"limits": {"a": {"lo": 1, "hgih": 2}}})


def test_repository_limits_file_loads():
    from hilstation.station import REPO_ROOT

    ls = LimitSet.load(REPO_ROOT / "config" / "limits" / "motor_controller_eol.yaml")
    assert ls.part
    assert ls["oc_trip_time_ms"].critical
    # every limit documents where it comes from
    assert all(lim.rationale for lim in ls)
