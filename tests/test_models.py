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

"""Tests for core data models — validates typing, serialization, and edge cases.

Every model used in the pipeline must:
  - Serialize to JSON (for API responses)
  - Deserialize from JSON (for caching)
  - Handle None/missing fields gracefully
  - Validate inputs (reject bad data, don't silently accept)
"""
# Module: tests/test_models.py | Version: 0.1.0 | Updated: 2026-05-15

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from research_analyst.enums import (
    ReportType,
    RiskCategory,
    RiskDuration,
    RiskNature,
    ScenarioType,
    SecurityType,
)
from research_analyst.models import (
    Assumption,
    CompanyProfile,
    FinancialStatement,
    PriceData,
    PriceSeries,
    ReportOutput,
    ReportSection,
    ResearchRequest,
    StructuredRisk,
    TechnicalIndicators,
    ValuationRange,
    ValuationScenario,
)

# ---------------------------------------------------------------------------
# ResearchRequest
# ---------------------------------------------------------------------------

class TestResearchRequest:
    """Test ResearchRequest validation and defaults."""

    def test_basic_creation(self) -> None:
        """Verify a research request defaults to the comprehensive report type and no comparison
        tickers."""
        req = ResearchRequest(ticker="AAPL")
        assert req.ticker == "AAPL"
        assert req.report_types == [ReportType.COMPREHENSIVE]
        assert req.compare_tickers == []

    def test_ticker_uppercase(self) -> None:
        """Verify a lowercase ticker is normalized to uppercase."""
        req = ResearchRequest(ticker="aapl")
        assert req.ticker == "AAPL"

    def test_ticker_strip(self) -> None:
        """Verify surrounding whitespace is stripped and the ticker uppercased."""
        req = ResearchRequest(ticker="  msft  ")
        assert req.ticker == "MSFT"

    def test_ticker_too_long(self) -> None:
        # Cap is 20 (aligned across API/provider/model 2026-10-15 so
        # suffixed international tickers like RELIANCE.NS fit).
        """Verify a 21-character ticker exceeds the aligned 20-character cap and is rejected."""
        with pytest.raises(Exception):
            ResearchRequest(ticker="A" * 21)

    def test_ticker_international_suffix_fits(self) -> None:
        """Verify a suffixed international ticker (RELIANCE.NS) fits the 20-character cap."""
        req = ResearchRequest(ticker="RELIANCE.NS")
        assert req.ticker == "RELIANCE.NS"

    def test_ticker_empty(self) -> None:
        """Verify an empty ticker is rejected."""
        with pytest.raises(Exception):
            ResearchRequest(ticker="")

    def test_compare_tickers_uppercase(self) -> None:
        """Verify comparison tickers are normalized to uppercase."""
        req = ResearchRequest(ticker="AAPL", compare_tickers=["msft", "goog"])
        assert req.compare_tickers == ["MSFT", "GOOG"]

    def test_custom_report_types(self) -> None:
        """Verify an explicit report-type list is kept as given."""
        req = ResearchRequest(
            ticker="AAPL",
            report_types=[ReportType.LONG_TERM, ReportType.TACTICAL],
        )
        assert len(req.report_types) == 2


# ---------------------------------------------------------------------------
# ReportType parsing
# ---------------------------------------------------------------------------

class TestReportType:
    """Test ReportType.from_user_input parsing."""

    def test_none_default(self) -> None:
        """Verify missing report-type input defaults to comprehensive."""
        assert ReportType.from_user_input(None) == [ReportType.COMPREHENSIVE]

    def test_empty_default(self) -> None:
        """Verify empty report-type input defaults to comprehensive."""
        assert ReportType.from_user_input("") == [ReportType.COMPREHENSIVE]

    def test_all(self) -> None:
        """Verify the input 'all' expands to all three report types."""
        result = ReportType.from_user_input("all")
        assert ReportType.LONG_TERM in result
        assert ReportType.TACTICAL in result
        assert ReportType.COMPREHENSIVE in result

    def test_full_package(self) -> None:
        """Verify the input 'full package' expands to all three report types."""
        result = ReportType.from_user_input("full package")
        assert len(result) == 3

    def test_institutional(self) -> None:
        """Verify the input 'institutional' expands to all three report types."""
        result = ReportType.from_user_input("institutional")
        assert len(result) == 3

    def test_long_term(self) -> None:
        """Verify the input 'long_term' selects only the long-term report type."""
        assert ReportType.from_user_input("long_term") == [ReportType.LONG_TERM]

    def test_tactical(self) -> None:
        """Verify the input 'tactical' selects only the tactical report type."""
        assert ReportType.from_user_input("tactical") == [ReportType.TACTICAL]

    def test_comprehensive(self) -> None:
        """Verify the input 'comprehensive' selects only the comprehensive report type."""
        assert ReportType.from_user_input("comprehensive") == [ReportType.COMPREHENSIVE]

    def test_unknown_falls_back(self) -> None:
        """Verify an unknown report-type input falls back to comprehensive."""
        assert ReportType.from_user_input("garbage") == [ReportType.COMPREHENSIVE]


