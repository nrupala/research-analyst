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

"""Cost of capital and intrinsic-value mathematics.

Pure functions over scalars and short arrays: CAPM cost of equity,
WACC, a two-stage free-cash-flow DCF with a Gordon-growth terminal
value, reverse DCF (implied growth via bisection), the one-period
Gordon-algebra implied perpetual growth, historical multiple
percentiles, and a two-dimensional sensitivity grid. Wave 1 additions
(2026-12-02): linear growth-fade schedules (A3), a full WACC build-up
with Hamada unlever/relever (A1), and a seeded Monte Carlo DCF (A2).

Nulls in, nulls out — every function returns None (rather than
throwing) when a required input is missing or a guard is violated, so
report renderers can print "data unavailable" instead of a fabricated
number. Research/education only: nothing here is a buy/sell signal.

Ported from quant/src/valuation.ts, with spec amendment A2
(docs/quant-engine-spec-amendments.md): the two implied-growth
inversions carry distinct labels — "implied explicit-stage growth"
for :func:`reverse_dcf`, "implied perpetual growth" for
:func:`implied_perpetual_growth` — never a bare "implied growth".
"""
# Module: research_analyst/quant_engine/valuation.py | Version: 0.2.0 | Updated: 2026-12-02

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field

from .guards import defined
from .series import Series


def capm_cost_of_equity(
    risk_free: float | None,
    beta: float | None,
    equity_risk_premium: float | None,
) -> float | None:
    """Cost of equity from the Sharpe–Lintner–Mossin CAPM.

    Formula: re = rf + β × ERP
    Source: Sharpe (1964), Lintner (1965), Mossin (1966).

    Null semantics: None when any input is None or non-finite — equity
    cannot be priced on risk the caller cannot observe.
    """
    if (
        risk_free is None
        or beta is None
        or equity_risk_premium is None
        or not math.isfinite(risk_free)
        or not math.isfinite(beta)
        or not math.isfinite(equity_risk_premium)
    ):
        return None
    return risk_free + beta * equity_risk_premium


def wacc(
    cost_of_equity: float | None,
    cost_of_debt: float | None,
    tax_rate: float | None,
    market_equity: float | None,
    market_debt: float | None,
) -> float | None:
    """Weighted average cost of capital.

    Formula: WACC = re × (E / V) + rd × (1 − t) × (D / V),  V = E + D

    Null semantics: None when any input is None/non-finite, or when
    V = E + D ≤ 0 (there is no observable capital base to weight).
    """
    for v in (cost_of_equity, cost_of_debt, tax_rate, market_equity, market_debt):
        if v is None or not math.isfinite(v):
            return None
    assert (
        cost_of_equity is not None
        and cost_of_debt is not None
        and tax_rate is not None
        and market_equity is not None
        and market_debt is not None
    )
    v = market_equity + market_debt
    if v <= 0:
        return None
    return (
        (cost_of_equity * market_equity) / v
        + (cost_of_debt * (1 - tax_rate) * market_debt) / v
    )


@dataclass
class DcfResult:
    """Result of :func:`dcf`."""

    #: Present value of the whole projection: pvExplicit + pvTerminal.
    enterprise_value: float
    #: Σ FCF_t / (1+r)^t over the explicit period.
    pv_explicit: float
    #: TV_n / (1+r)^n, the discounted Gordon terminal value.
    pv_terminal: float
    #: The explicit-period free cash flows, undiscounted, oldest → newest.
    cash_flows: list[float | None]


