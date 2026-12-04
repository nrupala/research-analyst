"""Wave 4 C2(b)(ii) — numerical-accuracy tests for the quant engine ON MAIN.

Known-answer cases: every expected value below was computed by hand from
the published formula (stated in each test) before the test was written —
the test asserts the engine reproduces the hand arithmetic, not that the
engine agrees with itself. Coverage is the engine surface that exists on
main (trends, dupont, forensics, valuation, allocation, expected). The
Wave 1–3 engine additions (WACC build-up, Monte Carlo, masters, trend
rules) live on unmerged branches and are NOT covered here; their
accuracy tests ride with those branches.
"""

from __future__ import annotations

import math

import pytest

from research_analyst.quant_engine import (
    allocation,
    dupont,
    expected,
    forensics,
    trends,
    valuation,
)
from research_analyst.quant_engine.series import FiscalPeriod, StatementSeries


def _series(**fields: list[float | None]) -> StatementSeries:
    """Build a StatementSeries from field lists, inferring the period count."""
    n = len(next(iter(fields.values()))) if fields else 0
    return StatementSeries(
        ticker="ACC",
        currency="USD",
        periods=[FiscalPeriod(period=f"FY{2021 + i}") for i in range(n)],
        **fields,
    )


# ---------------------------------------------------------------------------
# trends
# ---------------------------------------------------------------------------


def test_cagr_hand_computed():
    """Verify CAGR: (121/100)^(1/2) − 1 = 0.10 exactly (1.1² = 1.21)."""
    assert trends.cagr(100.0, 121.0, 2) == pytest.approx(0.10, abs=1e-12)


def test_series_cagr_gap_does_not_shorten_horizon():
    """Verify series CAGR uses index distance: [100, None, 121] spans 2 periods → 0.10."""
    assert trends.series_cagr([100.0, None, 121.0]) == pytest.approx(0.10, abs=1e-12)


def test_yoy_growth_hand_computed():
    """Verify YoY growth: 110/100 − 1 = 0.10; 99/110 − 1 = −0.10; first is None."""
    out = trends.yoy_growth([100.0, 110.0, 99.0])
    assert out[0] is None
    assert out[1] == pytest.approx(0.10, abs=1e-12)
    assert out[2] == pytest.approx(-0.10, abs=1e-12)


def test_margin_series_hand_computed():
    """Verify margin series: 10/100 = 0.10 and 20/100 = 0.20."""
    assert trends.margin_series([10.0, 20.0], [100.0, 100.0]) == [0.10, 0.20]


def test_log_linear_trend_perfect_exponential():
    """Verify log-linear trend on [100, 110, 121]: slope = ln(1.1), R² = 1, direction up."""
    fit = trends.log_linear_trend([100.0, 110.0, 121.0])
    assert fit is not None
    assert fit.slope == pytest.approx(math.log(1.1), abs=1e-12)
    assert fit.r_squared == pytest.approx(1.0, abs=1e-12)
    assert fit.direction == "up"


# ---------------------------------------------------------------------------
# dupont
# ---------------------------------------------------------------------------


def test_dupont_point_hand_computed_and_identity():
    """Verify DuPont: margin 100/1000 = 0.10, turnover 1000/2000 = 0.5, leverage 2000/1000 = 2, ROE
    0.10, and margin × turnover × leverage = ROE.
    """
    p = dupont.dupont_point(100.0, 1000.0, 2000.0, 1000.0)
    assert p is not None
    assert p.net_margin == pytest.approx(0.10, abs=1e-12)
    assert p.asset_turnover == pytest.approx(0.5, abs=1e-12)
    assert p.leverage == pytest.approx(2.0, abs=1e-12)
    assert p.roe == pytest.approx(0.10, abs=1e-12)
    assert p.net_margin * p.asset_turnover * p.leverage == pytest.approx(p.roe, abs=1e-12)


def test_dupont_series_second_period_uses_averages():
    """Verify DuPont series period 2 averages the balance sheet: avg assets (1900+2100)/2 = 2000,
    avg equity (950+1050)/2 = 1000 → same hand case as the point test.
    """
    s = _series(
        revenue=[800.0, 1000.0],
        net_income=[80.0, 100.0],
        total_assets=[1900.0, 2100.0],
        total_equity=[950.0, 1050.0],
    )
    rows = dupont.dupont_series(s)
    assert rows[1].roe == pytest.approx(0.10, abs=1e-12)
    assert rows[1].asset_turnover == pytest.approx(0.5, abs=1e-12)
    assert rows[1].leverage == pytest.approx(2.0, abs=1e-12)


