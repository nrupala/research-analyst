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

"""Fintech company-analysis lenses (Wave 3: C1) and the composed
full-depth fintech analysis surface (C2(a)).

Take rate, net interest margin, CAC/LTV, CAC payback, cohort retention
and unit economics as pure functions, plus :func:`fintech_analysis`,
which composes them into one surface over explicitly supplied inputs.
Every input the caller does not supply is named in ``missing_inputs``;
no lens estimates a number it was not given. Research and education
only — unit economics describe a business model, they do not rate it.
"""
# Module: research_analyst/quant_engine/fintech.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

from dataclasses import dataclass, field

from .guards import div
from .series import Series


def take_rate(
    gross_transaction_volume: float | None, net_revenue: float | None
) -> float | None:
    """Take rate = net revenue / gross transaction volume.

    The monetization share a platform keeps from the flow it processes.
    Golden: (1000, 25) -> 0.025. None on missing inputs or GTV <= 0.
    (DeepSeek draft verified against this golden unchanged.)
    """
    if gross_transaction_volume is None or gross_transaction_volume <= 0:
        return None
    return div(net_revenue, gross_transaction_volume)


def net_interest_margin(
    net_interest_income: float | None, average_earning_assets: float | None
) -> float | None:
    """NIM = net interest income / average earning assets.

    Golden: (40, 1000) -> 0.04. None on missing inputs or assets <= 0.
    """
    if average_earning_assets is None or average_earning_assets <= 0:
        return None
    return div(net_interest_income, average_earning_assets)


@dataclass
class CacLtv:
    """Customer-acquisition economics (monthly ARPU/churn basis)."""

    #: sales & marketing spend / new customers.
    cac: float | None
    #: ARPU x gross margin / monthly churn (expected lifetime gross profit).
    ltv: float | None
    #: LTV / CAC.
    ltv_to_cac: float | None
    #: CAC / (ARPU x gross margin) — months to recover acquisition cost.
    cac_payback_months: float | None


def cac_ltv(
    sales_marketing_spend: float | None,
    new_customers: float | None,
    arpu_monthly: float | None,
    gross_margin: float | None,
    monthly_churn: float | None,
) -> CacLtv:
    """CAC, LTV, LTV/CAC and CAC payback from the standard definitions.

    Golden: spend 10000, customers 100 -> CAC 100; ARPU 50, margin 0.8,
    churn 0.02 -> LTV 2000, LTV/CAC 20, payback 2.5 months. Each output
    is None when its own inputs are missing — a partial answer, honestly
    partial. (DeepSeek's draft returned a bare dict; integrated as this
    typed dataclass for consistency with the rest of the engine —
    defect fixed pre-integration.)
    """
    cac = (
        div(sales_marketing_spend, new_customers)
        if new_customers is not None and new_customers > 0
        else None
    )
    monthly_gp = (
        arpu_monthly * gross_margin
        if arpu_monthly is not None and gross_margin is not None
        else None
    )
    ltv = (
        monthly_gp / monthly_churn
        if monthly_gp is not None and monthly_churn is not None and monthly_churn > 0
        else None
    )
    return CacLtv(
        cac=cac,
        ltv=ltv,
        ltv_to_cac=div(ltv, cac) if cac is not None and cac > 0 else None,
        cac_payback_months=(
            cac / monthly_gp if cac is not None and monthly_gp is not None
            and monthly_gp > 0 else None
        ),
    )


def cohort_retention(active_by_period: Series, initial: float | None) -> Series:
    """Cohort retention: active_t / initial for each period.

    Golden: [100, 80, 60] with initial 100 -> [1.0, 0.8, 0.6]. None
    entries propagate; a missing/non-positive initial makes every
    period None (the cohort size is the denominator of every rate).
    """
    if initial is None or initial <= 0:
        return [None] * len(active_by_period)
    return [div(a, initial) for a in active_by_period]


@dataclass
class UnitEconomics:
    """Per-user unit economics and the break-even scale."""

    #: revenue per user - variable cost per user.
    contribution_per_user: float | None
    #: contribution per user x users.
    total_contribution: float | None
    #: fixed costs / contribution per user; None when contribution <= 0
    #: (no scale breaks even on a negative-margin user).
    break_even_users: float | None


