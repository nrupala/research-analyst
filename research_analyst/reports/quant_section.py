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

"""Quantitative Engine report section.

Renders the ported quant engine (``research_analyst.quant_engine``) as a
report section appended AFTER the 7 template steps — never numbered as a
step. Research and education only: every number ships with its formula,
the periods it was computed over, and the inputs that were missing. Altman
Z and Beneish M are framed as screens, not verdicts. No buy/sell/hold
language anywhere.

``compute_quant_results`` is the single computation path shared by the
report section and the ``/api/research/quant`` endpoint.
"""
# Module: research_analyst/reports/quant_section.py | Version: 0.2.0 | Updated: 2026-12-02

from __future__ import annotations

import logging
import math
import statistics
from typing import Any

from ..models import Assumption, ReportSection
from ..quant_engine import (
    allocation,
    backtest,
    damodaran_lenses,
    dupont,
    forecast,
    forensics,
    guards,
    history,
    masters,
    technical,
    trend_rules,
    trends,
    valuation,
)
from ..quant_engine import (
    curriculum as curriculum_mod,
)
from ..quant_engine import (
    fintech as fintech_mod,
)
from ..quant_engine.adapter import missing_series_inputs
from ..quant_engine.series import SERIES_KEYS, StatementSeries

logger = logging.getLogger(__name__)

__all__ = ["render_quant_section", "compute_quant_results", "QUANT_SECTION_TITLE"]

#: Section title. Rendered without a step number (see ReportOutput.to_markdown).
QUANT_SECTION_TITLE = "Quantitative Engine"

#: step_number 0 marks "not one of the 7 template steps".
_QUANT_STEP_NUMBER = 0

_EDUCATION_NOTE = (
    "Research and education only — these are computed quantities from reported "
    "financial statements, not investment advice."
)

#: Terminal growth assumption for the reverse-DCF explicit-stage inversion.
_TERMINAL_GROWTH = 0.025
#: Explicit-stage window for the reverse-DCF inversion.
_EXPLICIT_YEARS = 5

# ---- Wave 1 (2026-12-02) labelled assumptions ----
# Every value below is an analyst assumption, stated in the payload's
# ``assumptions`` list wherever it is used — never presented as observed
# market data (the house rule the discount-rate note already follows).
#: Monte Carlo path count for the report/API payload (compute budget).
_MC_PATHS = 2000
#: Monte Carlo seed — fixed so identical inputs reproduce identical
#: outputs; the simulation is a deterministic function of its inputs.
_MC_SEED = 42
#: Monte Carlo discount-rate dispersion (analyst assumption, 100 bp).
_MC_WACC_SD = 0.01
#: Mean-reversion half-life in years (analyst assumption).
_MR_HALF_LIFE_YEARS = 3.0


def _fmt(value: float | None, *, pct: bool = False, digits: int = 2) -> str:
    """Format a quant value for display at the given precision, optionally as a percentage; n/a for
    missing or non-finite values."""
    if value is None or not math.isfinite(value):
        return "n/a"
    v = value * 100 if pct else value
    return f"{v:.{digits}f}{'%' if pct else ''}"


def _aligned(values: list[float | None], n: int) -> list[float | None]:
    """Force a series to exactly ``n`` entries (Quant Lab P1-B1/B2):
    truncate extras, pad with None — missing stays missing, never 0."""
    out = list(values[:n])
    out.extend([None] * (n - len(out)))
    return out


def _period_range(series: StatementSeries) -> str:
    """Describe a statement series' span as first–last period (or the single period, or 'no periods'
    when empty)."""
    if not series.periods:
        return "no periods"
    first = series.periods[0].period
    last = series.periods[-1].period
    return f"{first}–{last}" if first != last else first