# ---------------------------------------------------------------------------
# forensics
# ---------------------------------------------------------------------------


def test_altman_z_hand_computed():
    """Verify Altman Z by hand: X = (0.15, 0.30, 0.15, 1.25, 1.5) → Z =
    1.2(.15)+1.4(.30)+3.3(.15)+0.6(1.25)+1.0(1.5) = 3.345, zone safe.
    """
    s = _series(
        current_assets=[500.0],
        current_liabilities=[200.0],
        total_assets=[2000.0],
        retained_earnings=[600.0],
        ebit=[300.0],
        price=[20.0],
        shares_outstanding=[50.0],
        total_liabilities=[800.0],
        revenue=[3000.0],
    )
    result = forensics.altman_z(s, 0)
    assert result.missing == []
    assert result.components is not None
    assert result.components.x1 == pytest.approx(0.15, abs=1e-12)
    assert result.components.x4 == pytest.approx(1.25, abs=1e-12)
    assert result.z == pytest.approx(3.345, abs=1e-9)
    assert result.zone == "safe"


def test_beneish_m_hand_computed():
    """Verify Beneish M by hand: every index is 1 except SGI = 1.1 and TATA = 0.01 → M = −4.84 +
    0.92 + 0.528 + 0.404 + 0.892(1.1) + 0.115 − 0.172 + 4.679(0.01) − 0.327 = −2.34401, not
    flagged.
    """
    s = _series(
        revenue=[1000.0, 1100.0],
        receivables=[100.0, 110.0],
        gross_profit=[400.0, 440.0],
        current_assets=[500.0, 550.0],
        ppe_net=[500.0, 550.0],
        total_assets=[2000.0, 2200.0],
        depreciation_amortization=[50.0, 55.0],
        sga_expense=[100.0, 110.0],
        current_liabilities=[200.0, 220.0],
        total_debt=[300.0, 330.0],
        net_income=[100.0, 121.0],
        operating_cash_flow=[90.0, 99.0],
    )
    result = forensics.beneish_m(s, 1)
    assert result.missing == []
    assert result.variables is not None
    assert result.variables.sgi == pytest.approx(1.1, abs=1e-12)
    assert result.variables.tata == pytest.approx(0.01, abs=1e-12)
    assert result.m == pytest.approx(-2.34401, abs=1e-6)
    assert result.flag is False


def test_sloan_and_cash_conversion_hand_computed():
    """Verify Sloan accruals (100 − 130)/1000 = −0.03 and cash conversion 130/100 = 1.3."""
    assert forensics.sloan_accruals(100.0, 130.0, 1000.0) == pytest.approx(-0.03, abs=1e-12)
    assert forensics.cash_conversion(130.0, 100.0) == pytest.approx(1.3, abs=1e-12)


def test_working_capital_days_hand_computed():
    """Verify WC days: DSO = 100/1000×365 = 36.5; COGS = 1000−400 = 600 → DIO = 120/600×365 = 73.0,
    DPO = 60/600×365 = 36.5.
    """
    s = _series(
        receivables=[100.0],
        revenue=[1000.0],
        inventory=[120.0],
        gross_profit=[400.0],
        accounts_payable=[60.0],
    )
    days = forensics.working_capital_days(s, 0)
    assert days is not None
    assert days.dso == pytest.approx(36.5, abs=1e-9)
    assert days.dio == pytest.approx(73.0, abs=1e-9)
    assert days.dpo == pytest.approx(36.5, abs=1e-9)


# ---------------------------------------------------------------------------
# valuation
# ---------------------------------------------------------------------------


def test_capm_hand_computed():
    """Verify CAPM: 0.04 + 1.2 × 0.05 = 0.10."""
    assert valuation.capm_cost_of_equity(0.04, 1.2, 0.05) == pytest.approx(0.10, abs=1e-12)


def test_wacc_hand_computed():
    """Verify WACC: 0.10×(800/1000) + 0.05×(1−0.25)×(200/1000) = 0.08 + 0.0075 = 0.0875."""
    got = valuation.wacc(0.10, 0.05, 0.25, 800.0, 200.0)
    assert got == pytest.approx(0.0875, abs=1e-12)


def test_dcf_hand_computed():
    """Verify DCF by hand: FCF1 = 110; PV explicit = 110/1.1 = 100; TV = 110×1.03/0.07 =
    1618.571429; PV terminal = 1471.428571; EV = 1571.428571.
    """
    result = valuation.dcf(100.0, [0.10], 0.10, 0.03)
    assert result is not None
    assert result.pv_explicit == pytest.approx(100.0, abs=1e-9)
    assert result.pv_terminal == pytest.approx(1471.4285714285715, abs=1e-6)
    assert result.enterprise_value == pytest.approx(1571.4285714285715, abs=1e-6)