def dcf(
    fcf0: float | None,
    growth_rates: list[float],
    discount_rate: float | None,
    terminal_growth: float | None,
) -> DcfResult | None:
    """Two-stage free-cash-flow DCF with a Gordon-growth terminal value.

    Explicit period (t = 1..n, n = len(growth_rates)):
      FCF_t = fcf0 × Π_{i=1..t} (1 + g_i)
    Terminal value at year n (Gordon & Shapiro, 1956):
      TV_n = FCF_n × (1 + g) / (r − g)
    Enterprise value:
      EV = Σ_{t=1..n} FCF_t / (1 + r)^t  +  TV_n / (1 + r)^n

    Null semantics: None when fcf0, discountRate or terminalGrowth is
    None/non-finite, when growthRates is empty, when any growth rate is
    non-finite, or when discountRate ≤ terminalGrowth — the Gordon series
    diverges there, so the terminal value would be infinite or negative.
    """
    if (
        fcf0 is None
        or discount_rate is None
        or terminal_growth is None
        or not math.isfinite(fcf0)
        or not math.isfinite(discount_rate)
        or not math.isfinite(terminal_growth)
        or len(growth_rates) == 0
        or discount_rate <= terminal_growth
    ):
        return None
    cash_flows: list[float] = []
    fcf = fcf0
    for g in growth_rates:
        if not math.isfinite(g):
            return None
        fcf = fcf * (1 + g)
        cash_flows.append(fcf)
    pv_explicit = 0.0
    discount_factor = 1.0  # (1 + r)^t after t iterations
    for cf in cash_flows:
        discount_factor *= 1 + discount_rate
        pv_explicit += cf / discount_factor
    # cash_flows is non-empty (growth_rates was non-empty).
    last_fcf = cash_flows[-1]
    terminal_value = (
        (last_fcf * (1 + terminal_growth)) / (discount_rate - terminal_growth)
    )
    pv_terminal = terminal_value / discount_factor  # discount_factor is (1+r)^n now
    return DcfResult(
        enterprise_value=pv_explicit + pv_terminal,
        pv_explicit=pv_explicit,
        pv_terminal=pv_terminal,
        cash_flows=list(cash_flows),
    )


@dataclass
class ReverseDcfResult:
    """Result of :func:`reverse_dcf`.

    Per spec amendment A2, the solved rate is labeled **implied
    explicit-stage growth** — the constant near-term growth the business
    must deliver for today's EV to be fair. Never "implied growth" bare.
    """

    #: The constant explicit-period growth rate that prices the DCF at the
    #: current enterprise value. Clamped to the searched interval
    #: [-0.5, 1.0] when the value lies outside the model's range.
    implied_explicit_stage_growth: float
    #: True when |dcf(implied) − currentEV| / currentEV < 1e-6.
    converged: bool


#: Search interval for the implied growth rate (see :func:`reverse_dcf`).
REVERSE_DCF_MIN_GROWTH = -0.5
REVERSE_DCF_MAX_GROWTH = 1.0
#: Bisection iterations — the bracket shrinks by 2^100, far past float precision.
REVERSE_DCF_ITERATIONS = 100
#: Relative tolerance on enterprise value for convergence.
REVERSE_DCF_TOLERANCE = 1e-6


def reverse_dcf(
    current_ev: float | None,
    fcf0: float | None,
    discount_rate: float | None,
    terminal_growth: float | None,
    years: int,
) -> ReverseDcfResult | None:
    """Reverse DCF: the constant explicit-period growth rate g implied by the
    market's current enterprise value — the **implied explicit-stage growth**.

    Inverts :func:`dcf` by bisection (intermediate value theorem): with
    growthRates = [g, g, …, g] (years entries), EV(g) is continuous in g,
    so the equation dcf(g) = currentEV is solved by halving the bracket
    [−0.5, 1.0] 100 times. Handles both increasing (fcf0 > 0) and
    decreasing (fcf0 < 0) EV(g) orderings.

    When currentEV lies outside the model's range on [−0.5, 1.0] there is
    no in-interval root; the function returns the nearest bound with
    converged=False rather than inventing a growth rate outside the
    searched interval.

    Null semantics: None when currentEV is None/non-finite or ≤ 0, when
    years is not a positive integer, or when any dcf guard fails
    (fcf0 / discountRate / terminalGrowth missing, or r ≤ terminalGrowth).
    """
    if (
        current_ev is None
        or not math.isfinite(current_ev)
        or current_ev <= 0
        or not isinstance(years, int)
        or isinstance(years, bool)
        or years < 1
    ):
        return None

    def ev_at(g: float) -> float | None:
        result = dcf(fcf0, [g] * years, discount_rate, terminal_growth)
        return None if result is None else result.enterprise_value

    # Probe the bracket ends first: this also enforces dcf's own guards.
    ev_lo = ev_at(REVERSE_DCF_MIN_GROWTH)
    ev_hi = ev_at(REVERSE_DCF_MAX_GROWTH)
    if ev_lo is None or ev_hi is None:
        return None
    res_lo = ev_lo - current_ev
    res_hi = ev_hi - current_ev
    # currentEV outside the model's range on the interval: no in-bracket root.
    if res_lo > 0 and res_hi > 0:
        return ReverseDcfResult(
            implied_explicit_stage_growth=REVERSE_DCF_MIN_GROWTH, converged=False
        )
    if res_lo < 0 and res_hi < 0:
        return ReverseDcfResult(
            implied_explicit_stage_growth=REVERSE_DCF_MAX_GROWTH, converged=False
        )
    lo = REVERSE_DCF_MIN_GROWTH
    hi = REVERSE_DCF_MAX_GROWTH
    res_at_lo = res_lo
    for _ in range(REVERSE_DCF_ITERATIONS):
        mid = (lo + hi) / 2
        ev_mid = ev_at(mid)
        if ev_mid is None:
            return None  # unreachable: dcf is valid on the whole bracket
        res_mid = ev_mid - current_ev
        if res_mid == 0:
            lo = mid
            hi = mid
            break
        # Keep the half-bracket whose ends straddle zero.
        if (res_at_lo <= 0 and res_mid <= 0) or (res_at_lo >= 0 and res_mid >= 0):
            lo = mid
            res_at_lo = res_mid
        else:
            hi = mid
    implied = (lo + hi) / 2
    ev_implied = ev_at(implied)
    if ev_implied is None:
        return None  # unreachable, same as above
    converged = abs(ev_implied - current_ev) / current_ev < REVERSE_DCF_TOLERANCE
    return ReverseDcfResult(
        implied_explicit_stage_growth=implied, converged=converged
    )