def unit_economics(
    revenue_per_user: float | None,
    variable_cost_per_user: float | None,
    fixed_costs: float | None,
    users: float | None,
) -> UnitEconomics:
    """Unit economics: contribution margin, total contribution, break-even.

    Golden: revenue 50, cost 30, fixed 10000, users 1000 -> margin 20,
    contribution 20000, break-even 500 users.
    """
    margin = (
        revenue_per_user - variable_cost_per_user
        if revenue_per_user is not None and variable_cost_per_user is not None
        else None
    )
    total = margin * users if margin is not None and users is not None else None
    breakeven = (
        fixed_costs / margin
        if fixed_costs is not None and margin is not None and margin > 0
        else None
    )
    return UnitEconomics(
        contribution_per_user=margin, total_contribution=total,
        break_even_users=breakeven,
    )


@dataclass
class FintechAnalysis:
    """C2(a): the composed full-depth fintech analysis surface.

    Every C1 lens over one explicit input set, with the inputs that
    were not supplied named in ``missing_inputs``. A field is None
    exactly when its inputs were not supplied — the surface shows the
    shape of a complete fintech analysis and honestly blanks the parts
    the data does not reach.
    """

    take_rate: float | None
    net_interest_margin: float | None
    cac: float | None
    ltv: float | None
    ltv_to_cac: float | None
    cac_payback_months: float | None
    #: Retention of the primary cohort, per period.
    cohort_retention: Series
    contribution_per_user: float | None
    total_contribution: float | None
    break_even_users: float | None
    missing_inputs: list[str] = field(default_factory=list)


def fintech_analysis(
    *,
    gross_transaction_volume: float | None = None,
    net_revenue: float | None = None,
    net_interest_income: float | None = None,
    average_earning_assets: float | None = None,
    sales_marketing_spend: float | None = None,
    new_customers: float | None = None,
    arpu_monthly: float | None = None,
    gross_margin: float | None = None,
    monthly_churn: float | None = None,
    cohort_active: Series | None = None,
    cohort_initial: float | None = None,
    revenue_per_user: float | None = None,
    variable_cost_per_user: float | None = None,
    fixed_costs: float | None = None,
    users: float | None = None,
) -> FintechAnalysis:
    """Compose every C1 lens over one supplied input set (C2(a)).

    Keyword-only inputs: a fintech's filings rarely carry all of these,
    so each lens runs on what is given and the rest is named missing.
    """
    missing: list[str] = []
    tr = take_rate(gross_transaction_volume, net_revenue)
    if tr is None:
        missing.append("take_rate (needs gross_transaction_volume and net_revenue)")
    nim = net_interest_margin(net_interest_income, average_earning_assets)
    if nim is None:
        missing.append(
            "net_interest_margin (needs net_interest_income and average_earning_assets)"
        )
    cl = cac_ltv(sales_marketing_spend, new_customers, arpu_monthly, gross_margin,
                 monthly_churn)
    if cl.cac is None or cl.ltv is None:
        missing.append(
            "cac_ltv (needs sales_marketing_spend, new_customers, arpu_monthly, "
            "gross_margin, monthly_churn)"
        )
    retention: Series = []
    if cohort_active is not None:
        retention = cohort_retention(cohort_active, cohort_initial)
        if all(v is None for v in retention):
            missing.append("cohort_retention (needs cohort_initial > 0)")
    else:
        missing.append("cohort_retention (needs cohort_active series)")
    ue = unit_economics(revenue_per_user, variable_cost_per_user, fixed_costs, users)
    if ue.contribution_per_user is None:
        missing.append(
            "unit_economics (needs revenue_per_user and variable_cost_per_user)"
        )
    return FintechAnalysis(
        take_rate=tr,
        net_interest_margin=nim,
        cac=cl.cac,
        ltv=cl.ltv,
        ltv_to_cac=cl.ltv_to_cac,
        cac_payback_months=cl.cac_payback_months,
        cohort_retention=retention,
        contribution_per_user=ue.contribution_per_user,
        total_contribution=ue.total_contribution,
        break_even_users=ue.break_even_users,
        missing_inputs=missing,
    )
