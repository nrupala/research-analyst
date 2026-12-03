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

"""API wire models — the public REST contract for Research Analyst.

These models are the single source of truth for the API surface and are used
by the typed-export layer (JSON Schema / TypeScript / XML) so integrators can
consume the engine as a machine-readable intelligence service.

Wire-format guarantee: the public JSON payload of every endpoint is byte-for-
byte the ``model_dump(mode="json")`` of these models. Typing the nested fields
with their domain models (instead of loose dicts) changes nothing on the wire
but gives consumers exact schemas and typed client SDKs.
"""
# Module: research_analyst/api_models.py | Version: 1.0 | Updated: 2026-08-31

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from .comparative import ComparativeReport
from .models import ReportOutput, ResearchMetadata, SymbolMatch

SCHEMA_VERSION = "1.0"
"""Version of the typed-export schema. Bump (major.minor) on breaking
payload changes; consumers gate integration on this string."""


class ResearchAPIRequest(BaseModel):
    # max_length 20 to admit suffixed international tickers (e.g. RELIANCE.NS);
    # mirrors models.ResearchRequest.ticker (v0.3.0 international).
    ticker: str = Field(..., min_length=1, max_length=20)
    report_type: str | None = Field(default=None)
    compare_tickers: list[str] = Field(default_factory=list, max_length=5)
    timeframe: str = Field(default="1Y")
    custom_assumptions: dict[str, Any] = Field(default_factory=dict)


class ResearchAPIResponse(BaseModel):
    schema_version: str = SCHEMA_VERSION
    request_id: str
    ticker: str
    company_name: str
    security_type: str
    # Trading currency of the report's figures (from the company
    # profile). Consumers could not learn this from the payload
    # before — added for the F1.6 exports, which must label money
    # correctly (a ₹ price stamped USD would be a fabrication).
    currency: str = "USD"
    reports: list[ReportOutput]
    metadata: ResearchMetadata
    reports_markdown: list[str]


class CompareAPIRequest(BaseModel):
    tickers: list[str] = Field(..., min_length=1, max_length=10)
    timeframe: str = Field(default="1Y")


class CompareAPIResponse(BaseModel):
    schema_version: str = SCHEMA_VERSION
    request_id: str
    tickers: list[str]
    report: ComparativeReport
    report_markdown: str
    report_html: str


class ResolveAPIRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=64)


class ResolveAPIResponse(BaseModel):
    schema_version: str = SCHEMA_VERSION
    query: str
    status: str
    resolved: SymbolMatch | None = None
    candidates: list[SymbolMatch] = Field(default_factory=list)
    note: str = ""


# Registry consumed by the typed-export layer: endpoint path -> response model.
API_RESPONSE_MODELS: dict[str, type[BaseModel]] = {
    "research": ResearchAPIResponse,
    "compare": CompareAPIResponse,
    "resolve": ResolveAPIResponse,
}


# ---------------------------------------------------------------------------
# Quant engine API (GET /api/research/quant)
# ---------------------------------------------------------------------------


class QuantMarginSeries(BaseModel):
    """P1-B1: per-period margin fractions, aligned to ``periods[]``."""

    gross: list[float | None] = Field(default_factory=list)
    net: list[float | None] = Field(default_factory=list)


class QuantYoySeries(BaseModel):
    """P1-B1: per-period YoY growth fractions, aligned to ``periods[]``."""

    revenue: list[float | None] = Field(default_factory=list)


class QuantTrendsPayload(BaseModel):
    revenue_cagr: float | None = None
    eps_cagr: float | None = None
    fcf_cagr: float | None = None
    yoy_revenue_growth_latest: float | None = None
    gross_margin_latest: float | None = None
    net_margin_latest: float | None = None
    # Quant Lab Phase 1 (P1-B1): additive per-period series behind the
    # scalars above — same engine calls, nulls preserved element-for-element.
    margin_series: QuantMarginSeries = Field(default_factory=QuantMarginSeries)
    yoy_series: QuantYoySeries = Field(default_factory=QuantYoySeries)


class QuantDupontRow(BaseModel):
    period: str
    roe: float | None = None
    net_margin: float | None = None
    asset_turnover: float | None = None
    leverage: float | None = None


class QuantDupontAttribution(BaseModel):
    roe_change_pp: float | None = None
    margin_contribution_pp: float | None = None
    turnover_contribution_pp: float | None = None
    leverage_contribution_pp: float | None = None


