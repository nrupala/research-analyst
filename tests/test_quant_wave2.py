# Copyright (C) 2026 2351485 ALBERTA INC.
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
# A separate commercial license is available for uses incompatible with
# the AGPL-3.0. See COMMERCIAL-LICENSE.md.

"""Wave 2 quant build tests: A4, A5, A6, A7, D2, D3, E1, E4.

Every golden below was computed by hand from the stated inputs before
the implementation was run against it (the arithmetic is shown in each
test). Synthetic fixtures only - no production data.
"""
# Module: tests/test_quant_wave2.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal

import pytest

from research_analyst.providers.sec_edgar import parse_quarterly_statements
from research_analyst.quant_engine.backtest import backtest_as_of, truncate_series
from research_analyst.quant_engine.forecast import assertive_forecast, forecast_table
from research_analyst.quant_engine.forensics import (
    cash_conversion_cycle,
    earnings_quality_dashboard,
)
from research_analyst.quant_engine.history import history_coverage, ttm_series, ttm_statement_series
from research_analyst.quant_engine.peers import (
    PeerDatum,
    earnings_yield,
    greenblatt_roic,
    rank_peers,
    relative_valuation_panel,
)
from research_analyst.quant_engine.segments import SegmentInput, sum_of_the_parts
from research_analyst.quant_engine.series import FiscalPeriod, StatementSeries
from research_analyst.quant_engine.valuation import dcf, dcf_midyear
from research_analyst.reports.quant_section import compute_quant_results


def _series(periods: list[str], **kw: list[float | None]) -> StatementSeries:
    """Build a StatementSeries with the given aligned series."""
    return StatementSeries(
        ticker="TST",
        currency="USD",
        periods=[FiscalPeriod(period=p) for p in periods],
        **kw,
    )


# --------------------------------------------------------------------- A4


def test_assertive_forecast_golden_and_trace() -> None:
    """100 growing at 8% for 5 periods: 100 x 1.08^5 = 146.93280768."""
    fc = assertive_forecast(100.0, [0.08] * 5, quantity="Free cash flow")
    assert fc is not None
    assert fc.projected[-1] == pytest.approx(146.93280768, abs=1e-6)
    assert len(fc.steps) == 5
    # The trace must let a reader re-perform the arithmetic by hand.
    assert fc.steps[0].expression == "100 × (1 + 8.00%) = 108"
    assert fc.steps[0].result == pytest.approx(108.0)
    assert "grows from 100" in fc.conclusion
    assert "146.933" in fc.conclusion


def test_assertive_forecast_falling_and_flat_wording() -> None:
    """The conclusion states the direction the arithmetic actually gives."""
    down = assertive_forecast(100.0, [-0.10], quantity="Revenue")
    assert down is not None and "falls from 100" in down.conclusion
    flat = assertive_forecast(100.0, [0.0], quantity="Revenue")
    assert flat is not None and "stays at 100" in flat.conclusion


def test_assertive_forecast_guards() -> None:
    """Missing/non-finite inputs yield None, never a fabricated forecast."""
    assert assertive_forecast(None, [0.1], quantity="X") is None
    assert assertive_forecast(100.0, [], quantity="X") is None
    assert assertive_forecast(100.0, [float("nan")], quantity="X") is None
    assert forecast_table(None, [0.1]) is None
    table = forecast_table(100.0, [0.08])
    assert table == [(1, 0.08, pytest.approx(108.0))]


# --------------------------------------------------------------------- A5


def test_sotp_golden() -> None:
    """Hand-computed two-segment SOTP.

    Segment 1: fcf0=100, g=[10%], r=10%, tg=2%: FCF1=110,
    TV=110x1.02/0.08=1402.5, EV=110/1.1 + 1402.5/1.1 = 100 + 1275 = 1375.
    Segment 2: fcf0=50, g=[0%], r=10%, tg=2%: FCF1=50,
    TV=50x1.02/0.08=637.5, EV=50/1.1 + 637.5/1.1 = 625.
    SOTP EV = 2000. Equity = 2000 - 300 (net debt) + 100 (cash) = 1800.
    Per share at 100 shares = 18.0.
    """
    result = sum_of_the_parts(
        [
            SegmentInput("Core", 100.0, [0.10], 0.10, 0.02),
            SegmentInput("Labs", 50.0, [0.0], 0.10, 0.02),
        ],
        net_debt=300.0,
        cash=100.0,
        shares_outstanding=100.0,
    )
    assert result.enterprise_value == pytest.approx(2000.0)
    assert result.equity_value == pytest.approx(1800.0)
    assert result.per_share == pytest.approx(18.0)
    assert result.incomplete == []