# ---------------------------------------------------------------------------
# CompanyProfile
# ---------------------------------------------------------------------------

class TestCompanyProfile:
    """Test CompanyProfile creation and serialization."""

    def test_basic(self) -> None:
        """Verify a company profile stores its ticker, security type, and market cap as given."""
        p = CompanyProfile(
            ticker="AAPL",
            name="Apple Inc.",
            security_type=SecurityType.EQUITY,
            sector="Technology",
            market_cap=Decimal("3000000000000"),
        )
        assert p.ticker == "AAPL"
        assert p.security_type == SecurityType.EQUITY
        assert p.market_cap == Decimal("3000000000000")

    def test_json_roundtrip(self) -> None:
        """Verify a company profile survives a JSON dump-and-validate round trip unchanged."""
        p = CompanyProfile(
            ticker="SPY",
            name="SPDR S&P 500 ETF",
            security_type=SecurityType.ETF,
        )
        data = p.model_dump(mode="json")
        p2 = CompanyProfile.model_validate(data)
        assert p2.ticker == "SPY"
        assert p2.security_type == SecurityType.ETF


# ---------------------------------------------------------------------------
# FinancialStatement
# ---------------------------------------------------------------------------

class TestFinancialStatement:
    """Test FinancialStatement with typical and edge-case data."""

    def test_all_none(self) -> None:
        """All optional fields default to None without crashing."""
        fs = FinancialStatement(period="FY2025")
        assert fs.revenue is None
        assert fs.gross_margin is None

    def test_with_data(self) -> None:
        """Verify a financial statement stores its revenue and computed margin fields as given."""
        fs = FinancialStatement(
            period="FY2025",
            period_end_date=date(2025, 12, 31),
            revenue=Decimal("400000000000"),
            net_income=Decimal("100000000000"),
            gross_margin=0.45,
            operating_margin=0.30,
            roe=0.15,
        )
        assert fs.revenue == Decimal("400000000000")
        assert fs.gross_margin == 0.45


# ---------------------------------------------------------------------------
# PriceSeries
# ---------------------------------------------------------------------------

class TestPriceSeries:
    """Test PriceSeries with empty and populated data."""

    def test_empty(self) -> None:
        """Verify an empty price series has no bars and a missing (None) current price — missing
        never reads as 0.0."""
        ps = PriceSeries(
            ticker="TEST",
            data=[],
            period_start=date.today(),
            period_end=date.today(),
        )
        assert ps.data == []
        assert ps.current_price is None  # missing stays missing, never 0.0

    def test_with_data(self) -> None:
        """Verify a price series with one bar reports that bar's close as the current price."""
        pd1 = PriceData(
            date=date(2025, 1, 2), open=150.0, high=155.0,
            low=149.0, close=154.0, adj_close=154.0, volume=1000000,
        )
        ps = PriceSeries(
            ticker="TEST",
            data=[pd1],
            period_start=pd1.date,
            period_end=pd1.date,
            current_price=154.0,
        )
        assert ps.current_price == 154.0
        assert len(ps.data) == 1


# ---------------------------------------------------------------------------
# ValuationRange
# ---------------------------------------------------------------------------