def compute_quant_results(
    series: StatementSeries, market: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Run every quant-engine phase over the series; return a plain dict.

    Never raises on data gaps — missing inputs are collected in
    ``missing_inputs`` instead. Numbers are floats or None (JSON-safe).
    """
    market = market or {}
    missing: list[str] = []
    assumptions: list[str] = []

    for key in missing_series_inputs(series):
        missing.append(f"{key} (no data from providers)")

    n = len(series.periods)
    last_idx = n - 1
    period_range = _period_range(series)

    # ---- Trends ----
    rev_cagr = trends.series_cagr(series.revenue)
    eps_cagr = trends.series_cagr(series.eps_diluted)
    fcf_cagr = trends.series_cagr(series.free_cash_flow)
    # P1-B1 (Quant Lab Phase 1): the per-period series behind the scalars,
    # exposed for the chart layer. Same engine calls the scalars come from;
    # nulls preserved element-for-element, aligned to periods[].
    gross_series = trends.margin_series(series.gross_profit, series.revenue)
    net_series = trends.margin_series(series.net_income, series.revenue)
    yoy_rev_series = trends.yoy_growth(series.revenue)
    gross_m = guards.last_value(gross_series)
    net_m = guards.last_value(net_series)
    yoy_rev_latest = guards.last_value(yoy_rev_series)

    # ---- DuPont ----
    dupont_rows = dupont.dupont_series(series)
    latest_dupont = dupont_rows[-1] if dupont_rows else None
    dupont_latest: dict[str, Any] = {
        "period": None,
        "roe": None,
        "net_margin": None,
        "asset_turnover": None,
        "leverage": None,
    }
    dupont_all: list[dict[str, Any]] = []
    attribution: dict[str, Any] = {
        "roe_change_pp": None,
        "margin_contribution_pp": None,
        "turnover_contribution_pp": None,
        "leverage_contribution_pp": None,
    }
    if latest_dupont is not None and latest_dupont.roe is not None:
        dupont_latest = {
            "period": latest_dupont.period,
            "roe": latest_dupont.roe,
            "net_margin": latest_dupont.net_margin,
            "asset_turnover": latest_dupont.asset_turnover,
            "leverage": latest_dupont.leverage,
        }
        for row in dupont_rows:
            dupont_all.append(
                {
                    "period": row.period,
                    "roe": row.roe,
                    "net_margin": row.net_margin,
                    "asset_turnover": row.asset_turnover,
                    "leverage": row.leverage,
                }
            )
        first_row = dupont_rows[0]
        if len(dupont_rows) > 1 and first_row.roe is not None:
            attr = dupont.roe_attribution(first_row, latest_dupont)
            if attr is not None:
                attribution = {
                    "roe_change_pp": attr.margin_pts + attr.turnover_pts + attr.leverage_pts,
                    "margin_contribution_pp": attr.margin_pts,
                    "turnover_contribution_pp": attr.turnover_pts,
                    "leverage_contribution_pp": attr.leverage_pts,
                }
    else:
        missing.append("dupont_inputs (net_income/revenue/total_assets/total_equity)")

    # ---- Forensics ----
    az = forensics.altman_z(series, last_idx)
    bm = forensics.beneish_m(series, last_idx)
    ni_last = guards.last_value(series.net_income)
    ocf_last = guards.last_value(series.operating_cash_flow)
    ta_last = guards.last_value(series.total_assets)
    sloan = forensics.sloan_accruals(ni_last, ocf_last, ta_last)
    cconv = forensics.cash_conversion(ocf_last, ni_last)
    if az.missing:
        missing.extend(f"altman_z: {m}" for m in az.missing)
    if bm.missing:
        missing.extend(f"beneish_m: {m}" for m in bm.missing)

    # ---- Operating tax rate (shared by Allocation and the A1 build-up) ----
    tax_rates = [
        allocation.operating_tax_rate(
            series.ebit[i] if i < len(series.ebit) else None,
            series.interest_expense[i] if i < len(series.interest_expense) else None,
            series.tax_expense[i] if i < len(series.tax_expense) else None,
        )
        for i in range(n)
    ]
    tax_latest = next((t for t in reversed(tax_rates) if t is not None), None)
    # ---- Forensics, Wave 2: CCC decomposition + earnings quality ----
    ccc = forensics.cash_conversion_cycle(series)
    ccc_latest_row = next((row for row in reversed(ccc.rows) if row.ccc is not None), None)
    if ccc_latest_row is None:
        missing.append(
            "cash_conversion_cycle (needs receivables, revenue, gross_profit, "
            "inventory and accounts_payable in the same period)"
        )
    eq = forensics.earnings_quality_dashboard(series)

    # ---- Valuation ----
    ev = market.get("enterprise_value")
    fcf_last = guards.last_value(series.free_cash_flow)
    discount_rate = market.get("discount_rate")

    eps_last = guards.last_value(series.eps_diluted)
    te_last = guards.last_value(series.total_equity)
    sh_last = guards.last_value(series.shares_outstanding)
    bvps = te_last / sh_last if te_last and sh_last and sh_last > 0 else None
    graham = (
        math.sqrt(22.5 * eps_last * bvps)
        if eps_last and eps_last > 0 and bvps and bvps > 0
        else None
    )
    lynch_fv = None
    if eps_last and eps_last > 0 and eps_cagr and eps_cagr > 0:
        lynch_fv = eps_last * (eps_cagr * 100)
    if graham is None:
        missing.append("graham_number (needs eps_diluted > 0 and book value per share > 0)")
    if lynch_fv is None:
        missing.append("lynch_fair_value (needs eps_diluted > 0 and positive EPS CAGR)")

    explicit_g: float | None = None
    perpetual_g: float | None = None
    sensitivity: dict[str, Any] | None = None
    if discount_rate is not None:
        assumptions.append(
            f"Discount rate r = {_fmt(discount_rate, pct=True)} (analyst assumption, "
            "not observed market data) used for the implied-growth inversions."
        )
        rdcf = valuation.reverse_dcf(ev, fcf_last, discount_rate, _TERMINAL_GROWTH, _EXPLICIT_YEARS)
        explicit_g = rdcf.implied_explicit_stage_growth if rdcf is not None else None
        perpetual_g = valuation.implied_perpetual_growth(ev, fcf_last, discount_rate)
        if explicit_g is None:
            missing.append(
                "implied_explicit_stage_growth (needs enterprise_value, free_cash_flow, "
                "discount_rate)"
            )
        if perpetual_g is None:
            missing.append(
                "implied_perpetual_growth (needs enterprise_value, free_cash_flow, discount_rate)"
            )
        # P1-B2 (Quant Lab Phase 1): DCF sensitivity grid — discount rate
        # (rows) × perpetual growth (cols), cell = model value per share.
        # The model is the engine's own dcf() with the explicit stage held
        # at the implied explicit-stage growth ([g] * years — the same
        # convention reverse_dcf uses), centred on discount_rate_used and
        # _TERMINAL_GROWTH. Cells the model cannot evaluate stay None.
        net_debt = market.get("net_debt")
        if explicit_g is None or fcf_last is None:
            missing.append(
                "sensitivity_grid (needs free_cash_flow and implied explicit-stage growth)"
            )
        elif net_debt is None or not sh_last or sh_last <= 0:
            missing.append("sensitivity_grid (needs net_debt and shares_outstanding)")
        else:
            net_debt_f = float(net_debt)

            def _dcf_per_share(inputs: dict[str, float | None]) -> float | None:
                res = valuation.dcf(
                    fcf_last,
                    [explicit_g] * _EXPLICIT_YEARS,
                    inputs["discount_rate"],
                    inputs["perpetual_growth"],
                )
                if res is None:
                    return None
                return (res.enterprise_value - net_debt_f) / sh_last

            grid = valuation.sensitivity_grid(
                {"discount_rate": discount_rate, "perpetual_growth": _TERMINAL_GROWTH},
                (
                    "discount_rate",
                    [
                        discount_rate + d
                        for d in (-0.02, -0.015, -0.01, -0.005, 0.0, 0.005, 0.01, 0.015, 0.02)
                    ],
                ),
                (
                    "perpetual_growth",
                    [_TERMINAL_GROWTH + d for d in (-0.01, -0.005, 0.0, 0.005, 0.01)],
                ),
                _dcf_per_share,
            )
            sensitivity = {
                "rows": {"label": "discount_rate", "values": grid.row_labels},
                "cols": {"label": "perpetual_growth", "values": grid.col_labels},
                "values": grid.values,
                "base": {
                    "discount_rate": discount_rate,
                    "perpetual_growth": _TERMINAL_GROWTH,
                    "explicit_growth": explicit_g,
                },
            }
    else:
        missing.append("discount_rate (analyst assumption) — implied-growth rows need it")

    # ---- Wave 1 valuation: A1 WACC build-up, A3 fade DCF, A2 Monte Carlo ----
    price_last = market.get("price")
    debt_last = guards.last_value(series.total_debt)
    interest_last = guards.last_value(series.interest_expense)
    cash_last = guards.last_value(series.cash)
    net_debt_last = (
        debt_last - cash_last if debt_last is not None and cash_last is not None else None
    )
    # Pre-tax cost of debt implied by the latest filed interest expense —
    # an observed ratio, labelled as such wherever it is rendered.
    pretax_rd = (
        interest_last / debt_last
        if interest_last is not None and debt_last is not None and debt_last > 0
        else None
    )
    market_equity = (
        price_last * sh_last
        if price_last is not None and sh_last is not None and sh_last > 0
        else None
    )
    wacc_res = valuation.wacc_buildup(
        levered_beta=market.get("beta"),
        risk_free_rate=market.get("risk_free_rate"),
        equity_risk_premium=market.get("equity_risk_premium"),
        tax_rate=tax_latest,
        pretax_cost_of_debt=pretax_rd,
        current_market_equity=market_equity,
        current_market_debt=debt_last,
        target_equity_weight=market.get("target_equity_weight"),
        target_debt_weight=market.get("target_debt_weight"),
    )
    wacc_buildup_block: dict[str, Any] = {
        "wacc": wacc_res.wacc,
        "cost_of_equity": wacc_res.cost_of_equity,
        "after_tax_cost_of_debt": wacc_res.after_tax_cost_of_debt,
        "pretax_cost_of_debt": pretax_rd,
        "unlevered_beta": wacc_res.unlevered_beta,
        "relevered_beta": wacc_res.relevered_beta,
        "debt_equity_current": wacc_res.debt_equity_current,
        "debt_equity_target": wacc_res.debt_equity_target,
        "equity_weight": wacc_res.equity_weight,
        "debt_weight": wacc_res.debt_weight,
        "weights_basis": wacc_res.weights_basis,
        "tax_rate": tax_latest,
        "missing": list(wacc_res.missing),
    }
    if wacc_res.missing:
        missing.append("wacc_buildup (needs " + ", ".join(wacc_res.missing) + ")")

    # The DCF family discounts at the built-up WACC when it exists; the
    # caller-supplied discount rate is the fallback. The source is named
    # either way — a number never travels without its provenance.
    if wacc_res.wacc is not None:
        effective_rate: float | None = wacc_res.wacc
        discount_rate_source = "wacc_buildup"
    elif discount_rate is not None:
        effective_rate = discount_rate
        discount_rate_source = "analyst_assumption"
    else:
        effective_rate = None
        discount_rate_source = None

    # A3 — deterministic DCF on a linear growth fade (no cliff).
    fcf_yoy = trends.yoy_growth(series.free_cash_flow)
    rev_yoy = trends.yoy_growth(series.revenue)
    fade_start = guards.last_value(fcf_yoy)
    if fade_start is None:
        fade_start = guards.last_value(rev_yoy)
    dcf_fade_block: dict[str, Any] = {
        "growth_rates": None,
        "cash_flows": None,
        "pv_explicit": None,
        "pv_terminal": None,
        "enterprise_value": None,
        "per_share": None,
        "start_growth": fade_start,
        "terminal_growth": _TERMINAL_GROWTH,
        "discount_rate": effective_rate,
        "discount_rate_source": discount_rate_source,
    }
    fade_rates = (
        valuation.fade_growth_rates(fade_start, _TERMINAL_GROWTH, _EXPLICIT_YEARS)
        if fade_start is not None
        else None
    )
    dcf_res = (
        valuation.dcf(fcf_last, fade_rates, effective_rate, _TERMINAL_GROWTH)
        if fade_rates is not None
        else None
    )
    if dcf_res is not None:
        dcf_fade_block.update(
            {
                "growth_rates": fade_rates,
                "cash_flows": dcf_res.cash_flows,
                "pv_explicit": dcf_res.pv_explicit,
                "pv_terminal": dcf_res.pv_terminal,
                "enterprise_value": dcf_res.enterprise_value,
                "per_share": (
                    (dcf_res.enterprise_value - net_debt_last) / sh_last
                    if net_debt_last is not None and sh_last is not None and sh_last > 0
                    else None
                ),
            }
        )
    else:
        missing.append(
            "dcf_fade (needs free_cash_flow history for a start growth rate, "
            "latest free_cash_flow, and a discount rate)"
        )

    # A2 — Monte Carlo DCF. Dispersions are OBSERVED historical standard
    # deviations where the history supports them (>= 3 observations);
    # only the discount-rate dispersion is an assumption, and it is
    # labelled in `assumptions` below.
    rev_last = guards.last_value(series.revenue)
    rev_yoy_defined = guards.defined(rev_yoy)
    fcf_margins = guards.defined(trends.margin_series(series.free_cash_flow, series.revenue))
    growth_sd = statistics.stdev(rev_yoy_defined) if len(rev_yoy_defined) >= 3 else None
    margin_sd = statistics.stdev(fcf_margins) if len(fcf_margins) >= 3 else None
    margin_mean = fcf_margins[-1] if fcf_margins else None
    growth_mean = rev_yoy_defined[-1] if rev_yoy_defined else None
    mc_block: dict[str, Any] = {
        "p10": None,
        "p50": None,
        "p90": None,
        "mean": None,
        "stdev": None,
        "per_share_p10": None,
        "per_share_p50": None,
        "per_share_p90": None,
        "n_paths": None,
        "n_included": 0,
        "n_excluded": 0,
        "growth_mean": growth_mean,
        "growth_sd": growth_sd,
        "margin_mean": margin_mean,
        "margin_sd": margin_sd,
        "wacc_mean": effective_rate,
        "wacc_sd": _MC_WACC_SD,
        "seed": _MC_SEED,
        "missing": [],
    }
    if (
        rev_last is not None
        and growth_mean is not None
        and growth_sd is not None
        and margin_mean is not None
        and margin_sd is not None
        and effective_rate is not None
    ):
        assumptions.append(
            f"Monte Carlo DCF: {_MC_PATHS} paths, seed {_MC_SEED} (fixed — identical "
            "inputs reproduce identical outputs). Growth and margin dispersions are "
            "observed historical standard deviations; the discount-rate dispersion "
            f"of {_fmt(_MC_WACC_SD, pct=True)} is an analyst assumption."
        )
        mc = valuation.monte_carlo_dcf(
            revenue0=rev_last,
            growth_mean=growth_mean,
            growth_sd=growth_sd,
            margin_mean=margin_mean,
            margin_sd=margin_sd,
            wacc_mean=effective_rate,
            wacc_sd=_MC_WACC_SD,
            terminal_growth=_TERMINAL_GROWTH,
            years=_EXPLICIT_YEARS,
            n_paths=_MC_PATHS,
            seed=_MC_SEED,
            net_debt=net_debt_last,
            shares_outstanding=sh_last,
        )
        mc_block.update(
            {
                "p10": mc.p10,
                "p50": mc.p50,
                "p90": mc.p90,
                "mean": mc.mean,
                "stdev": mc.stdev,
                "per_share_p10": mc.per_share_p10,
                "per_share_p50": mc.per_share_p50,
                "per_share_p90": mc.per_share_p90,
                "n_paths": mc.n_paths,
                "n_included": mc.n_included,
                "n_excluded": mc.n_excluded,
                "missing": list(mc.missing),
            }
        )
        if mc.missing:
            missing.append("monte_carlo_dcf (" + ", ".join(mc.missing) + ")")
    else:
        mc_block["missing"] = [
            "needs latest revenue, >= 3 years of revenue growth and FCF margin "
            "history for observed dispersions, and a discount rate"
        ]
        missing.append("monte_carlo_dcf (" + mc_block["missing"][0] + ")")
    # ---- Valuation, Wave 2: mid-year DCF + assertive arithmetic forecast ----
    midyear_ev: float | None = None
    endofyear_ev: float | None = None
    forecast_conclusion: str | None = None
    forecast_steps: list[dict[str, Any]] = []
    if discount_rate is not None and fcf_last is not None and rev_cagr is not None:
        growth_path = [rev_cagr] * _EXPLICIT_YEARS
        mid = valuation.dcf_midyear(fcf_last, growth_path, discount_rate, _TERMINAL_GROWTH)
        if mid is not None:
            midyear_ev = mid.enterprise_value
            endofyear_ev = mid.end_of_year_enterprise_value
        fc = forecast.assertive_forecast(fcf_last, growth_path, quantity="Free cash flow")
        if fc is not None:
            forecast_conclusion = fc.conclusion
            forecast_steps = [
                {"label": step.label, "expression": step.expression, "result": step.result}
                for step in fc.steps
            ]
        assumptions.append(
            f"Forward DCF / forecast growth = the observed revenue CAGR "
            f"({_fmt(rev_cagr, pct=True)} over {period_range}) held flat for "
            f"{_EXPLICIT_YEARS} years — an assumption, not observed data."
        )
    else:
        missing.append(
            "dcf_midyear / assertive_forecast (needs discount_rate, free_cash_flow "
            "and a computable revenue CAGR)"
        )
    # Segment SOTP and the peer relative-valuation panel are engine
    # capabilities whose inputs the providers do not supply yet.
    missing.append(
        "segment_dcf (needs segment-level FCF inputs — providers do not "
        "supply segment statements)"
    )
    missing.append(
        "relative_valuation_panel (needs peer statement series — not "
        "supplied to the quant path)"
    )

    # ---- Allocation ----
    iroic = allocation.incremental_roic(series)
    if iroic.average is None:
        missing.append(
            "incremental_roic (needs ebit, interest_expense, tax_expense and "
            "invested-capital inputs across the interval)"
        )
    divp = allocation.dividend_profile(series)
    debtp = allocation.debt_profile(series)
    bb = allocation.buyback_effectiveness(series)

    # ---- E5 mean reversion: fade margins/growth toward a median ----
    # Target basis is named, never implied: an industry median when the
    # caller supplies one (market["industry_medians"]), else the
    # company's own full-history median — a weaker target, labelled so.
    industry_medians = market.get("industry_medians") or {}

    def _median_or_none(values: list[float]) -> float | None:
        return statistics.median(values) if values else None

    def _reversion_block(
        current: float | None, own_history: list[float], industry_key: str
    ) -> dict[str, Any]:
        industry_target = industry_medians.get(industry_key)
        if industry_target is not None:
            target, basis = industry_target, "industry_median"
        else:
            target, basis = _median_or_none(own_history), "own_history_median"
        path = (
            trends.mean_reversion_path(current, target, _EXPLICIT_YEARS, _MR_HALF_LIFE_YEARS)
            if current is not None and target is not None
            else None
        )
        return {
            "current": current,
            "target": target,
            "target_basis": basis if target is not None else None,
            "half_life_years": _MR_HALF_LIFE_YEARS,
            "path": path,
        }

    net_margins = guards.defined(trends.margin_series(series.net_income, series.revenue))
    mean_reversion_block: dict[str, Any] = {
        "net_margin": _reversion_block(
            net_margins[-1] if net_margins else None, net_margins, "net_margin"
        ),
        "revenue_growth": _reversion_block(
            rev_yoy_defined[-1] if rev_yoy_defined else None,
            rev_yoy_defined,
            "revenue_growth",
        ),
    }
    if (
        mean_reversion_block["net_margin"]["path"] is not None
        or mean_reversion_block["revenue_growth"]["path"] is not None
    ):
        assumptions.append(
            f"Mean reversion: exponential fade toward the target median with a "
            f"{_MR_HALF_LIFE_YEARS:g}-year half-life (analyst assumption). Target "
            "basis is named per series — industry median when supplied, else the "
            "company's own history median."
        )
    else:
        missing.append("mean_reversion (needs a current margin/growth value and a target median)")

    # ---- E3 data lineage: every input with its source + as-of ----
    lineage_entries: list[dict[str, Any]] = []
    for key in SERIES_KEYS:
        values = getattr(series, key)
        with_data = [
            (v, series.periods[i].period_end_date)
            for i, v in enumerate(values)
            if v is not None and i < len(series.periods)
        ]
        if with_data:
            lineage_entries.append(
                {
                    "series": key,
                    "source": series.source,
                    "periods_with_data": len(with_data),
                    "as_of": with_data[-1][1],
                }
            )
    lineage_block: dict[str, Any] = {
        "source": series.source,
        "entries": lineage_entries,
    }
    # ---- Backtest (Wave 2, E4): the framework as of 3 periods before the end ----
    backtest_block: dict[str, Any] | None = None
    if n >= 5:
        bt = backtest.backtest_as_of(series, n - 4)
        if bt is not None:
            backtest_block = {
                "as_of_period": bt.snapshot.as_of_period,
                "periods_forward": bt.outcome.periods_forward,
                "altman_z": bt.snapshot.altman_z,
                "altman_zone": bt.snapshot.altman_zone,
                "beneish_m": bt.snapshot.beneish_m,
                "beneish_flag": bt.snapshot.beneish_flag,
                "sloan_accruals": bt.snapshot.sloan_accruals,
                "revenue_growth_realized": bt.outcome.revenue_growth_realized,
                "fcf_growth_realized": bt.outcome.fcf_growth_realized,
                "price_change": bt.outcome.price_change,
            }
    else:
        missing.append("backtest (needs at least 5 periods for a 3-period forward window)")

    # ---- History coverage (Wave 2, E1) ----
    coverage = history.history_coverage(series)

    # ---- Wave 3: masters (B1/B2/B3/B6) ----
    treasury = market.get("treasury_yield")
    graham_scr = masters.graham_screen(series)
    schloss_scr = masters.schloss_screen(series)
    dct = masters.debt_cycle_template(series)
    vols = market.get("asset_volatilities")
    rp_weights = masters.risk_parity_weights(vols) if vols else None
    if rp_weights is None:
        missing.append("risk_parity_weights (needs market asset_volatilities)")
    n_streams = market.get("n_streams")
    avg_corr = market.get("avg_correlation")
    div_factor = (
        masters.diversification_factor(n_streams, avg_corr)
        if n_streams is not None
        else None
    )
    if div_factor is None:
        missing.append(
            "diversification_factor (needs market n_streams and avg_correlation)"
        )
    btrack = masters.buffett_track(series, treasury)
    missing.extend(f"buffett_track: {m}" for m in btrack.missing)
    intrinsic = market.get("intrinsic_value")
    klar = masters.klarman_check(
        guards.last_value(series.price),
        intrinsic,
        masters.net_current_asset_value_per_share(
            guards.last_value(series.current_assets),
            guards.last_value(series.total_liabilities),
            guards.last_value(series.shares_outstanding),
        ),
    )
    if klar.margin_of_safety is None:
        missing.append("klarman_margin_of_safety (needs market intrinsic_value)")

    # ---- Wave 3: Damodaran lenses (B5) ----
    dps_last = None
    div_last = guards.last_value(series.dividends_paid)
    if div_last is not None and sh_last:
        dps_last = div_last / sh_last
    payout = (
        div_last / ni_last if div_last is not None and ni_last not in (None, 0) else None
    )
    coe = market.get("cost_of_equity")
    stable_g = market.get("stable_growth")
    gordon = damodaran_lenses.gordon_dividend_discount(
        dps_last * (1 + stable_g) if dps_last is not None and stable_g is not None else None,
        coe,
        stable_g,
    )
    if gordon is None:
        missing.append(
            "gordon_ddm (needs dividends, cost_of_equity and stable_growth)"
        )
    jpe = damodaran_lenses.justified_pe(payout, eps_cagr, coe)
    if jpe is None:
        missing.append("justified_pe (needs payout, EPS CAGR and cost_of_equity)")
    growth_val = damodaran_lenses.growth_company_value(
        fcf_last,
        market.get("high_growth"),
        int(market.get("high_growth_years", 0) or 0),
        stable_g,
        market.get("wacc"),
    )
    if growth_val is None:
        missing.append(
            "growth_company_value (needs free_cash_flow, high_growth, "
            "high_growth_years, stable_growth and wacc assumptions)"
        )
    distressed_val = damodaran_lenses.distressed_company_value(
        growth_val, market.get("distress_sale_value"), market.get("distress_probability")
    )
    if distressed_val is None:
        missing.append(
            "distressed_company_value (needs a going-concern value plus "
            "distress_sale_value and distress_probability inputs)"
        )
    expansion = damodaran_lenses.expansion_option(
        market.get("expansion_pv"),
        market.get("expansion_cost"),
        market.get("expansion_years"),
        market.get("risk_free_rate"),
        market.get("expansion_volatility"),
    )
    if expansion.call_value is None:
        missing.append(
            "expansion_option (needs expansion_pv, expansion_cost, "
            "expansion_years, risk_free_rate, expansion_volatility)"
        )

    # ---- Wave 3: trend & technical (G1/G2) ----
    prices = series.price
    n_prices = len([p for p in prices if p is not None])
    tsmom = trend_rules.time_series_momentum(prices, max(1, n_prices - 1)) \
        if n_prices >= 2 else None
    tf = trend_rules.trend_filter(prices, window=max(1, n_prices))
    wstage = trend_rules.weinstein_stage(prices, window=max(2, n_prices - 1)) \
        if n_prices >= 6 else None
    if wstage is None:
        missing.append("weinstein_stage (needs at least 6 closes)")
    box = trend_rules.darvas_box(prices, window=max(2, n_prices - 1)) \
        if n_prices >= 3 else trend_rules.BreakoutState(None, None, None, None)
    rsi_last = guards.last_value(technical.rsi(prices, 14))
    if rsi_last is None:
        missing.append("rsi_14 (needs at least 15 closes)")
    macd_res = technical.macd(prices)
    macd_last = guards.last_value(macd_res.macd_line)
    if macd_last is None:
        missing.append("macd (needs at least 27 closes)")
    ma_state = technical.ma_system_state(
        prices, fast=min(3, n_prices) or 1, slow=min(5, n_prices) or 1
    )
    assumptions.append(
        "Trend/technical rows are computed on period-end statement prices "
        f"({n_prices} point(s)); moving-average windows are in periods, not "
        "days, and RSI/MACD use their standard parameters — on annual data "
        "they are usually undefined and are reported missing, not estimated."
    )

    # ---- Wave 3: fintech lenses + composed surface (C1 + C2(a)) ----
    fin = fintech_mod.fintech_analysis(
        gross_transaction_volume=market.get("gtv"),
        net_revenue=market.get("fintech_net_revenue"),
        net_interest_income=market.get("net_interest_income"),
        average_earning_assets=market.get("average_earning_assets"),
        sales_marketing_spend=market.get("sales_marketing_spend"),
        new_customers=market.get("new_customers"),
        arpu_monthly=market.get("arpu_monthly"),
        gross_margin=market.get("fintech_gross_margin"),
        monthly_churn=market.get("monthly_churn"),
        cohort_active=market.get("cohort_active"),
        cohort_initial=market.get("cohort_initial"),
        revenue_per_user=market.get("revenue_per_user"),
        variable_cost_per_user=market.get("variable_cost_per_user"),
        fixed_costs=market.get("fixed_costs"),
        users=market.get("users"),
    )
    missing.extend(f"fintech: {m}" for m in fin.missing_inputs)

    # ---- Wave 3: B4 curriculum (static, dependency-ordered) ----
    curriculum_payload = [
        {
            "slug": m.slug,
            "name": m.name,
            "depends_on": list(m.depends_on),
            "literacy_requirements": list(m.literacy_requirements),
            "engine_ref": m.engine_ref,
            "summary": m.summary,
        }
        for m in curriculum_mod.methods_curriculum()
    ]

    # Dedupe missing while preserving order.
    seen: set[str] = set()
    missing_inputs: list[str] = []
    for m in missing:
        if m not in seen:
            seen.add(m)
            missing_inputs.append(m)

    return {
        "period_range": period_range,
        "n_periods": n,
        "trends": {
            "revenue_cagr": rev_cagr,
            "eps_cagr": eps_cagr,
            "fcf_cagr": fcf_cagr,
            "yoy_revenue_growth_latest": yoy_rev_latest,
            "gross_margin_latest": gross_m,
            "net_margin_latest": net_m,
            "margin_series": {
                "gross": _aligned(gross_series, n),
                "net": _aligned(net_series, n),
            },
            "yoy_series": {"revenue": _aligned(yoy_rev_series, n)},
        },
        "dupont": {
            "rows": dupont_all,
            "latest": dupont_latest,
            "attribution": attribution,
        },
        "forensics": {
            "altman_z": az.z,
            "altman_zone": az.zone,
            "altman_missing": list(az.missing),
            "beneish_m": bm.m,
            "beneish_flag": bm.flag,
            "beneish_missing": list(bm.missing),
            "sloan_accruals": sloan,
            "cash_conversion": cconv,
            "ccc_latest": (
                {
                    "period": ccc_latest_row.period,
                    "dso": ccc_latest_row.dso,
                    "dio": ccc_latest_row.dio,
                    "dpo": ccc_latest_row.dpo,
                    "ccc": ccc_latest_row.ccc,
                }
                if ccc_latest_row is not None
                else None
            ),
            "ccc_change_days": ccc.change_days,
            "ccc_dso_contribution": ccc.dso_contribution,
            "ccc_dio_contribution": ccc.dio_contribution,
            "ccc_dpo_contribution": ccc.dpo_contribution,
            "earnings_quality": {
                "periods_compared": eq.periods_compared,
                "periods_ocf_below_ni": eq.periods_ocf_below_ni,
                "mean_accruals_ratio": eq.mean_accruals_ratio,
                "latest_accruals_ratio": eq.latest_accruals_ratio,
                "accruals_trend_per_period": eq.accruals_trend_per_period,
            },
        },
        "valuation": {
            "graham_number": graham,
            "lynch_fair_value": lynch_fv,
            "implied_explicit_stage_growth": explicit_g,
            "implied_perpetual_growth": perpetual_g,
            "discount_rate_used": discount_rate,
            "sensitivity": sensitivity,
            "wacc_buildup": wacc_buildup_block,
            "dcf_fade": dcf_fade_block,
            "monte_carlo": mc_block,
            "discount_rate_source": discount_rate_source,
            "dcf_midyear_enterprise_value": midyear_ev,
            "dcf_end_of_year_enterprise_value": endofyear_ev,
            "forecast_conclusion": forecast_conclusion,
            "forecast_steps": forecast_steps,
        },
        "mean_reversion": mean_reversion_block,
        "lineage": lineage_block,
        "allocation": {
            "incremental_roic_average": iroic.average,
            "operating_tax_rate_latest": tax_latest,
            "dividend_payout_on_earnings": divp.payout_on_earnings,
            "dividend_payout_on_fcf": divp.payout_on_fcf,
            "dividend_years_grown": divp.years_grown,
            "dividend_cuts": divp.cuts,
            "debt_net_debt_latest": debtp.net_debt_latest,
            "debt_net_debt_to_ebit": debtp.net_debt_to_ebit,
            "debt_interest_coverage": debtp.interest_coverage,
            "debt_cagr": debtp.debt_cagr,
            "buyback_shares_cagr": bb.shares_cagr,
            "buyback_total_spent": bb.total_spent,
        },
        "backtest": backtest_block,
        "history": {
            "n_periods": coverage.n_periods,
            "span_years": coverage.span_years,
            "meets_10y_quarterly_target": coverage.meets_target,
        },
        "masters": {
            "graham": {
                "pe_ratio": graham_scr.pe_ratio,
                "pb_ratio": graham_scr.pb_ratio,
                "pe_times_pb": graham_scr.pe_times_pb,
                "current_ratio": graham_scr.current_ratio,
                "eps_all_positive": graham_scr.eps_all_positive,
                "criteria_met": graham_scr.criteria_met,
                "criteria_failed": graham_scr.criteria_failed,
                "untested": graham_scr.untested,
            },
            "dalio": {
                "diversification_factor": div_factor,
                "risk_parity_weights": rp_weights,
                "debt_cycle_gauge": dct.gauge,
                "debt_cycle_stage": dct.stage,
                "leverage_gap": dct.leverage_gap,
                "leverage_level": dct.leverage_level,
            },
            "buffett": {
                "owner_earnings_latest": btrack.owner_earnings_latest,
                "moat_mean_roic": btrack.moat.mean_roic,
                "moat_periods_above_hurdle": btrack.moat.periods_above_hurdle,
                "moat_reading": btrack.moat.reading,
                "equity_bond_spread_latest": btrack.equity_bond_spread_latest,
            },
            "schloss": {
                "pb_ratio": schloss_scr.pb_ratio,
                "price_to_ncav": schloss_scr.price_to_ncav,
                "debt_to_equity": schloss_scr.debt_to_equity,
                "criteria_met": schloss_scr.criteria_met,
                "criteria_failed": schloss_scr.criteria_failed,
                "untested": schloss_scr.untested,
            },
            "klarman": {
                "margin_of_safety": klar.margin_of_safety,
                "clears_threshold": klar.clears_threshold,
                "price_to_ncav": klar.price_to_ncav,
            },
        },
        "damodaran": {
            "gordon_ddm": gordon,
            "justified_pe": jpe,
            "growth_company_value": growth_val,
            "distressed_company_value": distressed_val,
            "expansion_option_value": expansion.call_value,
        },
        "trend_technical": {
            "time_series_momentum": tsmom,
            "trend_filter_position": tf.position,
            "trend_filter_distance": tf.distance,
            "weinstein_stage": wstage,
            "darvas_box_top": box.box_top,
            "darvas_box_bottom": box.box_bottom,
            "above_box": box.above_box,
            "rsi_14_latest": rsi_last,
            "macd_latest": macd_last,
            "ma_fast": ma_state.fast_sma,
            "ma_slow": ma_state.slow_sma,
            "price_above_fast": ma_state.price_above_fast,
            "fast_above_slow": ma_state.fast_above_slow,
            "evidence_base": trend_rules.EVIDENCE_BASE,
        },
        "fintech": {
            "take_rate": fin.take_rate,
            "net_interest_margin": fin.net_interest_margin,
            "cac": fin.cac,
            "ltv": fin.ltv,
            "ltv_to_cac": fin.ltv_to_cac,
            "cac_payback_months": fin.cac_payback_months,
            "cohort_retention": fin.cohort_retention,
            "contribution_per_user": fin.contribution_per_user,
            "total_contribution": fin.total_contribution,
            "break_even_users": fin.break_even_users,
        },
        "curriculum": curriculum_payload,
        "missing_inputs": missing_inputs,
        "assumptions": assumptions,
    }


def render_quant_section(
    series: StatementSeries, market: dict[str, Any] | None = None
) -> ReportSection | None:
    """Render the quant engine results as a report section.

    Args:
        series: Aligned statement series (oldest → newest), one ticker.
        market: Optional market snapshot. Keys: ``price``, ``market_cap``,
            ``enterprise_value``, ``net_debt``, ``currency``, ``discount_rate``
            (an analyst assumption used for the implied-growth inversions;
            when absent those rows render as unavailable).

    Returns:
        A ``ReportSection`` with ``step_number=0``, or None when the series
        has zero usable periods.
    """
    market = market or {}
    if not series.periods:
        return None

    r = compute_quant_results(series, market)
    currency = market.get("currency") or series.currency or ""
    period_range: str = r["period_range"]
    t = r["trends"]
    d = r["dupont"]
    f = r["forensics"]
    v = r["valuation"]
    a = r["allocation"]

    lines: list[str] = []
    lines.append(f"*{_EDUCATION_NOTE}*")
    lines.append("")
    lines.append(f"Computed over {r['n_periods']} fiscal period(s): {period_range}.")
    lines.append("")

    lines.append("### Growth & Margins")
    lines.append("")
    lines.append("| Metric | Value | Formula | Periods |")
    lines.append("|---|---|---|---|")
    lines.append(
        f"| Revenue CAGR | {_fmt(t['revenue_cagr'], pct=True)} | (last/first)^(1/periods) − "
        f"1 | {period_range} "
        "|"
    )
    lines.append(
        f"| Diluted EPS CAGR | {_fmt(t['eps_cagr'], pct=True)} | (last/first)^(1/periods) − "
        f"1 | {period_range} "
        "|"
    )
    lines.append(
        f"| Free cash flow CAGR | {_fmt(t['fcf_cagr'], pct=True)} | (last/first)^(1/periods) "
        f"− 1 | {period_range} "
        "|"
    )
    lines.append(
        f"| Latest YoY revenue growth | {_fmt(t['yoy_revenue_growth_latest'], pct=True)} "
        "| rev_t / rev_t−1 − 1 | latest |"
    )
    lines.append(
        f"| Latest gross margin | {_fmt(t['gross_margin_latest'], pct=True)} | gross_profit "
        "/ revenue | latest "
        "|"
    )
    lines.append(
        f"| Latest net margin | {_fmt(t['net_margin_latest'], pct=True)} | net_income / "
        "revenue | latest "
        "|"
    )
    lines.append("")

    lines.append("### DuPont ROE Decomposition")
    lines.append("")
    dl = d["latest"]
    if dl["roe"] is not None:
        lines.append(f"Latest ROE: **{_fmt(dl['roe'], pct=True)}** = margin × turnover × leverage")
        lines.append("")
        lines.append("| Component | Value | Formula |")
        lines.append("|---|---|---|")
        lines.append(f"| Net margin | {_fmt(dl['net_margin'], pct=True)} | net_income / revenue |")
        lines.append(
            f"| Asset turnover | {_fmt(dl['asset_turnover'])} | revenue / avg total_assets |"
        )
        lines.append(f"| Leverage | {_fmt(dl['leverage'])} | avg total_assets / avg total_equity |")
        attr = d["attribution"]
        first_period = d["rows"][0]["period"] if d["rows"] else "?"
        if attr["roe_change_pp"] is not None:
            lines.append("")
            lines.append(
                f"ROE change from {first_period} to {dl['period']}: "
                f"{_fmt(attr['roe_change_pp'], digits=1)}pp — "
                f"margin {_fmt(attr['margin_contribution_pp'], digits=1)}pp, "
                f"turnover {_fmt(attr['turnover_contribution_pp'], digits=1)}pp, "
                f"leverage {_fmt(attr['leverage_contribution_pp'], digits=1)}pp."
            )
    else:
        lines.append(
            "DuPont decomposition unavailable — required inputs missing (see Missing inputs)."
        )
    lines.append("")

    lines.append("### Forensic Screens")
    lines.append("")
    lines.append(
        "> Altman Z and Beneish M are statistical **screens, not verdicts**. "
        "A flag means 'look closer', never 'this company will fail / is fraudulent'."
    )
    lines.append("")
    if f["altman_z"] is not None and f["altman_zone"] is not None:
        lines.append(
            f"- **Altman Z-score:** {_fmt(f['altman_z'])} — zone **{f['altman_zone']}** "
            "(safe > 2.99, grey 1.81–2.99, distress < 1.81). Screen, not a verdict."
        )
    else:
        lines.append("- **Altman Z-score:** n/a")
    if f["beneish_m"] is not None:
        flag_txt = "FLAGGED (M > −1.78)" if f["beneish_flag"] else "not flagged"
        lines.append(
            f"- **Beneish M-score:** {_fmt(f['beneish_m'])} — {flag_txt}. Screen, not a verdict."
        )
    else:
        lines.append("- **Beneish M-score:** n/a")
    lines.append(
        f"- **Sloan accruals ratio:** {_fmt(f['sloan_accruals'])} — "
        "(net_income − operating_cash_flow) / total_assets"
    )
    lines.append(
        f"- **Cash conversion:** {_fmt(f['cash_conversion'], pct=True)} — "
        "operating_cash_flow / net_income"
    )
    ccc_latest = f["ccc_latest"]
    if ccc_latest is not None:
        lines.append(
            f"- **Cash conversion cycle ({ccc_latest['period']}):** "
            f"{_fmt(ccc_latest['ccc'], digits=1)} days = DSO {_fmt(ccc_latest['dso'], digits=1)} "
            f"+ DIO {_fmt(ccc_latest['dio'], digits=1)} - DPO {_fmt(ccc_latest['dpo'], digits=1)}"
            f"; change over the window {_fmt(f['ccc_change_days'], digits=1)} days."
        )
    else:
        lines.append("- **Cash conversion cycle:** n/a")
    eqr = f["earnings_quality"]
    lines.append(
        f"- **Earnings quality:** operating cash flow ran below net income in "
        f"{eqr['periods_ocf_below_ni']} of {eqr['periods_compared']} comparable period(s); "
        f"mean Sloan accruals ratio {_fmt(eqr['mean_accruals_ratio'])}, "
        f"latest {_fmt(eqr['latest_accruals_ratio'])}. Descriptive screen, not a verdict."
    )
    lines.append("")

    lines.append("### Valuation Checks")
    lines.append("")
    lines.append("| Metric | Value | Formula |")
    lines.append("|---|---|---|")
    lines.append(
        f"| Graham number | {_fmt(v['graham_number'])} {currency} | √(22.5 × EPS × BVPS) |"
    )
    lines.append(
        f"| Lynch fair value (PEG = 1) | {_fmt(v['lynch_fair_value'])} {currency} | EPS × "
        "EPS-growth-% "
        "|"
    )
    lines.append(
        f"| Implied explicit-stage growth | {_fmt(v['implied_explicit_stage_growth'], pct=True)} | "
        "reverse DCF bisection: constant g over 5 explicit years + Gordon terminal, solved "
        "for current EV "
        "|"
    )
    lines.append(
        f"| Implied perpetual growth | {_fmt(v['implied_perpetual_growth'], pct=True)} | "
        "Gordon algebra: g = (EV×r − FCF) / (EV + FCF) |"
    )
    lines.append(
        f"| Forward DCF, mid-year convention | {_fmt(v['dcf_midyear_enterprise_value'])} "
        f"{currency} | FCF discounted at (1+r)^(t - 0.5); same inputs give "
        f"{_fmt(v['dcf_end_of_year_enterprise_value'])} {currency} end-of-year |"
    )
    lines.append("")
    if v["forecast_conclusion"] is not None:
        lines.append(f"**Forecast (assertive arithmetic):** {v['forecast_conclusion']}")
        lines.append("")
        for step in v["forecast_steps"]:
            lines.append(f"- {step['label']}: {step['expression']}")
        lines.append("")

    wb = v["wacc_buildup"]
    lines.append("### WACC Build-Up (CAPM / Hamada)")
    lines.append("")
    if wb["wacc"] is not None:
        lines.append(
            "The discount rate is built, not assumed — every step is shown. "
            f"Weights basis: **{wb['weights_basis']}**."
        )
        lines.append("")
        lines.append("| Step | Value | Arithmetic |")
        lines.append("|---|---|---|")
        lines.append(
            f"| Current D/E | {_fmt(wb['debt_equity_current'])} | market debt / market equity |"
        )
        lines.append(
            f"| Unlevered beta | {_fmt(wb['unlevered_beta'])} | β / (1 + (1 − t) × D/E), "
            f"t = {_fmt(wb['tax_rate'], pct=True)} |"
        )
        lines.append(
            f"| Relevered beta | {_fmt(wb['relevered_beta'])} | βu × (1 + (1 − t) × D/E target) |"
        )
        lines.append(
            f"| Cost of equity | {_fmt(wb['cost_of_equity'], pct=True)} | rf + β × ERP (CAPM) |"
        )
        lines.append(
            f"| After-tax cost of debt | {_fmt(wb['after_tax_cost_of_debt'], pct=True)} | "
            f"{_fmt(wb['pretax_cost_of_debt'], pct=True)} × (1 − t); pre-tax rate = latest "
            "interest expense / total debt (observed) |"
        )
        lines.append(
            f"| **WACC** | **{_fmt(wb['wacc'], pct=True)}** | "
            f"{_fmt(wb['equity_weight'], pct=True)} × cost of equity + "
            f"{_fmt(wb['debt_weight'], pct=True)} × after-tax cost of debt |"
        )
    else:
        lines.append("WACC build-up unavailable — missing: " + ", ".join(wb["missing"]) + ".")
    lines.append("")

    df = v["dcf_fade"]
    lines.append("### DCF — Growth Fade Schedule")
    lines.append("")
    if df["enterprise_value"] is not None:
        lines.append(
            f"Growth fades linearly from {_fmt(df['start_growth'], pct=True)} to the "
            f"terminal {_fmt(df['terminal_growth'], pct=True)} over "
            f"{len(df['growth_rates'])} years — no cliff. Discounted at "
            f"{_fmt(df['discount_rate'], pct=True)} ({df['discount_rate_source']})."
        )
        lines.append("")
        lines.append("| Year | Growth | FCF |")
        lines.append("|---|---|---|")
        for idx, (g, cf) in enumerate(zip(df["growth_rates"], df["cash_flows"]), start=1):
            lines.append(f"| {idx} | {_fmt(g, pct=True)} | {_fmt(cf)} |")
        lines.append(f"| PV of explicit FCF | | {_fmt(df['pv_explicit'])} {currency} |")
        lines.append(f"| PV of terminal value | | {_fmt(df['pv_terminal'])} {currency} |")
        lines.append(f"| **Enterprise value** | | **{_fmt(df['enterprise_value'])} {currency}** |")
        if df["per_share"] is not None:
            lines.append(
                f"| Per share (EV − net debt) / shares | | {_fmt(df['per_share'])} {currency} |"
            )
    else:
        lines.append("Fade DCF unavailable — see Missing inputs.")
    lines.append("")

    mc = v["monte_carlo"]
    lines.append("### Monte Carlo DCF")
    lines.append("")
    if mc["p50"] is not None:
        lines.append(
            f"{mc['n_included']} of {mc['n_paths']} simulated paths produced a value "
            f"({mc['n_excluded']} excluded: drawn discount rate ≤ terminal growth). "
            "Growth and margin dispersions are observed historical standard deviations; "
            "the discount-rate dispersion is a labelled assumption (see Assumptions)."
        )
        lines.append("")
        lines.append("| Percentile | Enterprise value | Per share |")
        lines.append("|---|---|---|")
        lines.append(
            f"| P10 | {_fmt(mc['p10'])} {currency} | {_fmt(mc['per_share_p10'])} {currency} |"
        )
        lines.append(
            f"| P50 | {_fmt(mc['p50'])} {currency} | {_fmt(mc['per_share_p50'])} {currency} |"
        )
        lines.append(
            f"| P90 | {_fmt(mc['p90'])} {currency} | {_fmt(mc['per_share_p90'])} {currency} |"
        )
        lines.append(f"| Mean (σ {_fmt(mc['stdev'])}) | {_fmt(mc['mean'])} {currency} | |")
    else:
        lines.append("Monte Carlo DCF unavailable — see Missing inputs.")
    lines.append("")

    mr = r["mean_reversion"]
    lines.append("### Mean Reversion (Fade to Median)")
    lines.append("")
    for label, key in (("Net margin", "net_margin"), ("Revenue growth", "revenue_growth")):
        blk = mr[key]
        if blk["path"] is not None:
            path_txt = " → ".join(_fmt(x, pct=True) for x in blk["path"])
            lines.append(
                f"- **{label}:** current {_fmt(blk['current'], pct=True)}, target "
                f"{_fmt(blk['target'], pct=True)} ({blk['target_basis']}), "
                f"half-life {blk['half_life_years']:g} yrs → {path_txt}"
            )
        else:
            lines.append(f"- **{label}:** n/a")
    lines.append("")

    lin = r["lineage"]
    lines.append("### Data Lineage")
    lines.append("")
    lines.append(
        f"Source: **{lin['source'] or 'not stamped by the provider'}**. "
        "As-of is the latest period-end date carrying data for each input."
    )
    lines.append("")
    lines.append("| Input | Periods with data | As of |")
    lines.append("|---|---|---|")
    for e in lin["entries"]:
        lines.append(f"| {e['series']} | {e['periods_with_data']} | {e['as_of'] or 'n/a'} |")
    lines.append("")

    lines.append("### Capital Allocation")
    lines.append("")
    if a["incremental_roic_average"] is not None:
        lines.append(
            f"- **Average incremental ROIC:** {_fmt(a['incremental_roic_average'], pct=True)}"
        )
        lines.append(
            f"  - Operating tax rate (latest): {_fmt(a['operating_tax_rate_latest'], pct=True)} — "
            "t = tax_expense / (ebit − interest_expense), spec amendment A1"
        )
    else:
        lines.append(
            "- **Incremental ROIC:** n/a — unavailable when tax/interest inputs are missing."
        )
    lines.append(
        f"- **Dividend:** payout on earnings {_fmt(a['dividend_payout_on_earnings'], pct=True)}, "
        f"payout on FCF {_fmt(a['dividend_payout_on_fcf'], pct=True)}, "
        f"{a['dividend_years_grown']} consecutive annual increase(s), {a['dividend_cuts']} cut(s)."
    )
    lines.append(
        f"- **Debt:** net debt {_fmt(a['debt_net_debt_latest'])} {currency}, "
        f"net debt / EBIT {_fmt(a['debt_net_debt_to_ebit'])}, "
        f"interest coverage {_fmt(a['debt_interest_coverage'])}, "
        f"debt CAGR {_fmt(a['debt_cagr'], pct=True)}."
    )
    lines.append(
        f"- **Buybacks:** shares CAGR {_fmt(a['buyback_shares_cagr'], pct=True)}, "
        f"total spent {_fmt(a['buyback_total_spent'])} {currency}."
    )
    lines.append("")

    bt = r["backtest"]
    if bt is not None:
        lines.append("### Backtest — the framework as of three periods ago")
        lines.append("")
        lines.append(
            f"As of {bt['as_of_period']}: Altman Z {_fmt(bt['altman_z'])} "
            f"(zone {bt['altman_zone'] or 'n/a'}), Beneish M {_fmt(bt['beneish_m'])}, "
            f"Sloan accruals {_fmt(bt['sloan_accruals'])}. In the "
            f"{bt['periods_forward']} period(s) that followed, revenue changed "
            f"{_fmt(bt['revenue_growth_realized'], pct=True)} and free cash flow "
            f"{_fmt(bt['fcf_growth_realized'], pct=True)}. Shown side by side for "
            "study; the screens are not predictions and this is not a scorecard."
        )
        lines.append("")


    ms = r["masters"]
    dm = r["damodaran"]
    tt = r["trend_technical"]
    fn = r["fintech"]
    lines.append("### Masters & Lenses (Wave 3)")
    lines.append("")
    g = ms["graham"]
    lines.append(
        f"- **Graham screen:** P/E {_fmt(g['pe_ratio'])}, P/B {_fmt(g['pb_ratio'])}, "
        f"P/E x P/B {_fmt(g['pe_times_pb'])}, current ratio {_fmt(g['current_ratio'])} — "
        f"criteria met: {', '.join(g['criteria_met']) or 'none'}; "
        f"failed: {', '.join(g['criteria_failed']) or 'none'}; "
        f"untested: {', '.join(g['untested']) or 'none'}. A screen reports "
        "criteria; it does not recommend an action."
    )
    dl = ms["dalio"]
    lines.append(
        f"- **Dalio:** debt-cycle gauge **{dl['debt_cycle_gauge'] or 'n/a'}**, "
        f"template stage **{dl['debt_cycle_stage'] or 'n/a'}** "
        f"(leverage gap {_fmt(dl['leverage_gap'], pct=True)}, level "
        f"{_fmt(dl['leverage_level'])}); diversification factor "
        f"{_fmt(dl['diversification_factor'])}; risk-parity weights "
        f"{dl['risk_parity_weights'] if dl['risk_parity_weights'] else 'n/a'}."
    )
    bf = ms["buffett"]
    lines.append(
        f"- **Buffett track:** owner earnings (latest) "
        f"{_fmt(bf['owner_earnings_latest'])} {currency}; moat reading "
        f"**{bf['moat_reading'] or 'n/a'}** (mean ROIC "
        f"{_fmt(bf['moat_mean_roic'], pct=True)}); equity-bond spread "
        f"{_fmt(bf['equity_bond_spread_latest'], pct=True)}."
    )
    sc = ms["schloss"]
    km = ms["klarman"]
    lines.append(
        f"- **Schloss / Klarman:** P/B {_fmt(sc['pb_ratio'])}, price/NCAV "
        f"{_fmt(sc['price_to_ncav'])}; margin of safety "
        f"{_fmt(km['margin_of_safety'], pct=True)} "
        f"(clears one-third threshold: {km['clears_threshold']})."
    )
    lines.append(
        f"- **Damodaran lenses:** Gordon DDM {_fmt(dm['gordon_ddm'])} {currency}; "
        f"justified P/E {_fmt(dm['justified_pe'])}; growth-company value "
        f"{_fmt(dm['growth_company_value'])}; distressed value "
        f"{_fmt(dm['distressed_company_value'])}; expansion option "
        f"{_fmt(dm['expansion_option_value'])}."
    )
    lines.append("")
    lines.append("### Trend & Technical (Wave 3)")
    lines.append("")
    lines.append(
        f"- Time-series momentum (full window): {_fmt(tt['time_series_momentum'], pct=True)}; "
        f"trend filter: **{tt['trend_filter_position'] or 'n/a'}** the long average "
        f"(distance {_fmt(tt['trend_filter_distance'], pct=True)}); Weinstein stage "
        f"{tt['weinstein_stage'] if tt['weinstein_stage'] is not None else 'n/a'}; "
        f"Darvas box {_fmt(tt['darvas_box_bottom'])}-{_fmt(tt['darvas_box_top'])}, "
        f"above box: {tt['above_box']}."
    )
    lines.append(
        f"- RSI(14) latest: {_fmt(tt['rsi_14_latest'])}; MACD latest: "
        f"{_fmt(tt['macd_latest'])}; MA fast/slow (periods): {_fmt(tt['ma_fast'])} / "
        f"{_fmt(tt['ma_slow'])}. *{tt['evidence_base']}*"
    )
    lines.append("")
    lines.append("### Fintech Lenses (Wave 3)")
    lines.append("")
    lines.append(
        f"- Take rate {_fmt(fn['take_rate'], pct=True)}; NIM "
        f"{_fmt(fn['net_interest_margin'], pct=True)}; CAC {_fmt(fn['cac'])}; "
        f"LTV {_fmt(fn['ltv'])}; LTV/CAC {_fmt(fn['ltv_to_cac'])}; CAC payback "
        f"{_fmt(fn['cac_payback_months'])} months; contribution per user "
        f"{_fmt(fn['contribution_per_user'])}; break-even users "
        f"{_fmt(fn['break_even_users'])}. Inputs not supplied are named under "
        "Missing inputs."
    )
    lines.append("")
    lines.append("### Missing inputs")
    lines.append("")
    for m in r["missing_inputs"]:
        lines.append(f"- {m}")
    lines.append("")

    return ReportSection(
        step_number=_QUANT_STEP_NUMBER,
        title=QUANT_SECTION_TITLE,
        content="\n".join(lines),
        assumptions=[
            Assumption(
                label="Discount rate",
                value=x,
                source="quant section input",
                confidence="Low",
                note="Analyst assumption, not observed market data.",
            )
            for x in r["assumptions"]
        ],
        data_gaps=r["missing_inputs"],
    )