def implied_perpetual_growth(
    enterprise_value: float | None,
    free_cash_flow: float | None,
    discount_rate: float | None,
) -> float | None:
    """Implied perpetual growth from a reverse DCF, solved algebraically.

    Constant-growth Gordon model on free cash flow:
      EV = FCF × (1 + g) / (r − g),   with r > g.
    Solve for g:
      EV×r − FCF = g × (EV + FCF)
      g = (EV×r − FCF) / (EV + FCF).

    Reads as: "what *perpetual* growth rate is the current enterprise value
    already pricing in, given this discount rate?" — the **implied
    perpetual growth** (spec amendment A2). This is the one-period Gordon
    inversion, distinct from :func:`reverse_dcf`'s explicit-stage bisection.

    Formula source: quant/src/lenses/damodaran.ts ``impliedGrowth``
    (relocated here with its corrected label; the TS lens itself is not
    ported). Null when any input is missing, r ≤ 0, or EV + FCF ≤ 0. An
    implied g ≥ r is economically impossible under the Gordon model
    (denominator r − g ≤ 0) — it means the price cannot be justified by
    any constant growth rate.
    """
    if (
        enterprise_value is None
        or free_cash_flow is None
        or discount_rate is None
    ):
        return None
    if discount_rate <= 0:
        return None
    denom = enterprise_value + free_cash_flow
    if denom <= 0:
        return None
    return (enterprise_value * discount_rate - free_cash_flow) / denom


def multiple_percentile(
    current: float | None, history: Series
) -> float | None:
    """Historical percentile of a current multiple (e.g. P/E, EV/EBITDA).

    Formula: 100 × |{ h ∈ history : h ≤ current }| / |history|,
    over the non-null, finite values of history.

    Null semantics: None when current is None/non-finite, or when history
    has no observable values to rank against.
    """
    if current is None or not math.isfinite(current):
        return None
    past = defined(history)
    if not past:
        return None
    at_or_below = sum(1 for v in past if v <= current)
    return (100 * at_or_below) / len(past)


@dataclass
class SensitivityGrid:
    """Result of :func:`sensitivity_grid`."""

    #: varyA.values, in order — the row axis.
    row_labels: list[float]
    #: varyB.values, in order — the column axis.
    col_labels: list[float]
    #: values[i][j] = model with varyA = rowLabels[i], varyB = colLabels[j].
    values: list[list[float | None]]