class QuantDupontPayload(BaseModel):
    rows: list[QuantDupontRow] = Field(default_factory=list)
    latest: QuantDupontRow | None = None
    attribution: QuantDupontAttribution | None = None


class QuantCccLatest(BaseModel):
    period: str
    dso: float | None = None
    dio: float | None = None
    dpo: float | None = None
    ccc: float | None = None


class QuantEarningsQualityPayload(BaseModel):
    periods_compared: int = 0
    periods_ocf_below_ni: int = 0
    mean_accruals_ratio: float | None = None
    latest_accruals_ratio: float | None = None
    accruals_trend_per_period: float | None = None


class QuantForensicsPayload(BaseModel):
    altman_z: float | None = None
    altman_zone: str | None = None
    altman_missing: list[str] = Field(default_factory=list)
    beneish_m: float | None = None
    beneish_flag: bool | None = None
    beneish_missing: list[str] = Field(default_factory=list)
    sloan_accruals: float | None = None
    cash_conversion: float | None = None
    # Wave 2 (D2/D3): cash-conversion-cycle decomposition + earnings quality.
    ccc_latest: QuantCccLatest | None = None
    ccc_change_days: float | None = None
    ccc_dso_contribution: float | None = None
    ccc_dio_contribution: float | None = None
    ccc_dpo_contribution: float | None = None
    earnings_quality: QuantEarningsQualityPayload = Field(
        default_factory=QuantEarningsQualityPayload
    )


class QuantForecastStep(BaseModel):
    label: str
    expression: str
    result: float


class QuantSensitivityAxis(BaseModel):
    label: str
    values: list[float] = Field(default_factory=list)


class QuantSensitivityBase(BaseModel):
    discount_rate: float | None = None
    perpetual_growth: float | None = None
    explicit_growth: float | None = None


class QuantSensitivityPayload(BaseModel):
    """P1-B2: DCF sensitivity grid — rows = discount rate, cols = perpetual
    growth, cell = model value per share; unevaluable cells stay null."""

    rows: QuantSensitivityAxis
    cols: QuantSensitivityAxis
    values: list[list[float | None]] = Field(default_factory=list)
    base: QuantSensitivityBase = Field(default_factory=QuantSensitivityBase)
class QuantWaccBuildupPayload(BaseModel):
    """A1 WACC build-up: every intermediate of the CAPM/Hamada chain."""

    wacc: float | None = None
    cost_of_equity: float | None = None
    after_tax_cost_of_debt: float | None = None
    pretax_cost_of_debt: float | None = None
    unlevered_beta: float | None = None
    relevered_beta: float | None = None
    debt_equity_current: float | None = None
    debt_equity_target: float | None = None
    equity_weight: float | None = None
    debt_weight: float | None = None
    weights_basis: str = "current_market"
    tax_rate: float | None = None
    missing: list[str] = Field(default_factory=list)


class QuantDcfFadePayload(BaseModel):
    """A3 deterministic DCF on a linear growth-fade schedule."""

    growth_rates: list[float] | None = None
    cash_flows: list[float | None] | None = None
    pv_explicit: float | None = None
    pv_terminal: float | None = None
    enterprise_value: float | None = None
    per_share: float | None = None
    start_growth: float | None = None
    terminal_growth: float | None = None
    discount_rate: float | None = None
    discount_rate_source: str | None = None


class QuantMonteCarloPayload(BaseModel):
    """A2 seeded Monte Carlo DCF distribution summary."""

    p10: float | None = None
    p50: float | None = None
    p90: float | None = None
    mean: float | None = None
    stdev: float | None = None
    per_share_p10: float | None = None
    per_share_p50: float | None = None
    per_share_p90: float | None = None
    n_paths: int | None = None
    n_included: int = 0
    n_excluded: int = 0
    growth_mean: float | None = None
    growth_sd: float | None = None
    margin_mean: float | None = None
    margin_sd: float | None = None
    wacc_mean: float | None = None
    wacc_sd: float | None = None
    seed: int | None = None
    missing: list[str] = Field(default_factory=list)