def test_sotp_partial_sum_is_withheld() -> None:
    """A segment that cannot value blocks the total - no partial sums."""
    result = sum_of_the_parts(
        [
            SegmentInput("Core", 100.0, [0.10], 0.10, 0.02),
            SegmentInput("Labs", None, [0.0], 0.10, 0.02),
        ],
        net_debt=300.0,
        cash=100.0,
        shares_outstanding=100.0,
    )
    assert result.enterprise_value is None
    assert result.equity_value is None
    assert result.per_share is None
    assert result.incomplete == ["Labs"]
    assert result.segments[1].missing == ["fcf0"]


def test_sotp_bridge_inputs_never_assumed() -> None:
    """No net_debt/cash supplied -> no equity value (zero is not assumed)."""
    result = sum_of_the_parts([SegmentInput("Core", 100.0, [0.10], 0.10, 0.02)])
    assert result.enterprise_value == pytest.approx(1375.0)
    assert result.equity_value is None
    assert result.per_share is None


# --------------------------------------------------------------------- A6


def test_rank_peers_matches_typescript_contract() -> None:
    """Parity with quant/src/lenses.test.ts rankPeers expectations.

    roic ranks: C=1, A=2, B=3, D=4; EY ranks: B=1, A=2, D=3, C=4;
    composites A=4, B=4, C=5, D=7 -> order A, B, C, D (tie by id).
    """
    ranked = rank_peers(
        [
            PeerDatum("A", 0.20, 0.10),
            PeerDatum("B", 0.15, 0.12),
            PeerDatum("C", 0.25, 0.05),
            PeerDatum("D", 0.10, 0.08),
        ]
    )
    assert [r.id for r in ranked] == ["A", "B", "C", "D"]
    assert (ranked[0].roic_rank, ranked[0].ey_rank, ranked[0].composite) == (2, 2, 4)
    assert (ranked[1].roic_rank, ranked[1].ey_rank, ranked[1].composite) == (3, 1, 4)
    assert (ranked[2].roic_rank, ranked[2].ey_rank, ranked[2].composite) == (1, 4, 5)
    assert (ranked[3].roic_rank, ranked[3].ey_rank, ranked[3].composite) == (4, 3, 7)


def test_rank_peers_null_factor_ranks_last() -> None:
    """Parity with the TS null case: a null factor is worse than any value."""
    ranked = rank_peers([PeerDatum("A", 0.20, 0.10), PeerDatum("E", None, 0.09)])
    e = next(r for r in ranked if r.id == "E")
    assert e.roic_rank == 2
    assert e.order == 2
    assert rank_peers([]) == []


def test_greenblatt_factors_golden() -> None:
    """ROIC: 20 / (100 + 50 - 30) = 1/6. EY: 20 / (10x10 + 50 - 30) = 1/6."""
    assert greenblatt_roic(20.0, 100.0, 50.0, 30.0) == pytest.approx(1 / 6)
    assert earnings_yield(20.0, 10.0, 10.0, 50.0, 30.0) == pytest.approx(1 / 6)
    assert greenblatt_roic(None, 100.0, 50.0, 30.0) is None
    assert greenblatt_roic(20.0, 100.0, 50.0, 150.0) is None  # invested capital 0


def test_relative_valuation_panel_golden() -> None:
    """Medians and percentiles over a 3-peer panel, computed by hand.

    P/E values 10, 20, 30 -> median 20; percentile of 20 = 100x2/3 = 66.67.
    Dividend yields 0.01, 0.03, 0.02 -> median 0.02.
    """
    panel = relative_valuation_panel(
        [
            PeerDatum("A", 0.20, 0.10, pe=10.0, dividend_yield=0.01),
            PeerDatum("B", 0.15, 0.12, pe=20.0, dividend_yield=0.03),
            PeerDatum("C", 0.25, 0.05, pe=30.0, dividend_yield=0.02),
        ]
    )
    assert panel.peer_median_pe == pytest.approx(20.0)
    assert panel.peer_median_dividend_yield == pytest.approx(0.02)
    assert panel.peer_median_ev_ebitda is None  # no values supplied anywhere
    row_b = next(r for r in panel.rows if r.id == "B")
    assert row_b.pe_percentile == pytest.approx(200 / 3)
    assert len(panel.ranks) == 3


