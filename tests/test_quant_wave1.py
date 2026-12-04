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

"""Wave 1 quant build tests (2026-12-02): D1, A1, A2, A3, E5, E3.

- D1: inventory + accounts payable flow from both statement providers
  through the adapter, so working-capital days (DIO/DPO) compute.
- A1: WACC build-up golden values (hand-computed Hamada/CAPM chain).
- A2: Monte Carlo DCF — zero-dispersion golden value, seeded
  reproducibility, path exclusion accounting, per-share bridge.
- A3: fade schedule golden values.
- E5: mean-reversion path golden values (exact half-life point).
- E3: lineage block carries source + as-of per input series.
- Wiring: compute_quant_results surfaces every Wave 1 block, and a
  data-poor series degrades to named missing inputs, never inventions.

All fixtures are synthetic. No live network.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from research_analyst.models import FinancialStatement
from research_analyst.providers.market_data import MarketDataProvider
from research_analyst.providers.sec_edgar import SECEdgarProvider
from research_analyst.quant_engine import trends, valuation
from research_analyst.quant_engine.adapter import (
    from_financial_statements,
    missing_series_inputs,
)
from research_analyst.quant_engine.forensics import working_capital_days
from research_analyst.quant_engine.series import FiscalPeriod, StatementSeries
from research_analyst.reports.quant_section import compute_quant_results

# ---------------------------------------------------------------------------
# A3 — fade schedules
# ---------------------------------------------------------------------------


def test_fade_growth_rates_golden():
    """Linear fade 20% -> 2% over 5 years hits the hand-computed schedule."""
    rates = valuation.fade_growth_rates(0.20, 0.02, 5)
    assert rates == pytest.approx([0.164, 0.128, 0.092, 0.056, 0.02])
    # No cliff: the final year IS the terminal rate, approached smoothly.
    assert rates[-1] == pytest.approx(0.02)


def test_fade_growth_rates_null_semantics():
    """Missing rates or a non-positive horizon yield None, never a guess."""
    assert valuation.fade_growth_rates(None, 0.02, 5) is None
    assert valuation.fade_growth_rates(0.20, None, 5) is None
    assert valuation.fade_growth_rates(0.20, 0.02, 0) is None
    assert valuation.fade_growth_rates(0.20, 0.02, True) is None  # bool is not an int


# ---------------------------------------------------------------------------
# A1 — WACC build-up
# ---------------------------------------------------------------------------


def test_wacc_buildup_golden_target_weights():
    """Hand-computed Hamada/CAPM chain with a 60/40 target structure.

    D/E = 300/700 = 0.428571; beta_u = 1.2 / (1 + 0.75 x 0.428571) = 0.908108;
    D/E_t = 0.4/0.6 = 0.666667; beta_r = 0.908108 x 1.5 = 1.362162;
    re = 0.04 + 1.362162 x 0.05 = 0.108108; rd_at = 0.06 x 0.75 = 0.045;
    WACC = 0.6 x 0.108108 + 0.4 x 0.045 = 0.082865.
    """
    r = valuation.wacc_buildup(1.2, 0.04, 0.05, 0.25, 0.06, 700.0, 300.0, 0.6, 0.4)
    assert r.missing == []
    assert r.weights_basis == "target"
    assert r.debt_equity_current == pytest.approx(0.42857142857142855)
    assert r.unlevered_beta == pytest.approx(0.908108108108108)
    assert r.relevered_beta == pytest.approx(1.362162162162162)
    assert r.cost_of_equity == pytest.approx(0.10810810810810811)
    assert r.after_tax_cost_of_debt == pytest.approx(0.045)
    assert r.wacc == pytest.approx(0.08286486486486487)


def test_wacc_buildup_current_market_weights_relever_to_same_beta():
    """Without target weights the relever lands back on the observed beta."""
    r = valuation.wacc_buildup(1.2, 0.04, 0.05, 0.25, 0.06, 700.0, 300.0)
    assert r.missing == []
    assert r.weights_basis == "current_market"
    assert r.equity_weight == pytest.approx(0.7)
    assert r.debt_weight == pytest.approx(0.3)
    assert r.relevered_beta == pytest.approx(1.2)
    assert r.cost_of_equity == pytest.approx(0.10)
    assert r.wacc == pytest.approx(0.7 * 0.10 + 0.3 * 0.045)


def test_wacc_buildup_missing_inputs_are_named():
    """A missing beta and an impossible tax rate null the build-up by name."""
    r = valuation.wacc_buildup(None, 0.04, 0.05, 1.0, 0.06, 700.0, 300.0)
    assert r.wacc is None
    assert "leveredBeta" in r.missing
    assert "taxRate" in r.missing


def test_wacc_buildup_half_specified_target_is_not_guessed():
    """Only one target weight: the build-up refuses rather than inventing."""
    r = valuation.wacc_buildup(1.2, 0.04, 0.05, 0.25, 0.06, 700.0, 300.0, 0.6, None)
    assert r.wacc is None
    assert "targetDebtWeight" in r.missing


# ---------------------------------------------------------------------------
# A2 — Monte Carlo DCF
# ---------------------------------------------------------------------------


def test_monte_carlo_zero_dispersion_matches_hand_dcf():
    """With every sd = 0 all paths equal the deterministic fade DCF.

    Hand check: revenue 1000, fade 10% -> 2.5% over 5y, margin 12%,
    r = 9%: FCF = [130.20, 139.31, 146.98, 152.85, 156.68];
    EV = PV(explicit) + PV(Gordon TV) = 2166.082358...
    """
    mc = valuation.monte_carlo_dcf(1000.0, 0.10, 0.0, 0.12, 0.0, 0.09, 0.0, 0.025, 5, 50, 42)
    assert mc.missing == []
    assert mc.n_included == 50 and mc.n_excluded == 0
    assert mc.p10 == pytest.approx(2166.0823580012484, rel=1e-9)
    assert mc.p50 == pytest.approx(2166.0823580012484, rel=1e-9)
    assert mc.p90 == pytest.approx(2166.0823580012484, rel=1e-9)
    assert mc.stdev == pytest.approx(0.0, abs=1e-9)


def test_monte_carlo_per_share_bridge():
    """Per-share percentiles are (EV - net debt) / shares, exactly."""
    mc = valuation.monte_carlo_dcf(
        1000.0,
        0.10,
        0.0,
        0.12,
        0.0,
        0.09,
        0.0,
        0.025,
        5,
        10,
        7,
        net_debt=166.0823580012484,
        shares_outstanding=100.0,
    )
    assert mc.per_share_p50 == pytest.approx(20.0, rel=1e-9)


def test_monte_carlo_seeded_reproducibility():
    """Same seed -> identical output; different seed -> different output."""
    args = (1000.0, 0.10, 0.03, 0.12, 0.02, 0.09, 0.01, 0.025, 5, 500)
    a = valuation.monte_carlo_dcf(*args, seed=42)
    b = valuation.monte_carlo_dcf(*args, seed=42)
    c = valuation.monte_carlo_dcf(*args, seed=43)
    assert a.p50 == b.p50 and a.p10 == b.p10 and a.p90 == b.p90
    assert c.p50 != a.p50
    assert a.p10 < a.p50 < a.p90


def test_monte_carlo_all_paths_excluded_is_reported():
    """r below terminal growth on every path: excluded, counted, named."""
    mc = valuation.monte_carlo_dcf(1000.0, 0.10, 0.0, 0.12, 0.0, 0.02, 0.0, 0.025, 5, 25, 42)
    assert mc.n_included == 0 and mc.n_excluded == 25
    assert mc.p50 is None
    assert "allPathsExcluded" in mc.missing


def test_monte_carlo_missing_inputs_are_named():
    """Missing revenue and a negative dispersion null the result by name."""
    mc = valuation.monte_carlo_dcf(None, 0.10, -0.01, 0.12, 0.0, 0.09, 0.0, 0.025, 5, 25, 42)
    assert mc.p50 is None
    assert "revenue0" in mc.missing
    assert "growthSd" in mc.missing


# ---------------------------------------------------------------------------
# E5 — mean reversion
# ---------------------------------------------------------------------------


def test_mean_reversion_path_golden():
    """30% -> 10% with a 2-year half-life: the gap halves every 2 years."""
    path = trends.mean_reversion_path(0.30, 0.10, 4, 2.0)
    assert path == pytest.approx([0.2414213562373095, 0.2, 0.17071067811865476, 0.15])
    assert path[1] == pytest.approx(0.2)  # exactly one half-life: gap 0.20 -> 0.10


def test_mean_reversion_path_null_semantics():
    """Missing values or a non-positive half-life yield None."""
    assert trends.mean_reversion_path(None, 0.10, 4, 2.0) is None
    assert trends.mean_reversion_path(0.30, 0.10, 4, 0.0) is None
    assert trends.mean_reversion_path(0.30, 0.10, 0, 2.0) is None


# ---------------------------------------------------------------------------
# D1 — full balance-sheet ingestion
# ---------------------------------------------------------------------------


def _series_with_balance_sheet() -> StatementSeries:
    """One-period series carrying the full D1 balance sheet."""
    return StatementSeries(
        ticker="SYNTH",
        currency="USD",
        periods=[FiscalPeriod(period="FY2024", period_end_date="2024-12-31")],
        revenue=[1000.0],
        gross_profit=[600.0],
        receivables=[100.0],
        inventory=[80.0],
        accounts_payable=[50.0],
    )


def test_working_capital_days_golden():
    """DSO/DIO/DPO hand values: 36.5 / 73.0 / 45.625 days."""
    days = working_capital_days(_series_with_balance_sheet(), 0)
    assert days is not None
    assert days.dso == pytest.approx(36.5)  # 100 / 1000 x 365
    assert days.dio == pytest.approx(73.0)  # 80 / 400 (COGS) x 365
    assert days.dpo == pytest.approx(45.625)  # 50 / 400 (COGS) x 365


def test_adapter_maps_inventory_and_payables():
    """FinancialStatement inventory/AP survive the adapter (D1's core gap)."""
    stmt = FinancialStatement(
        period="FY2024",
        period_end_date=date(2024, 12, 31),
        revenue=Decimal(1000),
        inventory=Decimal(80),
        accounts_payable=Decimal(50),
        source="SEC EDGAR companyfacts XBRL",
    )
    series = from_financial_statements([stmt], "SYNTH")
    assert series.inventory == [80.0]
    assert series.accounts_payable == [50.0]
    missing = missing_series_inputs(series)
    assert "inventory" not in missing
    assert "accounts_payable" not in missing


def test_adapter_reports_inventory_gap_when_absent():
    """Without the fields the gap is named, never silently zero-filled."""
    stmt = FinancialStatement(period="FY2024", period_end_date=date(2024, 12, 31))
    series = from_financial_statements([stmt], "SYNTH")
    assert series.inventory == [None]
    assert "inventory" in missing_series_inputs(series)
    assert "accounts_payable" in missing_series_inputs(series)


def _sec_facts_with_d1() -> dict:
    """Minimal companyfacts doc including the D1 concepts."""

    def unit(v):
        return {"units": {"USD": [{"form": "10-K", "end": "2024-12-31", "val": v}]}}

    return {
        "facts": {
            "us-gaap": {
                "Revenues": unit(100000),
                "Assets": unit(200000),
                "InventoryNet": unit(9000),
                "AccountsPayableCurrent": unit(7000),
            }
        }
    }


def test_sec_edgar_maps_inventory_and_payables():
    """The EDGAR builder ingests InventoryNet + AccountsPayableCurrent."""
    provider = SECEdgarProvider()
    provider._resolve_cik = AsyncMock(return_value="320193")
    provider._get = AsyncMock(return_value=_sec_facts_with_d1())
    stmts = asyncio.run(provider.get_financials("SYNTH"))
    assert len(stmts) == 1
    assert stmts[0].inventory == 9000
    assert stmts[0].accounts_payable == 7000
    assert stmts[0].source == "SEC EDGAR companyfacts XBRL"


class _FakeTicker:
    """yfinance-shaped stub carrying the three statement frames."""

    def __init__(self, income, balance, cashflow) -> None:
        self.financials = income
        self.balance_sheet = balance
        self.cashflow = cashflow


def test_yfinance_maps_inventory_and_payables(monkeypatch):
    """The market-data builder ingests the Inventory + Accounts Payable rows."""
    cols = [pd.Timestamp("2024-12-31")]
    income = pd.DataFrame(
        index=["Total Revenue", "Gross Profit", "Net Income"],
        data={cols[0]: [100000, 40000, 20000]},
    )
    balance = pd.DataFrame(
        index=["Total Assets", "Inventory", "Accounts Payable"],
        data={cols[0]: [200000, 9000, 7000]},
    )
    cashflow = pd.DataFrame(index=["Operating Cash Flow"], data={cols[0]: [22000]})
    provider = MarketDataProvider()
    fake = _FakeTicker(income, balance, cashflow)

    async def _fake_yf_ticker(ticker: str):
        return fake

    monkeypatch.setattr(MarketDataProvider, "_yf_ticker", staticmethod(_fake_yf_ticker))
    with TemporaryDirectory() as tmp:
        from research_analyst.providers.market_data import _DiskCache

        provider._cache = _DiskCache(cache_dir=Path(tmp), ttl_seconds=0)
        stmts = asyncio.run(provider.get_financials("SYNTH"))
    assert len(stmts) == 1
    assert stmts[0].inventory == 9000
    assert stmts[0].accounts_payable == 7000
    assert stmts[0].source == "yfinance"


# ---------------------------------------------------------------------------
# Wiring — compute_quant_results surfaces every Wave 1 block
# ---------------------------------------------------------------------------


def _rich_series() -> StatementSeries:
    """Six years of complete synthetic statements (the smoke fixture)."""
    n = 6
    return StatementSeries(
        ticker="SYNTH",
        currency="USD",
        periods=[
            FiscalPeriod(period=f"FY{2019 + i}", period_end_date=f"{2019 + i}-12-31")
            for i in range(n)
        ],
        source="SEC EDGAR companyfacts XBRL",
        revenue=[800.0, 900.0, 1000.0, 1100.0, 1250.0, 1400.0],
        gross_profit=[320.0, 360.0, 410.0, 460.0, 530.0, 600.0],
        operating_income=[120.0, 140.0, 160.0, 185.0, 220.0, 260.0],
        ebit=[120.0, 140.0, 160.0, 185.0, 220.0, 260.0],
        net_income=[80.0, 95.0, 110.0, 130.0, 160.0, 190.0],
        eps_diluted=[0.8, 0.95, 1.1, 1.3, 1.6, 1.9],
        sga_expense=[100.0, 110.0, 120.0, 130.0, 145.0, 160.0],
        depreciation_amortization=[40.0, 42.0, 45.0, 48.0, 52.0, 55.0],
        operating_cash_flow=[130.0, 150.0, 175.0, 200.0, 240.0, 280.0],
        capital_expenditure=[50.0, 55.0, 60.0, 65.0, 70.0, 80.0],
        free_cash_flow=[80.0, 95.0, 115.0, 135.0, 170.0, 200.0],
        dividends_paid=[20.0, 22.0, 25.0, 28.0, 32.0, 36.0],
        share_buybacks=[10.0, 12.0, 15.0, 18.0, 20.0, 25.0],
        total_assets=[2000.0, 2150.0, 2300.0, 2500.0, 2750.0, 3000.0],
        total_equity=[1100.0, 1200.0, 1320.0, 1450.0, 1620.0, 1800.0],
        total_liabilities=[900.0, 950.0, 980.0, 1050.0, 1130.0, 1200.0],
        retained_earnings=[600.0, 695.0, 805.0, 935.0, 1095.0, 1285.0],
        ppe_net=[700.0, 720.0, 750.0, 790.0, 840.0, 900.0],
        accounts_payable=[90.0, 95.0, 100.0, 110.0, 120.0, 130.0],
        total_debt=[400.0, 410.0, 420.0, 440.0, 460.0, 480.0],
        cash=[150.0, 160.0, 175.0, 190.0, 210.0, 230.0],
        current_assets=[600.0, 650.0, 700.0, 770.0, 850.0, 930.0],
        current_liabilities=[300.0, 320.0, 340.0, 370.0, 400.0, 430.0],
        inventory=[110.0, 118.0, 125.0, 135.0, 148.0, 160.0],
        receivables=[100.0, 112.0, 125.0, 140.0, 158.0, 175.0],
        interest_expense=[20.0, 21.0, 22.0, 23.0, 24.0, 25.0],
        tax_expense=[25.0, 29.0, 34.0, 40.0, 48.0, 57.0],
        shares_outstanding=[100.0] * n,
        price=[None] * 5 + [42.0],
    )


_MARKET = {
    "price": 42.0,
    "beta": 1.1,
    "risk_free_rate": 0.04,
    "equity_risk_premium": 0.05,
    "enterprise_value": 4500.0,
}


def test_compute_quant_results_wave1_blocks():
    """Every Wave 1 block computes on a complete series, with provenance."""
    r = compute_quant_results(_rich_series(), dict(_MARKET))
    # D1 payoff: both forensic screens compute on the full balance sheet.
    assert r["forensics"]["altman_z"] is not None
    assert r["forensics"]["beneish_m"] is not None
    # A1: build-up succeeds and becomes the discount-rate source.
    wb = r["valuation"]["wacc_buildup"]
    assert wb["wacc"] is not None and wb["missing"] == []
    assert r["valuation"]["discount_rate_source"] == "wacc_buildup"
    # A3: fade DCF produces an EV on the built-up rate.
    df = r["valuation"]["dcf_fade"]
    assert df["enterprise_value"] is not None
    assert df["growth_rates"][-1] == pytest.approx(0.025)
    # A2: Monte Carlo percentiles are ordered, all paths included.
    mc = r["valuation"]["monte_carlo"]
    assert mc["p10"] < mc["p50"] < mc["p90"]
    assert mc["n_included"] + mc["n_excluded"] == mc["n_paths"]
    # E5: own-history basis is named when no industry median is supplied.
    mr = r["mean_reversion"]["net_margin"]
    assert mr["target_basis"] == "own_history_median"
    assert mr["path"] is not None
    # E3: lineage names the source and dates the inventory input.
    assert r["lineage"]["source"] == "SEC EDGAR companyfacts XBRL"
    inv = next(e for e in r["lineage"]["entries"] if e["series"] == "inventory")
    assert inv["periods_with_data"] == 6
    assert inv["as_of"] == "2024-12-31"


def test_compute_quant_results_industry_median_basis():
    """A supplied industry median flips the E5 target basis, by name."""
    market = dict(_MARKET)
    market["industry_medians"] = {"net_margin": 0.09}
    r = compute_quant_results(_rich_series(), market)
    mr = r["mean_reversion"]["net_margin"]
    assert mr["target_basis"] == "industry_median"
    assert mr["target"] == pytest.approx(0.09)


def test_compute_quant_results_poor_data_degrades_honestly():
    """A revenue-only series: every Wave 1 block is None and named missing."""
    series = StatementSeries(
        ticker="POOR",
        currency=None,
        periods=[FiscalPeriod(period="FY2024", period_end_date="2024-12-31")],
        revenue=[1000.0],
    )
    r = compute_quant_results(series, {})
    assert r["valuation"]["wacc_buildup"]["wacc"] is None
    assert r["valuation"]["dcf_fade"]["enterprise_value"] is None
    assert r["valuation"]["monte_carlo"]["p50"] is None
    joined = " ".join(r["missing_inputs"])
    assert "wacc_buildup" in joined
    assert "dcf_fade" in joined
    assert "monte_carlo_dcf" in joined