def sensitivity_grid(
    base: dict[str, float | None],
    vary_a: tuple[str, list[float]],
    vary_b: tuple[str, list[float]],
    model: Callable[[dict[str, float | None]], float | None],
) -> SensitivityGrid:
    """Two-dimensional sensitivity grid: evaluates model() over the Cartesian
    product varyA.values (rows) × varyB.values (columns), holding every
    other input at its base value.

    Null semantics: a cell is None wherever the model returns None for
    that input combination; the grid itself is always returned.
    """
    name_a, values_a = vary_a
    name_b, values_b = vary_b
    row_labels = list(values_a)
    col_labels = list(values_b)
    values: list[list[float | None]] = []
    for a in values_a:
        row: list[float | None] = []
        for b in values_b:
            inputs = dict(base)
            inputs[name_a] = a
            inputs[name_b] = b
            row.append(model(inputs))
        values.append(row)
    return SensitivityGrid(
        row_labels=row_labels, col_labels=col_labels, values=values
    )

# ---------------------------------------------------------------------------
# Wave 1 additions (2026-12-02): A3 fade schedules, A1 WACC build-up,
# A2 Monte Carlo DCF. Drafted with DeepSeek, reviewed and corrected by the
# build lane (path-exclusion ordering, growth floor, weight normalization).
# ---------------------------------------------------------------------------


def _is_finite(x: float | None) -> bool:
    """True when x is a real, finite number (bools excluded)."""
    if x is None or isinstance(x, bool):
        return False
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _is_pos_int(x: int | None) -> bool:
    """True when x is a positive int (bools excluded)."""
    return isinstance(x, int) and not isinstance(x, bool) and x > 0


def fade_growth_rates(
    start_growth: float | None,
    terminal_growth: float | None,
    years: int,
) -> list[float] | None:
    """Linear fade of a growth rate from start to terminal, with no cliff.

    Formula: g_t = start + (terminal − start) × t / years, for t = 1..years,
    so the final year's growth equals terminal_growth exactly and the path
    approaches the terminal rate smoothly instead of dropping to it in one
    step (master list A3).
    Source: standard two-stage DCF fade convention (Damodaran, *Investment
    Valuation*, ch. 12).

    Null semantics: None when either rate is None or non-finite, or when
    years is not a positive int (bools are not ints).
    """
    if not _is_finite(start_growth) or not _is_finite(terminal_growth):
        return None
    if not _is_pos_int(years):
        return None
    s = float(start_growth)  # type: ignore[arg-type]
    t = float(terminal_growth)  # type: ignore[arg-type]
    return [s + (t - s) * (i / years) for i in range(1, years + 1)]


@dataclass
class WaccBuildupResult:
    """Result of :func:`wacc_buildup`.

    On success every numeric field is set and ``missing`` is empty. On
    failure the dependent numeric fields are None and ``missing`` names
    every unavailable or offending input (camelCase series-style names).
    """

    #: The built-up WACC (chosen weights × component costs).
    wacc: float | None
    #: CAPM cost of equity on the relevered beta.
    cost_of_equity: float | None
    #: pretax cost of debt × (1 − tax rate).
    after_tax_cost_of_debt: float | None
    #: Hamada-unlevered beta at the current capital structure.
    unlevered_beta: float | None
    #: Beta relevered at the target (or current) structure.
    relevered_beta: float | None
    #: current market debt / current market equity.
    debt_equity_current: float | None
    #: The D/E the beta was relevered at.
    debt_equity_target: float | None
    #: Equity weight used in the WACC (normalized to sum to 1 with debt).
    equity_weight: float | None
    #: Debt weight used in the WACC.
    debt_weight: float | None
    #: "target" when both target weights were supplied, else "current_market".
    weights_basis: str
    #: Names of inputs that were missing or invalid.
    missing: list[str] = field(default_factory=list)


