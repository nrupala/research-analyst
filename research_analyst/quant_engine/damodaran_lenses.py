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

"""Damodaran valuation lenses beyond value drivers (Wave 3: B5).

Dividend-discount variants, the relative-valuation framework, growth
and distressed company valuation, private-firm valuation, and real
options — each a working lens with its arithmetic shown. Every lens
returns None (or names its missing inputs) rather than assuming a
number the caller did not supply.
"""
# Module: research_analyst/quant_engine/damodaran_lenses.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

from .guards import div

_NORM = NormalDist()


def gordon_dividend_discount(
    next_dividend: float | None, cost_of_equity: float | None, growth: float | None
) -> float | None:
    """Gordon growth model: V = D1 / (r - g).

    Golden: D1 2, r 10%, g 4% -> 2 / 0.06 = 33.3333. None when any input
    is missing or r <= g (the series does not converge — an honest None,
    not an infinite value).
    """
    if next_dividend is None or cost_of_equity is None or growth is None:
        return None
    if cost_of_equity <= growth:
        return None
    return next_dividend / (cost_of_equity - growth)


def two_stage_dividend_discount(
    current_dividend: float | None,
    high_growth: float | None,
    high_years: int,
    stable_growth: float | None,
    cost_of_equity: float | None,
) -> float | None:
    """Two-stage DDM: dividends grow at ``high_growth`` for ``high_years``,
    then at ``stable_growth`` forever (Gordon terminal at the switch).

    Golden (hand-computed): D0 1, g_high 20% x 3y, g_stable 3%, r 10% ->
    PV(dividends 1.20, 1.44, 1.728) + PV(terminal 25.4263) = 22.6824.
    None on missing inputs, r <= stable growth, or high_years < 1.
    """
    if (
        current_dividend is None
        or high_growth is None
        or stable_growth is None
        or cost_of_equity is None
    ):
        return None
    if high_years < 1 or cost_of_equity <= stable_growth:
        return None
    value = 0.0
    div_now = current_dividend
    for t in range(1, high_years + 1):
        div_now = div_now * (1 + high_growth)
        value += div_now / (1 + cost_of_equity) ** t
    terminal = div_now * (1 + stable_growth) / (cost_of_equity - stable_growth)
    value += terminal / (1 + cost_of_equity) ** high_years
    return value


def justified_pe(
    payout_ratio: float | None, growth: float | None, cost_of_equity: float | None
) -> float | None:
    """Justified forward P/E from fundamentals: payout*(1+g) / (r - g).

    The relative-valuation anchor: a multiple is only high or low against
    what payout, growth and risk justify. Golden: payout 0.5, g 4%,
    r 10% -> 0.52 / 0.06 = 8.6667. None on missing inputs or r <= g.
    """
    if payout_ratio is None or growth is None or cost_of_equity is None:
        return None
    if cost_of_equity <= growth:
        return None
    return payout_ratio * (1 + growth) / (cost_of_equity - growth)


def relative_valuation(
    driver: float | None, target_multiple: float | None
) -> float | None:
    """Relative valuation: value = driver x multiple (e.g. EBITDA x EV/EBITDA).

    The multiple must come from the caller's comparable set — this lens
    does the multiplication and nothing else; it does not choose peers.
    """
    if driver is None or target_multiple is None:
        return None
    return driver * target_multiple


def growth_company_value(
    current_fcff: float | None,
    high_growth: float | None,
    high_years: int,
    stable_growth: float | None,
    wacc: float | None,
) -> float | None:
    """Two-stage FCFF value for a growth company (Damodaran's template):
    FCFF compounds at ``high_growth`` for ``high_years``, then a Gordon
    terminal at ``stable_growth``, all discounted at WACC.

    Golden (hand-computed): FCFF 100, g_high 15% x 2y, g_stable 3%,
    WACC 10% -> 115/1.1 + 132.25/1.21 + (132.25*1.03/0.07)/1.21
    = 104.5455 + 109.2975 + 1608.2349 = 1822.0779.
    None on missing inputs, WACC <= stable growth, or high_years < 1.
    """
    if (
        current_fcff is None
        or high_growth is None
        or stable_growth is None
        or wacc is None
    ):
        return None
    if high_years < 1 or wacc <= stable_growth:
        return None
    value = 0.0
    fcff_now = current_fcff
    for t in range(1, high_years + 1):
        fcff_now = fcff_now * (1 + high_growth)
        value += fcff_now / (1 + wacc) ** t
    terminal = fcff_now * (1 + stable_growth) / (wacc - stable_growth)
    value += terminal / (1 + wacc) ** high_years
    return value