# --------------------------------------------------------------------- A7


def test_dcf_midyear_golden() -> None:
    """One flow, stub 1.0: PV = (110 + 1402.5) / 1.1^0.5 = 1442.112166...

    (Same inputs as the SOTP golden: FCF1 = 110, TV = 1402.5, both
    discounted at exponent 0.5 under the mid-year convention.)
    """
    mid = dcf_midyear(100.0, [0.10], 0.10, 0.02)
    assert mid is not None
    assert mid.enterprise_value == pytest.approx(1442.1121662339583, rel=1e-9)
    assert mid.end_of_year_enterprise_value == pytest.approx(1375.0)
    assert mid.enterprise_value > mid.end_of_year_enterprise_value


def test_dcf_midyear_ratio_is_sqrt_at_stub_one() -> None:
    """At stub 1.0 every exponent drops by exactly 0.5, so mid/EOY = sqrt(1+r)."""
    mid = dcf_midyear(100.0, [0.10, 0.10, 0.10], 0.10, 0.02)
    assert mid is not None
    ratio = mid.enterprise_value / mid.end_of_year_enterprise_value
    assert ratio == pytest.approx(math.sqrt(1.1), rel=1e-9)


def test_dcf_midyear_stub_half_year() -> None:
    """Stub 0.5, one flow: exponent floors at 0, so EV = 110 + 1402.5 = 1512.5."""
    mid = dcf_midyear(100.0, [0.10], 0.10, 0.02, stub_fraction=0.5)
    assert mid is not None
    assert mid.enterprise_value == pytest.approx(1512.5)
    plain = dcf(100.0, [0.10], 0.10, 0.02)
    assert plain is not None
    assert mid.end_of_year_enterprise_value == pytest.approx(plain.enterprise_value)


def test_dcf_midyear_guards() -> None:
    """Invalid timing or DCF inputs yield None."""
    assert dcf_midyear(100.0, [0.10], 0.10, 0.02, stub_fraction=0.0) is None
    assert dcf_midyear(100.0, [0.10], 0.10, 0.02, stub_fraction=1.5) is None
    assert dcf_midyear(None, [0.10], 0.10, 0.02) is None
    assert dcf_midyear(100.0, [0.10], 0.02, 0.02) is None  # r <= g


# --------------------------------------------------------------------- D2


def test_cash_conversion_cycle_golden() -> None:
    """DSO/DIO/DPO by hand: revenue 365, receivables 36.5 -> DSO 36.5;
    COGS = 365 - 182.5 = 182.5, inventory 18.25 -> DIO 36.5;
    payables 9.125 -> DPO 18.25. CCC = 36.5 + 36.5 - 18.25 = 54.75.
    Second period: DSO 73.0, DIO 36.5, DPO 36.5 -> CCC 73.0.
    Change +18.25 = dDSO +36.5 + dDIO 0 - dDPO +18.25 (sign-flipped)."""
    s = _series(
        ["FY2024", "FY2025"],
        revenue=[365.0, 365.0],
        gross_profit=[182.5, 182.5],
        receivables=[36.5, 73.0],
        inventory=[18.25, 18.25],
        accounts_payable=[9.125, 18.25],
    )
    ccc = cash_conversion_cycle(s)
    assert ccc.rows[0].ccc == pytest.approx(54.75)
    assert ccc.rows[1].ccc == pytest.approx(73.0)
    assert ccc.change_days == pytest.approx(18.25)
    assert ccc.dso_contribution == pytest.approx(36.5)
    assert ccc.dio_contribution == pytest.approx(0.0)
    assert ccc.dpo_contribution == pytest.approx(-18.25)
    total = (ccc.dso_contribution or 0) + (ccc.dio_contribution or 0) + (ccc.dpo_contribution or 0)
    assert total == pytest.approx(ccc.change_days or 0)


