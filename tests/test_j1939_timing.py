"""Firmware-clock mapping and period statistics (hilstation/j1939/timing.py)."""

import math

import pytest

from hilstation.j1939.timing import fit_dut_clock, period_stats

pytestmark = pytest.mark.req("J1939-COD-001")


def test_follows_rate_changes_locally():
    # firmware runs at 0.8x the host clock for 2 s, then at 0.5x
    hb = [(t / 10, t * 80) for t in range(21)]
    hb += [(2.0 + t / 10, 1600 + t * 50) for t in range(1, 21)]
    clk = fit_dut_clock(hb)
    assert clk.residual_ms > 5.0  # one straight line does not fit
    assert clk.to_dut_ms(0.8) == pytest.approx(640.0, abs=1e-6)
    assert clk.to_dut_ms(3.2) == pytest.approx(2200.0, abs=1e-6)
    assert clk.to_dut_ms(0.85) - clk.to_dut_ms(0.80) == pytest.approx(40.0)
    assert clk.to_dut_ms(3.25) - clk.to_dut_ms(3.20) == pytest.approx(25.0)


def test_one_late_heartbeat_barely_bends_an_interval():
    # 1:1 clock, heartbeat at 1.0 s arrives 4 ms late (it waited to be sent)
    hb = [(t / 10 + (0.004 if t == 10 else 0.0), t * 100) for t in range(21)]
    clk = fit_dut_clock(hb)
    gap = clk.to_dut_ms(1.02) - clk.to_dut_ms(0.97)
    assert abs(gap - 50.0) < 0.5  # two-neighbour interpolation: about 4 ms off


def test_extrapolates_with_fitted_rate_outside_heartbeats():
    hb = [(10.0 + t / 10, 1000 + 100 * t) for t in range(5)]
    clk = fit_dut_clock(hb)
    assert clk.rate == pytest.approx(1.0)
    assert clk.to_dut_ms(9.9) == pytest.approx(900.0)
    assert clk.to_dut_ms(10.6) == pytest.approx(1600.0)
    assert clk.to_dut_ms(20.0) == pytest.approx(11000.0)  # far outside: whole line


def test_needs_three_heartbeats():
    with pytest.raises(ValueError):
        fit_dut_clock([(0.0, 0), (0.1, 100)])


def test_period_stats():
    st = period_stats([0.0, 10.0, 21.0, 30.0], 10.0)
    assert st["n"] == 4
    assert st["mean"] == pytest.approx(10.0)
    assert st["max_dev"] == pytest.approx(1.0)
    assert math.isnan(period_stats([1.0], 10.0)["mean"])