def test_implied_perpetual_growth_hand_computed():
    """Verify Gordon inversion: g = (1000×0.10 − 50)/(1000 + 50) = 50/1050 = 0.047619."""
    got = valuation.implied_perpetual_growth(1000.0, 50.0, 0.10)
    assert got == pytest.approx(50.0 / 1050.0, abs=1e-12)


def test_reverse_dcf_recovers_known_growth():
    """Verify reverse DCF recovers the growth a DCF was built with: EV from constant g = 0.08 over
    2 explicit years inverts back to 0.08.
    """
    built = valuation.dcf(100.0, [0.08, 0.08], 0.10, 0.025)
    assert built is not None
    recovered = valuation.reverse_dcf(built.enterprise_value, 100.0, 0.10, 0.025, 2)
    assert recovered is not None
    assert recovered.implied_explicit_stage_growth == pytest.approx(0.08, abs=1e-6)


def test_multiple_percentile_hand_computed():
    """Verify percentile: history [10, 20, 15] with current 15 → 2 of 3 at-or-below → 66.667."""
    got = valuation.multiple_percentile(15.0, [10.0, 20.0, 15.0, None])
    assert got == pytest.approx(200.0 / 3.0, abs=1e-9)


def test_sensitivity_grid_hand_computed():
    """Verify sensitivity grid evaluates the model over the Cartesian product: a×b for a in [1,2],
    b in [10,20] → [[10, 20], [20, 40]].
    """
    grid = valuation.sensitivity_grid(
        {},
        ("a", [1.0, 2.0]),
        ("b", [10.0, 20.0]),
        lambda inputs: (inputs["a"] or 0) * (inputs["b"] or 0),
    )
    assert grid.values == [[10.0, 20.0], [20.0, 40.0]]


# ---------------------------------------------------------------------------
# allocation + expected
# ---------------------------------------------------------------------------


def test_operating_tax_rate_hand_computed():
    """Verify operating tax rate: 30 / (200 − 50) = 0.20."""
    assert allocation.operating_tax_rate(200.0, 50.0, 30.0) == pytest.approx(0.20, abs=1e-12)


def test_expected_value_hand_computed():
    """Verify expected value: 0.25×80 + 0.50×100 + 0.25×130 = 102.5, contributions 20 / 50 / 32.5.
    """
    result = expected.expected_value(
        [
            expected.ScenarioInput(label="bear", value=80.0, probability=0.25),
            expected.ScenarioInput(label="base", value=100.0, probability=0.50),
            expected.ScenarioInput(label="bull", value=130.0, probability=0.25),
        ]
    )
    assert not isinstance(result, dict)
    assert result.expected == pytest.approx(102.5, abs=1e-12)
    contribs = {c["label"]: c["contribution"] for c in result.contributions or []}
    assert contribs == {"bear": 20.0, "base": 50.0, "bull": 32.5}


def test_margin_of_safety_hand_computed():
    """Verify margin of safety: (100 − 80)/100 = 0.20."""
    assert expected.margin_of_safety(100.0, 80.0) == pytest.approx(0.20, abs=1e-12)


def test_tornado_hand_computed_and_sorted():
    """Verify tornado: model x+y at base (1, 2); varying x over [0, 10] swings 10, y over [0, 3]
    swings 3; rows sort by swing descending.
    """
    rows = expected.tornado(
        {"x": 1.0, "y": 2.0},
        lambda inputs: (inputs["x"] or 0) + (inputs["y"] or 0),
        [("y", 0.0, 3.0), ("x", 0.0, 10.0)],
    )
    assert [r.name for r in rows] == ["x", "y"]
    assert rows[0].low_output == pytest.approx(2.0, abs=1e-12)
    assert rows[0].high_output == pytest.approx(12.0, abs=1e-12)
    assert rows[0].swing == pytest.approx(10.0, abs=1e-12)
    assert rows[1].swing == pytest.approx(3.0, abs=1e-12)


def test_solve_for_input_hand_computed():
    """Verify bisection solves 2x = 10 at x = 5 and reports convergence."""
    result = expected.solve_for_input(lambda x: 2.0 * x, 10.0, 0.0, 100.0)
    assert result is not None
    assert result.input == pytest.approx(5.0, abs=1e-6)
    assert result.converged is True