def distressed_company_value(
    going_concern_value: float | None,
    distress_sale_value: float | None,
    distress_probability: float | None,
) -> float | None:
    """Distressed valuation: (1-p) x going-concern + p x distress-sale value.

    Damodaran's expected-value treatment of distress: a conventional DCF
    overstates a distressed firm because it prices survival as certain.
    Golden: p 0.30, GC 100, sale 40 -> 0.7*100 + 0.3*40 = 82. None on
    missing inputs or p outside [0, 1].
    """
    if (
        going_concern_value is None
        or distress_sale_value is None
        or distress_probability is None
    ):
        return None
    if not 0.0 <= distress_probability <= 1.0:
        return None
    prob = distress_probability
    return (1 - prob) * going_concern_value + prob * distress_sale_value


def private_firm_value(
    public_comparable_value: float | None, illiquidity_discount: float | None
) -> float | None:
    """Private-firm value: comparable value x (1 - illiquidity discount).

    The discount is an explicit caller input (empirical studies put it
    broadly in the 20-35% range for minority private stakes; this lens
    asserts no single figure). Golden: 100 x (1 - 0.25) = 75. None on
    missing inputs or a discount outside [0, 1).
    """
    if public_comparable_value is None or illiquidity_discount is None:
        return None
    if not 0.0 <= illiquidity_discount < 1.0:
        return None
    return public_comparable_value * (1 - illiquidity_discount)


def size_adjusted_cost_of_equity(
    capm_cost: float | None, size_premium: float | None
) -> float | None:
    """Cost of equity for a small/private firm: CAPM + size premium.

    Private-firm discount rates add the size premium the public CAPM
    omits. Both inputs are the caller's; nothing is assumed.
    """
    if capm_cost is None or size_premium is None:
        return None
    return capm_cost + size_premium


@dataclass
class RealOptionValue:
    """Black-Scholes value of a real option (contingent claim)."""

    #: Call value — the option's worth today.
    call_value: float | None
    #: d1 of the Black-Scholes formula (for audit).
    d1: float | None
    #: d2 = d1 - sigma*sqrt(T) (for audit).
    d2: float | None


def expansion_option(
    present_value_of_expansion: float | None,
    expansion_cost: float | None,
    years: float | None,
    risk_free: float | None,
    volatility: float | None,
) -> RealOptionValue:
    """Value an expansion option as a Black-Scholes call.

    S = PV of the expansion's cash flows, K = cost to expand, T = how
    long the option stays open, sigma = volatility of S. Golden (the
    textbook equity-as-a-call case): S = K = 100, T = 1, r = 5%,
    sigma = 20% -> call = 10.4506. None on missing/non-positive inputs.
    The same formula values equity as a call on firm value (strike =
    face value of debt) — the contingent-claims reading of a levered firm.
    """
    if (
        present_value_of_expansion is None
        or expansion_cost is None
        or years is None
        or risk_free is None
        or volatility is None
    ):
        return RealOptionValue(call_value=None, d1=None, d2=None)
    s, k, t, r, sigma = (
        present_value_of_expansion,
        expansion_cost,
        years,
        risk_free,
        volatility,
    )
    if s <= 0 or k <= 0 or t <= 0 or sigma <= 0:
        return RealOptionValue(call_value=None, d1=None, d2=None)
    d1 = (math.log(s / k) + (r + sigma * sigma / 2) * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    call = s * _NORM.cdf(d1) - k * math.exp(-r * t) * _NORM.cdf(d2)
    return RealOptionValue(call_value=call, d1=d1, d2=d2)


def equity_as_call(
    firm_value: float | None,
    debt_face_value: float | None,
    years_to_maturity: float | None,
    risk_free: float | None,
    firm_volatility: float | None,
) -> float | None:
    """Equity value as a call on the firm's assets (Merton contingent claim).

    Thin wrapper over :func:`expansion_option` with the capital-structure
    reading: shareholders own a call on firm value struck at the debt's
    face value. Returns just the call value.
    """
    return expansion_option(
        firm_value, debt_face_value, years_to_maturity, risk_free, firm_volatility
    ).call_value


__all__ = [
    "RealOptionValue",
    "distressed_company_value",
    "equity_as_call",
    "expansion_option",
    "gordon_dividend_discount",
    "growth_company_value",
    "justified_pe",
    "private_firm_value",
    "relative_valuation",
    "size_adjusted_cost_of_equity",
    "two_stage_dividend_discount",
    "div",
]