class QuantValuationPayload(BaseModel):
    graham_number: float | None = None
    lynch_fair_value: float | None = None
    implied_explicit_stage_growth: float | None = None
    implied_perpetual_growth: float | None = None
    discount_rate_used: float | None = None
    # Quant Lab Phase 1 (P1-B2): additive sensitivity grid; null when the
    # model inputs (discount rate, FCF, implied growth, net debt, shares)
    # are not all present — the gap is named in missing_inputs instead.
    sensitivity: QuantSensitivityPayload | None = None
    # Wave 1 (2026-12-02): A1/A3/A2 blocks + which rate the DCF family used.
    wacc_buildup: QuantWaccBuildupPayload = Field(default_factory=QuantWaccBuildupPayload)
    dcf_fade: QuantDcfFadePayload = Field(default_factory=QuantDcfFadePayload)
    monte_carlo: QuantMonteCarloPayload = Field(default_factory=QuantMonteCarloPayload)
    discount_rate_source: str | None = None
    # Wave 2 (A7/A4): mid-year vs end-of-year forward DCF + assertive forecast.
    dcf_midyear_enterprise_value: float | None = None
    dcf_end_of_year_enterprise_value: float | None = None
    forecast_conclusion: str | None = None
    forecast_steps: list[QuantForecastStep] = Field(default_factory=list)


class QuantReversionSeriesPayload(BaseModel):
    """E5 mean-reversion path for one series, target basis named."""

    current: float | None = None
    target: float | None = None
    target_basis: str | None = None
    half_life_years: float | None = None
    path: list[float] | None = None


class QuantMeanReversionPayload(BaseModel):
    net_margin: QuantReversionSeriesPayload = Field(
        default_factory=QuantReversionSeriesPayload
    )
    revenue_growth: QuantReversionSeriesPayload = Field(
        default_factory=QuantReversionSeriesPayload
    )


class QuantLineageEntryPayload(BaseModel):
    """E3 lineage for one input series: source + as-of coverage."""

    series: str
    source: str | None = None
    periods_with_data: int = 0
    as_of: str | None = None


class QuantLineagePayload(BaseModel):
    source: str | None = None
    entries: list[QuantLineageEntryPayload] = Field(default_factory=list)


class QuantAllocationPayload(BaseModel):
    incremental_roic_average: float | None = None
    operating_tax_rate_latest: float | None = None
    dividend_payout_on_earnings: float | None = None
    dividend_payout_on_fcf: float | None = None
    dividend_years_grown: int = 0
    dividend_cuts: int = 0
    debt_net_debt_latest: float | None = None
    debt_net_debt_to_ebit: float | None = None
    debt_interest_coverage: float | None = None
    debt_cagr: float | None = None
    buyback_shares_cagr: float | None = None
    buyback_total_spent: float | None = None


class QuantScenarioInput(BaseModel):
    label: str
    value: float | None = None
    probability: float | None = None


class QuantExpectedValuePayload(BaseModel):
    expected: float | None = None
    contributions: list[dict[str, float | str]] | None = None
    reason: str | None = None


class QuantBacktestPayload(BaseModel):
    as_of_period: str
    periods_forward: int
    altman_z: float | None = None
    altman_zone: str | None = None
    beneish_m: float | None = None
    beneish_flag: bool | None = None
    sloan_accruals: float | None = None
    revenue_growth_realized: float | None = None
    fcf_growth_realized: float | None = None
    price_change: float | None = None


class QuantHistoryPayload(BaseModel):
    n_periods: int = 0
    span_years: float | None = None
    meets_10y_quarterly_target: bool = False
# ---------------------------------------------------------------------------
# Wave 3 payloads (B1-B6, G1, G2, C1 + C2(a), B4 curriculum)
# ---------------------------------------------------------------------------


class QuantGrahamPayload(BaseModel):
    pe_ratio: float | None = None
    pb_ratio: float | None = None
    pe_times_pb: float | None = None
    current_ratio: float | None = None
    eps_all_positive: bool | None = None
    criteria_met: list[str] = Field(default_factory=list)
    criteria_failed: list[str] = Field(default_factory=list)
    untested: list[str] = Field(default_factory=list)


class QuantDalioPayload(BaseModel):
    diversification_factor: float | None = None
    risk_parity_weights: list[float] | None = None
    debt_cycle_gauge: str | None = None
    debt_cycle_stage: str | None = None
    leverage_gap: float | None = None
    leverage_level: float | None = None


class QuantBuffettPayload(BaseModel):
    owner_earnings_latest: float | None = None
    moat_mean_roic: float | None = None
    moat_periods_above_hurdle: float | None = None
    moat_reading: str | None = None
    equity_bond_spread_latest: float | None = None