def test_cash_conversion_cycle_missing_inventory() -> None:
    """No inventory anywhere (the pre-D1 adapter state): DIO/CCC stay None."""
    s = _series(
        ["FY2025"],
        revenue=[365.0],
        gross_profit=[182.5],
        receivables=[36.5],
        inventory=[None],
        accounts_payable=[9.125],
    )
    ccc = cash_conversion_cycle(s)
    assert ccc.rows[0].dso == pytest.approx(36.5)
    assert ccc.rows[0].dio is None
    assert ccc.rows[0].ccc is None
    assert ccc.change_days is None


# --------------------------------------------------------------------- D3


def test_earnings_quality_dashboard_golden() -> None:
    """Accruals (NI-OCF)/TA by hand: (120-100)/1000=0.02, (150-100)/1000=0.05,
    (180-100)/1000=0.08. Mean 0.05, latest 0.08, slope over indices 0,1,2
    is exactly 0.03 per period. OCF < NI in all 3 periods."""
    s = _series(
        ["FY2023", "FY2024", "FY2025"],
        net_income=[120.0, 150.0, 180.0],
        operating_cash_flow=[100.0, 100.0, 100.0],
        total_assets=[1000.0, 1000.0, 1000.0],
    )
    dash = earnings_quality_dashboard(s)
    assert dash.periods_compared == 3
    assert dash.periods_ocf_below_ni == 3
    assert dash.mean_accruals_ratio == pytest.approx(0.05)
    assert dash.latest_accruals_ratio == pytest.approx(0.08)
    assert dash.accruals_trend_per_period == pytest.approx(0.03)
    assert dash.rows[0].divergence == pytest.approx(-20.0)
    assert dash.rows[0].cash_conversion == pytest.approx(100 / 120)


# --------------------------------------------------------------------- E1


