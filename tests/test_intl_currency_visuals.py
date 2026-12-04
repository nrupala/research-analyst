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

"""Tests for the Slice A.3d currency sweep in VisualEngine (reports/visuals.py).

Every money-bearing visual method now renders in the security's own currency:
  * methods that receive ``profile`` read ``profile.currency`` internally
    (``table_key_metrics``);
  * the other seven take a ``currency: str | None = None`` keyword.
USD / None stays byte-identical to the pre-sweep output; INR localises to the
rupee symbol; CHF uses the trailing-space "CHF " form.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from research_analyst.enums import ScenarioType, SecurityType
from research_analyst.models import (
    CompanyProfile,
    Competitor,
    DividendAnalysis,
    FinancialStatement,
    ValuationRange,
    ValuationScenario,
)
from research_analyst.reports.visuals import VisualEngine

RUPEE = "\u20b9"


def _profile(currency: str) -> CompanyProfile:
    """Build a company-profile fixture in the given reporting currency."""
    return CompanyProfile(
        ticker="TEST",
        name="Test Co",
        security_type=SecurityType.EQUITY,
        sector="Technology",
        industry="Software",
        market_cap=Decimal("2500000000"),
        employees=1000,
        currency=currency,
        description="A test company.",
    )


def _fin(period: str) -> FinancialStatement:
    """Build a financial-statement fixture for a fiscal year with round revenue, profit, margin, and
    ratio values."""
    return FinancialStatement(
        period=period,
        period_end_date=date(int(period[-4:]), 12, 31),
        revenue=Decimal("1000000000"),
        gross_profit=Decimal("400000000"),
        operating_income=Decimal("300000000"),
        net_income=Decimal("200000000"),
        free_cash_flow=Decimal("150000000"),
        gross_margin=0.40,
        operating_margin=0.30,
        net_margin=0.20,
        eps_diluted=5.0,
        roe=0.15,
        debt_to_equity=0.5,
    )


def _financials() -> list[FinancialStatement]:
    """Build the two-year financials fixture (FY2025 and FY2024)."""
    return [_fin("FY2025"), _fin("FY2024")]


def _valuation() -> ValuationRange:
    """Build a valuation-range fixture: current price 100 with one base-case scenario spanning 90 to
    110."""
    scenario = ValuationScenario(
        scenario_type=next(iter(ScenarioType)),
        label="Base Case",
        assumptions=[],
        implied_price_low=90.0,
        implied_price_high=110.0,
    )
    return ValuationRange(ticker="TEST", current_price=100.0, scenarios=[scenario])


def _div() -> DividendAnalysis:
    """Build a dividend-analysis fixture: a payer with a rising three-year dividend history."""
    return DividendAnalysis(
        ticker="TEST",
        pays_dividend=True,
        annual_dividend_rate=2.5,
        current_yield=0.025,
        annual_dividends={"2023": 2.0, "2024": 2.25, "2025": 2.5},
    )


def _txt(rv) -> str:
    """Flatten a rendered visual to searchable text: its content (JSON re-serialized without ASCII
    escaping when applicable) plus its caption."""
    body = rv.content or ""
    if body.startswith("{"):
        try:
            body = json.dumps(json.loads(body), ensure_ascii=False)
        except ValueError:
            pass
    return body + "\n" + (rv.caption or "")


class TestVisualsCurrencyUSD:
    def test_financial_trends(self):
        """Verify the USD financial-trends chart labels revenue in billions of dollars and uses no
        rupee sign."""
        t = _txt(VisualEngine.svg_financial_trends(_financials(), "TEST"))
        assert "Revenue ($B)" in t
        assert "Revenue in billions USD" in t
        assert RUPEE not in t

    def test_scenario_valuation(self):
        """Verify the USD scenario chart labels price in dollars and renders the 90–110 range with
        dollar signs."""
        t = _txt(VisualEngine.svg_scenario_valuation(_valuation()))
        assert "Price ($)" in t
        assert "$90 \u2013 $110" in t  # em-dash range (Phase 3 presentation polish)
        assert RUPEE not in t

    def test_ascii_scenario(self):
        """Verify the USD ASCII scenario chart states the current price with a dollar sign."""
        assert "Current price: $100.00." in _txt(VisualEngine.ascii_scenario_chart(_valuation()))

    def test_key_metrics(self):
        """Verify the USD key-metrics table prices and sizes the company in dollars and uses no
        rupee sign."""
        t = _txt(VisualEngine.table_key_metrics(_profile("USD"), _financials(), 100.0, 20.0))
        assert "| **Current Price** | $100.00 |" in t
        assert "$2.5B" in t
        assert RUPEE not in t

    def test_peer_comparison(self):
        """Verify the USD peer table heads market cap in billions of dollars and uses no rupee sign.
        """
        peers = [Competitor(ticker="PR", name="Peer", market_cap=Decimal("5000000000"))]
        t = _txt(VisualEngine.table_peer_comparison("TEST", peers))
        assert "Mkt Cap ($B)" in t
        assert "$5.0" in t
        assert RUPEE not in t

    def test_financial_summary(self):
        """Verify the USD financial summary renders revenue in billions of dollars and no rupee
        sign."""
        t = _txt(VisualEngine.table_financial_summary(_financials()))
        assert "$1.00B" in t
        assert RUPEE not in t

    def test_dividend_summary(self):
        """Verify the USD dividend summary shows the annual rate in dollars per share and no rupee
        sign."""
        t = _txt(VisualEngine.table_dividend_summary(_div()))
        assert "| **Annual Rate** | $2.50/share |" in t
        assert RUPEE not in t

    def test_dividend_history(self):
        """Verify the USD dividend-history chart labels DPS in dollars and uses no rupee sign."""
        t = _txt(VisualEngine.svg_dividend_history(_div()))
        assert "DPS ($)" in t
        assert RUPEE not in t


class TestVisualsCurrencyINR:
    def test_financial_trends(self):
        """Verify the INR financial-trends chart labels revenue in billions of rupees, with no
        dollar-billions label."""
        t = _txt(VisualEngine.svg_financial_trends(_financials(), "TEST", currency="INR"))
        assert f"Revenue ({RUPEE}B)" in t
        assert "Revenue in billions INR" in t
        assert "($B)" not in t

    def test_scenario_valuation(self):
        """Verify the INR scenario chart labels price in rupees and renders the range with rupee
        signs."""
        t = _txt(VisualEngine.svg_scenario_valuation(_valuation(), currency="INR"))
        assert f"Price ({RUPEE})" in t
        assert f"{RUPEE}90 \u2013 {RUPEE}110" in t  # em-dash range (Phase 3 polish)

    def test_ascii_scenario(self):
        """Verify the INR ASCII scenario chart states the current price with the rupee sign."""
        out = _txt(VisualEngine.ascii_scenario_chart(_valuation(), currency="INR"))
        assert f"Current price: {RUPEE}100.00." in out

    def test_key_metrics(self):
        """Verify the INR key-metrics table prices and sizes the company in rupees."""
        t = _txt(VisualEngine.table_key_metrics(_profile("INR"), _financials(), 100.0, 20.0))
        assert f"| **Current Price** | {RUPEE}100.00 |" in t
        assert f"{RUPEE}2.5B" in t

    def test_peer_comparison(self):
        """Verify the INR peer table heads market cap in billions of rupees."""
        peers = [Competitor(ticker="PR", name="Peer", market_cap=Decimal("5000000000"))]
        t = _txt(VisualEngine.table_peer_comparison("TEST", peers, currency="INR"))
        assert f"Mkt Cap ({RUPEE}B)" in t
        assert f"{RUPEE}5.0" in t

    def test_financial_summary(self):
        """Verify the INR financial summary renders revenue in billions of rupees."""
        t = _txt(VisualEngine.table_financial_summary(_financials(), currency="INR"))
        assert f"{RUPEE}1.00B" in t

    def test_dividend_summary(self):
        """Verify the INR dividend summary shows the annual rate in rupees per share."""
        t = _txt(VisualEngine.table_dividend_summary(_div(), currency="INR"))
        assert f"| **Annual Rate** | {RUPEE}2.50/share |" in t

    def test_dividend_history(self):
        """Verify the INR dividend-history chart labels DPS in rupees."""
        t = _txt(VisualEngine.svg_dividend_history(_div(), currency="INR"))
        assert f"DPS ({RUPEE})" in t


class TestVisualsCurrencyCHF:
    def test_chf_trailing_space(self):
        """Verify CHF amounts render with the code prefix and its trailing space (CHF 100.00)."""
        t = _txt(VisualEngine.table_key_metrics(_profile("CHF"), _financials(), 100.0, 20.0))
        assert "| **Current Price** | CHF 100.00 |" in t