class QuantSchlossPayload(BaseModel):
    pb_ratio: float | None = None
    price_to_ncav: float | None = None
    debt_to_equity: float | None = None
    criteria_met: list[str] = Field(default_factory=list)
    criteria_failed: list[str] = Field(default_factory=list)
    untested: list[str] = Field(default_factory=list)


class QuantKlarmanPayload(BaseModel):
    margin_of_safety: float | None = None
    clears_threshold: bool | None = None
    price_to_ncav: float | None = None


class QuantMastersPayload(BaseModel):
    graham: QuantGrahamPayload = Field(default_factory=QuantGrahamPayload)
    dalio: QuantDalioPayload = Field(default_factory=QuantDalioPayload)
    buffett: QuantBuffettPayload = Field(default_factory=QuantBuffettPayload)
    schloss: QuantSchlossPayload = Field(default_factory=QuantSchlossPayload)
    klarman: QuantKlarmanPayload = Field(default_factory=QuantKlarmanPayload)


class QuantDamodaranPayload(BaseModel):
    gordon_ddm: float | None = None
    justified_pe: float | None = None
    growth_company_value: float | None = None
    distressed_company_value: float | None = None
    expansion_option_value: float | None = None


class QuantTrendTechnicalPayload(BaseModel):
    time_series_momentum: float | None = None
    trend_filter_position: str | None = None
    trend_filter_distance: float | None = None
    weinstein_stage: int | None = None
    darvas_box_top: float | None = None
    darvas_box_bottom: float | None = None
    above_box: bool | None = None
    rsi_14_latest: float | None = None
    macd_latest: float | None = None
    ma_fast: float | None = None
    ma_slow: float | None = None
    price_above_fast: bool | None = None
    fast_above_slow: bool | None = None
    evidence_base: str = ""


class QuantFintechPayload(BaseModel):
    take_rate: float | None = None
    net_interest_margin: float | None = None
    cac: float | None = None
    ltv: float | None = None
    ltv_to_cac: float | None = None
    cac_payback_months: float | None = None
    cohort_retention: list[float | None] = Field(default_factory=list)
    contribution_per_user: float | None = None
    total_contribution: float | None = None
    break_even_users: float | None = None


class QuantMethodEntry(BaseModel):
    slug: str
    name: str
    depends_on: list[str] = Field(default_factory=list)
    literacy_requirements: list[str] = Field(default_factory=list)
    engine_ref: str = ""
    summary: str = ""


class QuantAPIResponse(BaseModel):
    schema_version: str = SCHEMA_VERSION
    ticker: str
    # F1.8: the Data Sources label of the statement set these results
    # were computed over — the same merged, first-source-led set the
    # research report uses (see orchestrator.fetch_merged_financials).
    statements_source: str | None = None
    periods: list[str] = Field(default_factory=list)
    currency: str | None = None
    generated_at: datetime
    trends: QuantTrendsPayload = Field(default_factory=QuantTrendsPayload)
    dupont: QuantDupontPayload = Field(default_factory=QuantDupontPayload)
    forensics: QuantForensicsPayload = Field(default_factory=QuantForensicsPayload)
    valuation: QuantValuationPayload = Field(default_factory=QuantValuationPayload)
    allocation: QuantAllocationPayload = Field(default_factory=QuantAllocationPayload)
    # Wave 1 (2026-12-02): E5 mean reversion + E3 data lineage.
    mean_reversion: QuantMeanReversionPayload = Field(
        default_factory=QuantMeanReversionPayload
    )
    lineage: QuantLineagePayload = Field(default_factory=QuantLineagePayload)
    expected_value: QuantExpectedValuePayload = Field(default_factory=QuantExpectedValuePayload)
    # Wave 2 (E4/E1): point-in-time backtest + history coverage.
    backtest: QuantBacktestPayload | None = None
    history: QuantHistoryPayload = Field(default_factory=QuantHistoryPayload)
    # Wave 3 (B1-B6, G1, G2, C1 + C2(a), B4): masters, Damodaran lenses,
    # trend/technical, fintech surface, dependency-ordered curriculum.
    masters: QuantMastersPayload = Field(default_factory=QuantMastersPayload)
    damodaran: QuantDamodaranPayload = Field(default_factory=QuantDamodaranPayload)
    trend_technical: QuantTrendTechnicalPayload = Field(
        default_factory=QuantTrendTechnicalPayload
    )
    fintech: QuantFintechPayload = Field(default_factory=QuantFintechPayload)
    curriculum: list[QuantMethodEntry] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


API_RESPONSE_MODELS["quant"] = QuantAPIResponse