def test_ttm_series_golden() -> None:
    """Quarters 1..8: TTM at index 3 = 1+2+3+4 = 10; at index 7 = 5+6+7+8 = 26."""
    ttm = ttm_series([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
    assert ttm[:3] == [None, None, None]
    assert ttm[3] == pytest.approx(10.0)
    assert ttm[7] == pytest.approx(26.0)
    gapped = ttm_series([1.0, None, 3.0, 4.0, 5.0])
    assert gapped[3] is None and gapped[4] is None  # a gap poisons its windows


def test_ttm_statement_series_and_coverage() -> None:
    """40 synthetic quarters: flows TTM-summed, stocks carried at the quarter."""
    periods = [
        FiscalPeriod(
            period=f"Q{i}",
            period_end_date=f"20{20 + i // 4}-{(i % 4) * 3 + 3:02d}-30",
        )
        for i in range(40)
    ]
    s = StatementSeries(
        ticker="TST",
        currency="USD",
        periods=periods,
        revenue=[10.0] * 40,
        total_assets=[100.0] * 40,
    )
    ttm = ttm_statement_series(s)
    assert ttm.revenue[39] == pytest.approx(40.0)
    assert ttm.total_assets[39] == pytest.approx(100.0)  # stock: not summed
    cov = history_coverage(s)
    assert cov.n_periods == 40
    assert cov.meets_target is True
    assert cov.per_key_present["revenue"] == 40
    assert cov.per_key_missing["inventory"] == 40  # absent stays absent
    assert cov.span_years is not None and cov.span_years > 9.0


def _facts(
    revenue_entries: list[dict[str, object]],
    asset_entries: list[dict[str, object]],
) -> dict[str, object]:
    """Synthetic companyfacts-shaped document (SEC shape, invented values)."""
    return {
        "us-gaap": {
            "Revenues": {"units": {"USD": revenue_entries}},
            "Assets": {"units": {"USD": asset_entries}},
        }
    }


def test_parse_quarterly_statements_duration_filter() -> None:
    """Only ~90-day spans are quarters: the YTD (~181d) entry must be dropped.

    Q2 2025 (Apr-Jun, 91 days) revenue 300; a YTD entry (Jan-Jun) of 550
    and an annual entry must not appear. Assets are instants at quarter end.
    """
    facts = _facts(
        [
            {"start": "2025-04-01", "end": "2025-06-30", "val": 300, "form": "10-Q"},
            {"start": "2025-01-01", "end": "2025-06-30", "val": 550, "form": "10-Q"},
            {"start": "2024-07-01", "end": "2025-06-30", "val": 1100, "form": "10-K"},
            {"start": "2025-01-01", "end": "2025-03-31", "val": 250, "form": "10-Q"},
        ],
        [
            {"end": "2025-06-30", "val": 5000, "form": "10-Q"},
            {"end": "2025-03-31", "val": 4800, "form": "10-Q"},
        ],
    )
    stmts = parse_quarterly_statements(facts)
    assert len(stmts) == 2
    assert stmts[0].period_end_date == date(2025, 6, 30)  # most recent first
    assert stmts[0].is_annual is False
    assert stmts[0].period == "Q2 2025"
    assert stmts[0].revenue == Decimal(300)
    assert stmts[0].total_assets == Decimal(5000)
    assert stmts[1].revenue == Decimal(250)


def test_parse_quarterly_statements_empty() -> None:
    """No usable facts -> no statements (never fabricated quarters)."""
    assert parse_quarterly_statements({}) == []
    assert parse_quarterly_statements({"us-gaap": {}}) == []


# --------------------------------------------------------------------- E4


def _backtest_series() -> StatementSeries:
    """Eight annual periods; revenue grows 100 -> 240 by the final period."""
    n = 8
    return _series(
        [f"FY{2018 + i}" for i in range(n)],
        revenue=[100.0, 110.0, 121.0, 133.0, 146.0, 180.0, 210.0, 240.0],
        gross_profit=[50.0] * n,
        net_income=[10.0, 11.0, 12.0, 13.0, 14.0, 16.0, 18.0, 20.0],
        operating_cash_flow=[12.0] * n,
        total_assets=[200.0] * n,
        free_cash_flow=[5.0, 6.0, 7.0, 8.0, 10.0, 12.0, 14.0, 16.0],
        price=[20.0, 22.0, 24.0, 26.0, 30.0, 36.0, 42.0, 50.0],
    )


def test_backtest_as_of_three_periods_back() -> None:
    """As of index 4 (FY2022): forward window is 3 periods; realized revenue
    growth = 240/146 - 1; the snapshot sees only periods 0..4."""
    result = backtest_as_of(_backtest_series(), 4)
    assert result is not None
    assert result.snapshot.as_of_period == "FY2022"
    assert result.outcome.periods_forward == 3
    assert result.outcome.revenue_growth_realized == pytest.approx(240.0 / 146.0 - 1)
    assert result.outcome.fcf_growth_realized == pytest.approx(16.0 / 10.0 - 1)
    assert result.outcome.price_change == pytest.approx(50.0 / 30.0 - 1)
    # Snapshot Sloan uses the as-of period's own values: (14 - 12) / 200.
    assert result.snapshot.sloan_accruals == pytest.approx(0.01)
    assert result.snapshot.price == pytest.approx(30.0)


def test_backtest_no_look_ahead() -> None:
    """Truncation is strict: mutating later periods cannot change a snapshot."""
    s = _backtest_series()
    before = backtest_as_of(s, 4)
    s.revenue[7] = 99999.0
    s.net_income[6] = -500.0
    after = backtest_as_of(s, 4)
    assert before is not None and after is not None
    assert before.snapshot == after.snapshot
    assert before.outcome.revenue_growth_realized != after.outcome.revenue_growth_realized


def test_backtest_edges() -> None:
    """Last index / out of range -> None; truncate raises on programmer error."""
    s = _backtest_series()
    assert backtest_as_of(s, 7) is None
    assert backtest_as_of(s, 99) is None
    with pytest.raises(ValueError):
        truncate_series(s, 99)
    truncated = truncate_series(s, 2)
    assert len(truncated.periods) == 3
    assert truncated.revenue == [100.0, 110.0, 121.0]


# ------------------------------------------------------------- wiring (all)


def test_compute_quant_results_wave2_blocks() -> None:
    """The quant payload carries the Wave 2 blocks and names A5/A6 as missing
    (their inputs are not supplied by providers) instead of inventing them."""
    n = 6
    s = _series(
        [f"FY{2020 + i}" for i in range(n)],
        revenue=[100.0, 110.0, 121.0, 133.0, 146.0, 161.0],
        gross_profit=[40.0, 44.0, 48.0, 53.0, 58.0, 64.0],
        net_income=[10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
        operating_cash_flow=[12.0, 13.0, 14.0, 15.0, 16.0, 17.0],
        total_assets=[200.0, 210.0, 220.0, 230.0, 240.0, 250.0],
        free_cash_flow=[8.0, 9.0, 10.0, 11.0, 12.0, 13.0],
        receivables=[10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
        inventory=[5.0, 5.0, 6.0, 6.0, 7.0, 7.0],
        accounts_payable=[4.0, 4.0, 5.0, 5.0, 6.0, 6.0],
        eps_diluted=[1.0, 1.1, 1.2, 1.3, 1.4, 1.5],
        total_equity=[100.0, 105.0, 110.0, 115.0, 120.0, 125.0],
        shares_outstanding=[10.0] * n,
        price=[50.0] * n,
    )
    r = compute_quant_results(s, {"discount_rate": 0.10, "enterprise_value": 900.0})
    assert r["forensics"]["ccc_latest"]["period"] == "FY2025"
    assert r["forensics"]["earnings_quality"]["periods_compared"] == 6
    assert r["valuation"]["dcf_midyear_enterprise_value"] is not None
    assert (
        r["valuation"]["dcf_midyear_enterprise_value"]
        > r["valuation"]["dcf_end_of_year_enterprise_value"]
    )
    assert r["valuation"]["forecast_conclusion"] is not None
    assert len(r["valuation"]["forecast_steps"]) == 5
    assert r["backtest"]["as_of_period"] == "FY2022"
    assert r["history"]["n_periods"] == 6
    assert any(m.startswith("segment_dcf") for m in r["missing_inputs"])
    assert any(m.startswith("relative_valuation_panel") for m in r["missing_inputs"])


def test_quant_api_response_carries_wave2_blocks() -> None:
    """Gate 49 regression: the typed QuantAPIResponse must not silently drop
    the Wave 2 blocks (pydantic ignores unknown keys by default, so without
    explicit payload fields the REST/MCP surface would lose them while the
    report kept them)."""
    from datetime import UTC, datetime

    from research_analyst.api_models import QuantAPIResponse

    n = 6
    s = _series(
        [f"FY{2020 + i}" for i in range(n)],
        revenue=[100.0, 110.0, 121.0, 133.0, 146.0, 161.0],
        gross_profit=[40.0, 44.0, 48.0, 53.0, 58.0, 64.0],
        net_income=[10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
        operating_cash_flow=[12.0, 13.0, 14.0, 15.0, 16.0, 17.0],
        total_assets=[200.0, 210.0, 220.0, 230.0, 240.0, 250.0],
        free_cash_flow=[8.0, 9.0, 10.0, 11.0, 12.0, 13.0],
        receivables=[10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
        inventory=[5.0, 5.0, 6.0, 6.0, 7.0, 7.0],
        accounts_payable=[4.0, 4.0, 5.0, 5.0, 6.0, 6.0],
        eps_diluted=[1.0, 1.1, 1.2, 1.3, 1.4, 1.5],
        total_equity=[100.0, 105.0, 110.0, 115.0, 120.0, 125.0],
        shares_outstanding=[10.0] * n,
        price=[50.0] * n,
    )
    r = compute_quant_results(s, {"discount_rate": 0.10, "enterprise_value": 900.0})
    resp = QuantAPIResponse(
        ticker="TST",
        generated_at=datetime.now(UTC),
        trends=r["trends"],
        forensics=r["forensics"],
        valuation=r["valuation"],
        allocation=r["allocation"],
        backtest=r["backtest"],
        history=r["history"],
        missing_inputs=r["missing_inputs"],
        assumptions=r["assumptions"],
    )
    d = resp.model_dump(mode="json")
    assert d["forensics"]["ccc_latest"]["period"] == "FY2025"
    assert d["forensics"]["earnings_quality"]["periods_compared"] == 6
    assert d["valuation"]["dcf_midyear_enterprise_value"] is not None
    assert len(d["valuation"]["forecast_steps"]) == 5
    assert d["backtest"]["as_of_period"] == "FY2022"
    assert d["history"]["n_periods"] == 6
