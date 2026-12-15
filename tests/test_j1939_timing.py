"""Firmware-clock mapping and period statistics (hilstation/j1939/timing.py)."""

import math

import pytest

from hilstation.j1939.timing import fit_dut_clock, period_stats

pytestmark = pytest.mark.req("J1939-COD-001")


def test_interpolates_between_heartbeats_when_rate_changes():
    # firmware runs at 0.8x wall clock for 1 s, then at 0.5x
    hb = [(t / 10, int(round(t * 80))) for t in range(11)]
    hb += [(1.0 + t / 10, 800 + int(round(t * 50))) for t in range(1, 11)]
    clk = fit_dut_clock(hb)
    assert clk.residual_ms > 5.0  # one straight line does not fit
    assert clk.to_dut_ms(0.55) == pytest.approx(440.0, abs=1e-9)
    assert clk.to_dut_ms(1.55) == pytest.approx(1075.0, abs=1e-9)
    # a 100 ms host interval inside each segment
    assert clk.to_dut_ms(0.75) - clk.to_dut_ms(0.65) == pytest.approx(80.0)
    assert clk.to_dut_ms(1.75) - clk.to_dut_ms(1.65) == pytest.approx(50.0)


def test_extrapolates_with_fitted_rate_outside_heartbeats():
    hb = [(10.0 + t / 10, 1000 + 100 * t) for t in range(5)]
    clk = fit_dut_clock(hb)
    assert clk.rate == pytest.approx(1.0)
    assert clk.to_dut_ms(9.9) == pytest.approx(900.0)
    assert clk.to_dut_ms(10.6) == pytest.approx(1600.0)


def test_needs_three_heartbeats():
    with pytest.raises(ValueError):
        fit_dut_clock([(0.0, 0), (0.1, 100)])


def test_period_stats():
    st = period_stats([0.0, 10.0, 21.0, 30.0], 10.0)
    assert st["n"] == 4
    assert st["mean"] == pytest.approx(10.0)
    assert st["max_dev"] == pytest.approx(1.0)
    assert math.isnan(period_stats([1.0], 10.0)["mean"])