def wacc_buildup(
    levered_beta: float | None,
    risk_free_rate: float | None,
    equity_risk_premium: float | None,
    tax_rate: float | None,
    pretax_cost_of_debt: float | None,
    current_market_equity: float | None,
    current_market_debt: float | None,
    target_equity_weight: float | None = None,
    target_debt_weight: float | None = None,
) -> WaccBuildupResult:
    """WACC build-up from CAPM with a Hamada unlever/relever of beta (A1).

    Replaces a single opaque discount-rate slider with the full build-up:

      D/E_now      = D / E                       (current market structure)
      β_unlevered  = β_levered / (1 + (1 − t) × D/E_now)        (Hamada, 1972)
      D/E_target   = wD_t / wE_t when BOTH target weights are given,
                     else D/E_now (weights_basis records which was used)
      β_relevered  = β_unlevered × (1 + (1 − t) × D/E_target)
      re           = rf + β_relevered × ERP                     (CAPM)
      rd_after_tax = rd_pretax × (1 − t)
      WACC         = wE × re + wD × rd_after_tax

    Target weights are normalized to sum to 1 (60/40 and 0.6/0.4 are the
    same instruction); the normalized weights are what the result reports.
    When only one target weight is supplied the build-up cannot proceed:
    the dependent fields are None and the absent weight is named in
    ``missing`` — a half-specified target structure is never guessed.

    Sources: Hamada (1972), "The Effect of the Firm's Capital Structure on
    the Systematic Risk of Common Stocks", Journal of Finance; Sharpe
    (1964), Lintner (1965), Mossin (1966); Damodaran, *Investment
    Valuation* (build-up WACC).

    Null semantics: never returns None. Missing/invalid inputs null the
    dependent fields and are named in ``missing``: any required input
    None/non-finite; tax_rate outside [0, 1); current_market_equity ≤ 0;
    current_market_debt < 0; a target equity weight ≤ 0 or a target debt
    weight < 0 when given.
    """
    missing: list[str] = []

    def need(name: str, val: float | None) -> float | None:
        if not _is_finite(val):
            missing.append(name)
            return None
        return float(val)  # type: ignore[arg-type]

    beta = need("leveredBeta", levered_beta)
    rf = need("riskFreeRate", risk_free_rate)
    erp = need("equityRiskPremium", equity_risk_premium)
    rd = need("pretaxCostOfDebt", pretax_cost_of_debt)
    equity = need("currentMarketEquity", current_market_equity)
    debt = need("currentMarketDebt", current_market_debt)

    t: float | None = None
    if not _is_finite(tax_rate):
        missing.append("taxRate")
    else:
        t = float(tax_rate)  # type: ignore[arg-type]
        if t < 0.0 or t >= 1.0:
            missing.append("taxRate")
            t = None

    if equity is not None and equity <= 0.0:
        missing.append("currentMarketEquity")
        equity = None
    if debt is not None and debt < 0.0:
        missing.append("currentMarketDebt")
        debt = None

    use_target = target_equity_weight is not None or target_debt_weight is not None
    we_t: float | None = None
    wd_t: float | None = None
    if use_target:
        if not _is_finite(target_equity_weight):
            missing.append("targetEquityWeight")
        else:
            we_t = float(target_equity_weight)  # type: ignore[arg-type]
            if we_t <= 0.0:
                missing.append("targetEquityWeight")
                we_t = None
        if not _is_finite(target_debt_weight):
            missing.append("targetDebtWeight")
        else:
            wd_t = float(target_debt_weight)  # type: ignore[arg-type]
            if wd_t < 0.0:
                missing.append("targetDebtWeight")
                wd_t = None

    debt_equity_current: float | None = None
    if equity is not None and debt is not None:
        debt_equity_current = debt / equity

    unlevered_beta: float | None = None
    if beta is not None and t is not None and debt_equity_current is not None:
        denom = 1.0 + (1.0 - t) * debt_equity_current
        if denom != 0.0:
            unlevered_beta = beta / denom

    weights_basis = "target" if use_target else "current_market"

    debt_equity_target: float | None = None
    equity_weight: float | None = None
    debt_weight: float | None = None
    if use_target:
        if we_t is not None and wd_t is not None:
            debt_equity_target = wd_t / we_t
            total_w = we_t + wd_t
            if total_w > 0.0:
                equity_weight = we_t / total_w
                debt_weight = wd_t / total_w
    elif equity is not None and debt is not None and (equity + debt) > 0.0:
        debt_equity_target = debt_equity_current
        equity_weight = equity / (equity + debt)
        debt_weight = debt / (equity + debt)

    relevered_beta: float | None = None
    if unlevered_beta is not None and t is not None and debt_equity_target is not None:
        relevered_beta = unlevered_beta * (1.0 + (1.0 - t) * debt_equity_target)

    cost_of_equity: float | None = None
    if rf is not None and erp is not None and relevered_beta is not None:
        cost_of_equity = rf + relevered_beta * erp

    after_tax_cost_of_debt: float | None = None
    if rd is not None and t is not None:
        after_tax_cost_of_debt = rd * (1.0 - t)

    built_wacc: float | None = None
    if (
        equity_weight is not None
        and debt_weight is not None
        and cost_of_equity is not None
        and after_tax_cost_of_debt is not None
    ):
        built_wacc = equity_weight * cost_of_equity + debt_weight * after_tax_cost_of_debt

    return WaccBuildupResult(
        wacc=built_wacc,
        cost_of_equity=cost_of_equity,
        after_tax_cost_of_debt=after_tax_cost_of_debt,
        unlevered_beta=unlevered_beta,
        relevered_beta=relevered_beta,
        debt_equity_current=debt_equity_current,
        debt_equity_target=debt_equity_target,
        equity_weight=equity_weight,
        debt_weight=debt_weight,
        weights_basis=weights_basis,
        missing=missing,
    )