class TestValuationRange:
    """Test ValuationRange and ASCII chart generation."""

    def test_ascii_chart(self) -> None:
        """Verify the valuation ASCII chart lists every scenario label with its implied price range.
        """
        vr = ValuationRange(
            ticker="TEST",
            current_price=200.0,
            scenarios=[
                ValuationScenario(
                    scenario_type=ScenarioType.BULL, label="Bull Case",
                    assumptions=[], implied_price_low=240.0, implied_price_high=260.0,
                ),
                ValuationScenario(
                    scenario_type=ScenarioType.BASE, label="Base Case",
                    assumptions=[], implied_price_low=190.0, implied_price_high=210.0,
                ),
                ValuationScenario(
                    scenario_type=ScenarioType.BEAR, label="Bear Case",
                    assumptions=[], implied_price_low=140.0, implied_price_high=160.0,
                ),
            ],
        )
        chart = vr.ascii_chart()
        assert "Bull Case" in chart
        assert "Base Case" in chart
        assert "Bear Case" in chart
        assert "$240" in chart
        assert "$160" in chart

    def test_empty_scenarios(self) -> None:
        """Verify the valuation ASCII chart is empty when there are no scenarios."""
        vr = ValuationRange(ticker="TEST", current_price=100.0, scenarios=[])
        assert vr.ascii_chart() == ""


# ---------------------------------------------------------------------------
# StructuredRisk
# ---------------------------------------------------------------------------

class TestStructuredRisk:
    """Test StructuredRisk model."""

    def test_creation(self) -> None:
        """Verify a structured risk stores its fields and defaults mitigants and second-order
        effects to empty lists."""
        risk = StructuredRisk(
            title="Test Risk",
            description="A test risk for validation.",
            category=RiskCategory.OPERATIONAL,
            probability="Medium (20-50%)",
            impact="High",
            timing=RiskDuration.NEAR_TERM,
            nature=RiskNature.TRANSITORY,
        )
        assert risk.title == "Test Risk"
        assert risk.category == RiskCategory.OPERATIONAL
        assert risk.mitigants == []
        assert risk.second_order_effects == []


# ---------------------------------------------------------------------------
# ReportOutput
# ---------------------------------------------------------------------------

class TestReportOutput:
    """Test ReportOutput Markdown rendering."""

    def test_to_markdown(self) -> None:
        """Verify a report renders to markdown containing the ticker, the step heading, the section
        title, and the disclaimer."""
        report = ReportOutput(
            report_type=ReportType.COMPREHENSIVE,
            ticker="AAPL",
            title="AAPL - Comprehensive Research Report",
            generated_at=datetime(2026, 5, 14, 10, 0, tzinfo=UTC),
            sections=[
                ReportSection(
                    step_number=1,
                    title="Executive Summary",
                    content="Apple is a technology company.",
                ),
            ],
        )
        md = report.to_markdown()
        assert "AAPL" in md
        assert "Executive Summary" in md
        assert "Step 1" in md
        assert "Disclaimer" in md

    def test_disclaimer_always_present(self) -> None:
        """Verify every rendered report carries the informational-purposes disclaimer, even with no
        sections."""
        report = ReportOutput(
            report_type=ReportType.TACTICAL,
            ticker="TEST",
            title="Test",
            generated_at=datetime.now(UTC),
            sections=[],
        )
        md = report.to_markdown()
        assert "informational purposes only" in md.lower()


# ---------------------------------------------------------------------------
# TechnicalIndicators
# ---------------------------------------------------------------------------

class TestTechnicalIndicators:
    """Test TechnicalIndicators defaults and edge cases."""

    def test_defaults(self) -> None:
        """Verify technical indicators default every indicator to missing (None) and the
        level/pattern lists to empty."""
        ti = TechnicalIndicators(ticker="TEST", as_of_date=date.today())
        assert ti.rsi_14 is None
        assert ti.macd is None
        assert ti.support_levels == []
        assert ti.patterns_detected == []


# ---------------------------------------------------------------------------
# Assumption
# ---------------------------------------------------------------------------

class TestAssumption:
    """Test Assumption model."""

    def test_basic(self) -> None:
        """Verify an assumption stores its label, value, source, and confidence."""
        a = Assumption(
            label="Revenue Growth",
            value="8.5%",
            source="Historical 3Y CAGR",
            confidence="Medium",
        )
        assert a.label == "Revenue Growth"
        assert a.confidence == "Medium"

    def test_data_gap_assumption(self) -> None:
        """Verify a data-gap assumption can record that its value is an assumption used because data
        was unavailable."""
        a = Assumption(
            label="WACC",
            value="9.0%",
            source="Data not available; assumption used: industry average",
            confidence="Low",
        )
        assert "Data not available" in a.source