@dataclass
class MonteCarloDcfResult:
    """Result of :func:`monte_carlo_dcf`.

    Percentiles are None when the inputs were insufficient or every path
    was excluded; ``missing`` then names why ("allPathsExcluded" when no
    path survived the r > terminal_growth requirement).
    """

    #: 10th percentile of enterprise value across included paths.
    p10: float | None
    #: Median enterprise value.
    p50: float | None
    #: 90th percentile of enterprise value.
    p90: float | None
    #: Mean enterprise value across included paths.
    mean: float | None
    #: Sample standard deviation (N−1) of enterprise value.
    stdev: float | None
    #: Per-share percentiles of (EV − net_debt) / shares; None without shares.
    per_share_p10: float | None
    per_share_p50: float | None
    per_share_p90: float | None
    #: Paths requested.
    n_paths: int | None
    #: Paths that produced a value.
    n_included: int
    #: Paths excluded because the drawn r ≤ terminal growth.
    n_excluded: int
    #: Names of inputs that were missing or invalid.
    missing: list[str] = field(default_factory=list)


def _box_muller_z(rng: random.Random) -> float:
    """Standard normal draw via Box–Muller using only ``rng.random()``.

    ``random()`` is the one generator method CPython guarantees stable
    across versions for a given seed; ``gauss`` is not, so seeded Monte
    Carlo results reproduce byte-for-byte only through this construction.
    """
    u1 = rng.random()
    while u1 <= 0.0:
        u1 = rng.random()
    u2 = rng.random()
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def _linear_percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolated percentile of an already-sorted list.

    rank = (p/100) × (N−1); interpolate between the floor/ceil neighbours.
    """
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    rank = (p / 100.0) * (n - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return sorted_vals[lo]
    frac = rank - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


#: Floor on a drawn annual growth rate: revenue cannot fall more than
#: 99% in a year inside this model; deeper draws are clamped and the
#: clamp is part of the model's stated assumptions, never silent.
MONTE_CARLO_GROWTH_FLOOR = -0.99


def monte_carlo_dcf(
    revenue0: float | None,
    growth_mean: float | None,
    growth_sd: float | None,
    margin_mean: float | None,
    margin_sd: float | None,
    wacc_mean: float | None,
    wacc_sd: float | None,
    terminal_growth: float | None,
    years: int,
    n_paths: int,
    seed: int,
    net_debt: float | None = None,
    shares_outstanding: float | None = None,
) -> MonteCarloDcfResult:
    """Monte Carlo DCF: distributions on growth, margin and WACC (A2).

    Per path:
      r ~ Normal(wacc_mean, wacc_sd), drawn once per path.
      Expected growth fades linearly from growth_mean to terminal_growth
      (see :func:`fade_growth_rates`); each year g_t = fade_t + ε,
      ε ~ Normal(0, growth_sd), floored at −0.99 (revenue cannot fall
      more than 99% in a year).
      margin_t ~ Normal(margin_mean, margin_sd), drawn per year.
      Revenue_t = Revenue_{t−1} × (1 + g_t);  FCF_t = Revenue_t × margin_t.
      EV = Σ FCF_t / (1+r)^t + TV / (1+r)^years,
      TV = FCF_years × (1 + terminal_growth) / (r − terminal_growth).

    A path whose drawn r ≤ terminal_growth has no finite Gordon terminal
    value: it is EXCLUDED and counted in ``n_excluded`` — reported, never
    silently dropped. Per-share percentiles use (EV − net_debt) / shares
    with net_debt defaulting to 0 when not supplied.

    Sources: Monte Carlo DCF as in Damodaran, *Investment Valuation*,
    ch. 12, and Koller et al., *Valuation* (McKinsey). Percentiles by
    linear interpolation on the sorted path values.

    Determinism: ``random.Random(seed)`` and only its ``random()``
    method, with Box–Muller normal draws — identical seeds reproduce
    identical results across runs and Python versions.

    Null semantics: never returns None. Any required input None or
    non-finite, revenue0 ≤ 0, years or n_paths not a positive int, seed
    not an int, or a negative standard deviation nulls the numeric
    fields and names the offending input in ``missing``.
    """
    missing: list[str] = []

    def need(name: str, val: float | None) -> float | None:
        if not _is_finite(val):
            missing.append(name)
            return None
        return float(val)  # type: ignore[arg-type]

    rev0 = need("revenue0", revenue0)
    g_mean = need("growthMean", growth_mean)
    g_sd = need("growthSd", growth_sd)
    m_mean = need("marginMean", margin_mean)
    m_sd = need("marginSd", margin_sd)
    w_mean = need("waccMean", wacc_mean)
    w_sd = need("waccSd", wacc_sd)
    tg = need("terminalGrowth", terminal_growth)

    if rev0 is not None and rev0 <= 0.0:
        missing.append("revenue0")
        rev0 = None
    if not _is_pos_int(years):
        missing.append("years")
    if not _is_pos_int(n_paths):
        missing.append("nPaths")
    if not isinstance(seed, int) or isinstance(seed, bool):
        missing.append("seed")
    for nm, sd in (("growthSd", g_sd), ("marginSd", m_sd), ("waccSd", w_sd)):
        if sd is not None and sd < 0.0:
            missing.append(nm)

    nd: float | None = None
    if net_debt is not None:
        if not _is_finite(net_debt):
            missing.append("netDebt")
        else:
            nd = float(net_debt)

    shares: float | None = None
    if shares_outstanding is not None:
        if not _is_finite(shares_outstanding):
            missing.append("sharesOutstanding")
        else:
            shares = float(shares_outstanding)
            if shares <= 0.0:
                missing.append("sharesOutstanding")
                shares = None

    def _empty(n_inc: int = 0, n_exc: int = 0) -> MonteCarloDcfResult:
        return MonteCarloDcfResult(
            p10=None,
            p50=None,
            p90=None,
            mean=None,
            stdev=None,
            per_share_p10=None,
            per_share_p50=None,
            per_share_p90=None,
            n_paths=n_paths if _is_pos_int(n_paths) else None,
            n_included=n_inc,
            n_excluded=n_exc,
            missing=missing,
        )

    if missing:
        return _empty()

    assert rev0 is not None and g_mean is not None and g_sd is not None
    assert m_mean is not None and m_sd is not None
    assert w_mean is not None and w_sd is not None and tg is not None

    rng = random.Random(seed)
    fade = fade_growth_rates(g_mean, tg, years)
    assert fade is not None  # inputs were validated above

    values: list[float] = []
    n_excluded = 0

    for _ in range(n_paths):
        r = w_mean + w_sd * _box_muller_z(rng)
        if r <= tg:
            # No finite Gordon terminal value on this path — excluded
            # and counted before any further draws are consumed.
            n_excluded += 1
            continue
        revenue = rev0
        fcfs: list[float] = []
        for t_idx in range(years):
            g_t = fade[t_idx] + g_sd * _box_muller_z(rng)
            if g_t < MONTE_CARLO_GROWTH_FLOOR:
                g_t = MONTE_CARLO_GROWTH_FLOOR
            margin_t = m_mean + m_sd * _box_muller_z(rng)
            revenue = revenue * (1.0 + g_t)
            fcfs.append(revenue * margin_t)
        pv = 0.0
        for t_idx, fcf in enumerate(fcfs, start=1):
            pv += fcf / ((1.0 + r) ** t_idx)
        tv = fcfs[-1] * (1.0 + tg) / (r - tg)
        pv += tv / ((1.0 + r) ** years)
        values.append(pv)

    n_included = len(values)
    if n_included == 0:
        missing.append("allPathsExcluded")
        return _empty(n_inc=0, n_exc=n_excluded)

    values.sort()
    p10 = _linear_percentile(values, 10.0)
    p50 = _linear_percentile(values, 50.0)
    p90 = _linear_percentile(values, 90.0)
    mean_ev = sum(values) / n_included
    if n_included > 1:
        var = sum((v - mean_ev) ** 2 for v in values) / (n_included - 1)
        stdev = math.sqrt(var)
    else:
        stdev = 0.0

    ps_p10 = ps_p50 = ps_p90 = None
    if shares is not None:
        net_debt_val = nd if nd is not None else 0.0
        per_share = sorted((v - net_debt_val) / shares for v in values)
        ps_p10 = _linear_percentile(per_share, 10.0)
        ps_p50 = _linear_percentile(per_share, 50.0)
        ps_p90 = _linear_percentile(per_share, 90.0)

    return MonteCarloDcfResult(
        p10=p10,
        p50=p50,
        p90=p90,
        mean=mean_ev,
        stdev=stdev,
        per_share_p10=ps_p10,
        per_share_p50=ps_p50,
        per_share_p90=ps_p90,
        n_paths=n_paths,
        n_included=n_included,
        n_excluded=n_excluded,
        missing=missing,
    )


@dataclass
class DcfMidYearResult:
    #: Total PV under the mid-year timing rule.
    enterprise_value: float
    #: PV of the explicit-period flows.
    pv_explicit: float
    #: PV of the terminal value.
    pv_terminal: float
    #: Undiscounted projected flows, same values as dcf().
    cash_flows: list[float | None]
    #: The stub input used for the first-year timing.
    stub_fraction: float
    #: What plain dcf() returns on the same inputs.
    end_of_year_enterprise_value: float


def dcf_midyear(
    fcf0: float | None,
    growth_rates: list[float],
    discount_rate: float | None,
    terminal_growth: float | None,
    *,
    stub_fraction: float = 1.0,
) -> DcfMidYearResult | None:
    """Value projected FCFs with a mid-year discounting convention.

    Timing rule, reproducible by hand: let s = stub_fraction be the fraction of
    the first projection year remaining until the first cash flow. Project
    FCF_t = fcf0 * prod_{i=1..t} (1 + g_i) exactly as dcf() does. Flow t
    (1-based) is discounted at exponent e_t = (t - 1) + s - 0.5, floored at 0:
    PV_t = FCF_t / (1 + r) ** max(e_t, 0). The -0.5 assumes cash arrives mid
    period on average, so with s = 1.0 the exponents are 0.5, 1.5, 2.5, ...,
    the textbook mid-year convention. The floor binds only for t = 1 when
    s < 0.5; callers should prefer s in [0.5, 1.0]. The terminal value
    TV_n = FCF_n * (1 + g) / (r - g) is discounted at the same exponent as the
    last explicit flow, max((n - 1) + s - 0.5, 0). For r > 0 the mid-year
    enterprise value is >= the end-of-year value because receipts are assumed
    sooner on average. Returns None on invalid inputs.
    """
    if fcf0 is None or not math.isfinite(fcf0):
        return None
    if discount_rate is None or not math.isfinite(discount_rate):
        return None
    if terminal_growth is None or not math.isfinite(terminal_growth):
        return None
    if not growth_rates or any(not math.isfinite(g) for g in growth_rates):
        return None
    if discount_rate <= terminal_growth:
        return None
    if not math.isfinite(stub_fraction) or not 0.0 < stub_fraction <= 1.0:
        return None

    base = dcf(fcf0, growth_rates, discount_rate, terminal_growth)
    if base is None:
        return None

    r = discount_rate
    g = terminal_growth
    n = len(growth_rates)

    cash_flows: list[float | None] = []
    pv_explicit = 0.0
    flow = fcf0
    for t, growth in enumerate(growth_rates, start=1):
        flow *= 1.0 + growth
        cash_flows.append(flow)
        exponent = max((t - 1) + stub_fraction - 0.5, 0.0)
        pv_explicit += flow / (1.0 + r) ** exponent

    last_flow = cash_flows[-1]
    assert last_flow is not None
    terminal_value = last_flow * (1.0 + g) / (r - g)
    terminal_exponent = max((n - 1) + stub_fraction - 0.5, 0.0)
    pv_terminal = terminal_value / (1.0 + r) ** terminal_exponent

    return DcfMidYearResult(
        enterprise_value=pv_explicit + pv_terminal,
        pv_explicit=pv_explicit,
        pv_terminal=pv_terminal,
        cash_flows=cash_flows,
        stub_fraction=stub_fraction,
        end_of_year_enterprise_value=base.enterprise_value,
    )
