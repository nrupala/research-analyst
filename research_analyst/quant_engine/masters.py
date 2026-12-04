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

"""Named-master working tools (Wave 3: B1, B2, B3, B6).

Graham's statistical method as screens, Dalio's diversification and
debt-cycle mathematics, Buffett's owner-earnings / moat / equity-bond
tests, and the Schloss and Klarman lenses — all as pure functions over
statement series or plain inputs. A screen reports numbers and whether
published criteria are met; it never recommends an action. Missing
inputs propagate as None and are named, never fabricated.

Ported in part from quant/src/lenses/dalio.ts (diversification factor,
risk-parity weights, debt-cycle gauge — same formulae, same goldens).
"""
# Module: research_analyst/quant_engine/masters.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

from .guards import div, last_value
from .series import Series, StatementSeries
from .trends import series_cagr

#: Debt-cycle gauge reading (Dalio): which side of the template the
#: credit-vs-income race sits on. A label for a computed gap, not a forecast.
DebtCycleGauge = Literal["expansion", "contraction", "stable"]

#: Gap (in growth-rate points) beyond which the gauge leaves "stable".
_GAUGE_BAND = 0.05


# ---------------------------------------------------------------------------
# B2 — Dalio: holy-grail diversification, risk parity, debt cycle
# ---------------------------------------------------------------------------


def diversification_factor(n: int, rho: float | None) -> float | None:
    """Holy-grail diversification factor: (1 + (n - 1) * rho) / n.

    Under equal weights, equal volatilities and a common pairwise
    correlation ``rho``, portfolio variance equals this fraction of the
    average single-stream variance (Dalio, *Principles*). n = 1 gives 1
    (no diversification); as n grows the factor tends to ``rho`` — only the
    correlated component remains. Golden: (15, 0.30) -> 5.2/15 = 0.346667.

    Returns None when ``n < 1`` or ``rho`` is missing/non-finite.
    """
    if rho is None or not math.isfinite(rho) or not math.isfinite(n) or n < 1:
        return None
    return (1 + (n - 1) * rho) / n


def risk_parity_weights(vols: Series) -> list[float] | None:
    """Risk-parity (All-Weather style) weights: w_i = (1/s_i) / sum(1/s_j).

    Each stream contributes equally to portfolio variance under zero
    correlation. Golden: vols [0.20, 0.10] -> [1/3, 2/3]. Returns None when
    the list is empty or any volatility is missing, non-finite, or <= 0 —
    an unknown risk cannot be parity-weighted, so the whole vector is None.
    """
    if not vols:
        return None
    inv: list[float] = []
    for v in vols:
        if v is None or not math.isfinite(v) or v <= 0:
            return None
        inv.append(1.0 / v)
    total = sum(inv)
    if total <= 0:
        return None
    return [x / total for x in inv]


def debt_cycle_gauge(
    credit_growth: float | None, income_growth: float | None
) -> DebtCycleGauge | None:
    """Debt-cycle gauge from the credit-vs-income growth race.

    Heuristic (documented as such): "expansion" when credit growth exceeds
    income growth by more than 5pp, "contraction" when it trails by more
    than 5pp, else "stable". Goldens: (0.20, 0.10) -> expansion;
    (0.02, 0.10) -> contraction; (0.08, 0.10) -> stable. None when either
    growth rate is missing — the gauge never guesses.
    """
    if credit_growth is None or income_growth is None:
        return None
    if not math.isfinite(credit_growth) or not math.isfinite(income_growth):
        return None
    gap = credit_growth - income_growth
    if gap > _GAUGE_BAND:
        return "expansion"
    if gap < -_GAUGE_BAND:
        return "contraction"
    return "stable"


@dataclass
class DebtCycleTemplate:
    """Dalio debt-cycle template reading for one balance sheet."""

    #: Liabilities CAGR minus revenue CAGR over the window.
    leverage_gap: float | None
    #: Gauge label for the gap (see :func:`debt_cycle_gauge`).
    gauge: DebtCycleGauge | None
    #: Latest total liabilities / latest revenue (the leverage level).
    leverage_level: float | None
    #: Template stage: "early", "bubble", "top", "deleveraging", or None.
    stage: str | None
    #: Inputs that were missing, named — never silently zero.
    missing: list[str] = field(default_factory=list)


def debt_cycle_template(s: StatementSeries) -> DebtCycleTemplate:
    """Apply the debt-cycle template to a statement series.

    Stage is a documented heuristic over two computed quantities — the
    leverage gap (liabilities CAGR - revenue CAGR) and the leverage level
    (liabilities / revenue): gap > +5pp with level >= 1.0 reads "bubble",
    gap > +5pp below that level reads "early", gap < -5pp reads
    "deleveraging", a level >= 2.0 with a near-flat gap reads "top", and
    anything else with data reads "early". The stage names the template
    position; it is not a prediction of what happens next.
    """
    missing: list[str] = []
    liab_cagr = series_cagr(s.total_liabilities)
    rev_cagr = series_cagr(s.revenue)
    gap = None
    if liab_cagr is not None and rev_cagr is not None:
        gap = liab_cagr - rev_cagr
    else:
        missing.append("debt_cycle_gap (needs total_liabilities and revenue CAGRs)")
    gauge = debt_cycle_gauge(liab_cagr, rev_cagr)
    level = div(last_value(s.total_liabilities), last_value(s.revenue))
    if level is None:
        missing.append("leverage_level (needs latest total_liabilities and revenue)")
    stage: str | None = None
    if gap is not None and level is not None:
        if gap < -_GAUGE_BAND:
            stage = "deleveraging"
        elif gap > _GAUGE_BAND and level >= 1.0:
            stage = "bubble"
        elif gap > _GAUGE_BAND:
            stage = "early"
        elif level >= 2.0:
            stage = "top"
        else:
            stage = "early"
    return DebtCycleTemplate(
        leverage_gap=gap, gauge=gauge, leverage_level=level, stage=stage, missing=missing
    )


# ---------------------------------------------------------------------------
# B1 — Graham: the statistical method of Security Analysis as screens
# ---------------------------------------------------------------------------


def graham_number(eps: float | None, bvps: float | None) -> float | None:
    """Graham number: sqrt(22.5 * EPS * BVPS) — 15x earnings x 1.5x book.

    Golden: EPS 2, BVPS 10 -> sqrt(450) = 21.2132. None unless both inputs
    are present and positive (the formula is undefined off a loss-maker).
    """
    if eps is None or bvps is None or eps <= 0 or bvps <= 0:
        return None
    return math.sqrt(22.5 * eps * bvps)


def net_current_asset_value_per_share(
    current_assets: float | None,
    total_liabilities: float | None,
    shares: float | None,
) -> float | None:
    """Net-net working capital per share: (CA - ALL liabilities) / shares.

    Graham's net-net measure deducts every liability, not just current
    ones. Golden: (500 - 300) / 100 = 2.0. None on any missing input or
    non-positive share count.
    """
    if current_assets is None or total_liabilities is None or shares is None:
        return None
    if shares <= 0:
        return None
    return (current_assets - total_liabilities) / shares


@dataclass
class GrahamScreen:
    """Graham defensive-investor criteria, each reported — never a verdict."""

    #: price / EPS (criterion: <= 15).
    pe_ratio: float | None
    #: price / BVPS (criterion: <= 1.5).
    pb_ratio: float | None
    #: P/E x P/B (criterion: <= 22.5 — the two may trade off).
    pe_times_pb: float | None
    #: current assets / current liabilities (criterion: >= 2.0).
    current_ratio: float | None
    #: EPS positive in every supplied period (criterion: no deficits).
    eps_all_positive: bool | None
    #: Criteria met, as names; criteria that could not be tested are absent
    #: here and named in ``untested`` instead — never counted either way.
    criteria_met: list[str] = field(default_factory=list)
    #: Criteria not met, as names.
    criteria_failed: list[str] = field(default_factory=list)
    #: Criteria with missing inputs, named.
    untested: list[str] = field(default_factory=list)


def graham_screen(s: StatementSeries) -> GrahamScreen:
    """Run Graham's defensive criteria over the latest period.

    Reports each criterion's computed value and whether it meets Graham's
    published threshold. A screen reports numbers and criteria; it does
    not recommend any action.
    """
    price = last_value(s.price)
    eps = last_value(s.eps_diluted)
    shares = last_value(s.shares_outstanding)
    equity = last_value(s.total_equity)
    bvps = div(equity, shares)
    pe = div(price, eps) if eps is not None and eps > 0 else None
    pb = div(price, bvps)
    pe_pb = pe * pb if pe is not None and pb is not None else None
    crat = div(last_value(s.current_assets), last_value(s.current_liabilities))
    eps_pos: bool | None = None
    defined_eps = [e for e in s.eps_diluted if e is not None]
    if defined_eps:
        eps_pos = all(e > 0 for e in defined_eps)

    met: list[str] = []
    failed: list[str] = []
    untested: list[str] = []

    def _judge(name: str, ok: bool | None) -> None:
        if ok is None:
            untested.append(name)
        elif ok:
            met.append(name)
        else:
            failed.append(name)

    _judge("pe_at_or_below_15", None if pe is None else pe <= 15.0)
    _judge("pb_at_or_below_1_5", None if pb is None else pb <= 1.5)
    _judge("pe_times_pb_at_or_below_22_5", None if pe_pb is None else pe_pb <= 22.5)
    _judge("current_ratio_at_least_2", None if crat is None else crat >= 2.0)
    _judge("no_eps_deficits_in_window", eps_pos)
    return GrahamScreen(
        pe_ratio=pe,
        pb_ratio=pb,
        pe_times_pb=pe_pb,
        current_ratio=crat,
        eps_all_positive=eps_pos,
        criteria_met=met,
        criteria_failed=failed,
        untested=untested,
    )


# ---------------------------------------------------------------------------
# B3 — Buffett track: owner earnings, moat persistence, equity-bond
# ---------------------------------------------------------------------------


def owner_earnings(
    net_income: float | None,
    depreciation_amortization: float | None,
    capital_expenditure: float | None,
    working_capital_increase: float | None,
) -> float | None:
    """Buffett owner earnings: NI + D&A - maintenance capex - WC increase.

    (1986 Berkshire letter definition; capex here is the reported figure —
    the maintenance/growth split is not observable from filings and is not
    estimated.) Golden: 100 + 20 - 30 - 5 = 85. None when any input is
    missing.
    """
    if (
        net_income is None
        or depreciation_amortization is None
        or capital_expenditure is None
        or working_capital_increase is None
    ):
        return None
    return (
        net_income + depreciation_amortization - capital_expenditure
        - working_capital_increase
    )


@dataclass
class MoatCheck:
    """Moat persistence check: how durably returns exceed the hurdle."""

    #: Mean ROIC over usable periods.
    mean_roic: float | None
    #: Fraction of usable periods with ROIC above the hurdle rate.
    periods_above_hurdle: float | None
    #: Usable period count.
    n_periods: int
    #: "persistent" (>=80% above), "intermittent" (>=40%), else "absent";
    #: None when no usable periods. A durability label, not a forecast.
    reading: str | None


def moat_check(roic: Series, hurdle: float | None) -> MoatCheck:
    """Test ROIC persistence against a hurdle (the cost of capital).

    Buffett's moat test is durability: a business that earns above its
    cost of capital for most periods, over a long window, shows the
    persistence a moat claim needs. One good year proves nothing here.
    """
    usable = [v for v in roic if v is not None and math.isfinite(v)]
    if not usable or hurdle is None:
        return MoatCheck(mean_roic=None, periods_above_hurdle=None,
                         n_periods=len(usable), reading=None)
    frac = sum(1 for v in usable if v > hurdle) / len(usable)
    reading = "persistent" if frac >= 0.8 else "intermittent" if frac >= 0.4 else "absent"
    return MoatCheck(
        mean_roic=sum(usable) / len(usable),
        periods_above_hurdle=frac,
        n_periods=len(usable),
        reading=reading,
    )


def equity_bond_spread(
    eps: float | None, price: float | None, treasury_yield: float | None
) -> float | None:
    """Equity-bond thinking: earnings yield (EPS/price) minus Treasury yield.

    Buffett's framing treats a share as a bond whose coupon is the
    earnings yield. Golden: EPS 5, price 100, Treasury 4% -> 0.05 - 0.04 =
    +0.01. None on missing inputs, non-positive price, or negative EPS
    (a loss has no earnings yield).
    """
    ey = div(eps, price) if eps is not None and eps > 0 else None
    if ey is None or treasury_yield is None:
        return None
    return ey - treasury_yield


# ---------------------------------------------------------------------------
# B6 — Schloss (cigar-butt / low P/B) and Klarman (margin of safety)
# ---------------------------------------------------------------------------


@dataclass
class SchlossScreen:
    """Walter Schloss cigar-butt criteria, reported as computed values."""

    #: price / BVPS (Schloss bought typically below book).
    pb_ratio: float | None
    #: price / NCAV per share (below 1.0 = priced under net current assets).
    price_to_ncav: float | None
    #: total debt / total equity (Schloss required little or no debt).
    debt_to_equity: float | None
    criteria_met: list[str] = field(default_factory=list)
    criteria_failed: list[str] = field(default_factory=list)
    untested: list[str] = field(default_factory=list)


def schloss_screen(s: StatementSeries) -> SchlossScreen:
    """Schloss criteria: price below book, price vs NCAV, minimal debt.

    Thresholds are Schloss's published practice (price at or below book
    value; debt/equity at or below 1.0). Reported, never recommended.
    """
    price = last_value(s.price)
    shares = last_value(s.shares_outstanding)
    bvps = div(last_value(s.total_equity), shares)
    ncav = net_current_asset_value_per_share(
        last_value(s.current_assets), last_value(s.total_liabilities), shares
    )
    pb = div(price, bvps)
    p_ncav = div(price, ncav) if ncav is not None and ncav > 0 else None
    dte = div(last_value(s.total_debt), last_value(s.total_equity))
    met: list[str] = []
    failed: list[str] = []
    untested: list[str] = []

    def _judge(name: str, ok: bool | None) -> None:
        if ok is None:
            untested.append(name)
        elif ok:
            met.append(name)
        else:
            failed.append(name)

    _judge("price_at_or_below_book", None if pb is None else pb <= 1.0)
    _judge("price_below_ncav", None if p_ncav is None else p_ncav < 1.0)
    _judge("debt_to_equity_at_or_below_1", None if dte is None else dte <= 1.0)
    return SchlossScreen(
        pb_ratio=pb, price_to_ncav=p_ncav, debt_to_equity=dte,
        criteria_met=met, criteria_failed=failed, untested=untested,
    )


@dataclass
class KlarmanCheck:
    """Klarman margin-of-safety absolutism, as computed quantities."""

    #: (intrinsic - price) / intrinsic. None when either is unusable.
    margin_of_safety: float | None
    #: Whether the margin clears the required threshold.
    clears_threshold: bool | None
    #: price / NCAV per share for the distressed leg (None if NCAV <= 0).
    price_to_ncav: float | None


def klarman_check(
    price: float | None,
    intrinsic_value: float | None,
    ncav_per_share: float | None,
    required_margin: float = 1.0 / 3.0,
) -> KlarmanCheck:
    """Klarman's rule: a substrantial discount to a conservatively
    estimated value — by default a margin of safety of at least one third —
    or no interest at any narrative. The check reports the margin and
    whether it clears the stated threshold; the threshold is an explicit
    input, not a hidden constant of the code.
    """
    mos = None
    if price is not None and intrinsic_value is not None and intrinsic_value > 0:
        mos = (intrinsic_value - price) / intrinsic_value
    clears = None if mos is None else mos >= required_margin
    p_ncav = (
        div(price, ncav_per_share)
        if ncav_per_share is not None and ncav_per_share > 0
        else None
    )
    return KlarmanCheck(margin_of_safety=mos, clears_threshold=clears, price_to_ncav=p_ncav)


@dataclass
class BuffettTrack:
    """B3 worked-example track over one filer's statements.

    Applies the three Buffett tests to a real filing-shaped series (the
    Berkshire letters' own method, run on any filer's reported numbers):
    owner earnings for the latest period, moat persistence of returns on
    invested capital, and the equity-bond spread at the latest price.
    """

    #: Latest-period owner earnings (needs two periods for the WC change).
    owner_earnings_latest: float | None
    #: Moat persistence reading over the window.
    moat: MoatCheck
    #: Latest earnings-yield minus Treasury yield.
    equity_bond_spread_latest: float | None
    #: Missing inputs, named.
    missing: list[str] = field(default_factory=list)


def buffett_track(s: StatementSeries, treasury_yield: float | None) -> BuffettTrack:
    """Run the Buffett track over a statement series.

    Owner earnings uses the change in net working capital (current
    assets - current liabilities) between the last two periods as the
    working-capital term. ROIC for the moat check is net income /
    (total equity + total debt), period by period — a simplification of
    the invested-capital base, stated here rather than hidden.
    """
    missing: list[str] = []
    oe: float | None = None
    wc = [
        (ca - cl) if ca is not None and cl is not None else None
        for ca, cl in zip(s.current_assets, s.current_liabilities)
    ]
    wc_pairs = [(a, b) for a, b in zip(wc, wc[1:]) if a is not None and b is not None]
    if wc_pairs:
        wc_increase = wc_pairs[-1][1] - wc_pairs[-1][0]
        oe = owner_earnings(
            last_value(s.net_income),
            last_value(s.depreciation_amortization),
            last_value(s.capital_expenditure),
            wc_increase,
        )
    if oe is None:
        missing.append(
            "owner_earnings (needs net_income, depreciation_amortization, "
            "capital_expenditure and two periods of current assets/liabilities)"
        )
    roic: Series = []
    for ni, eq, debt in zip(s.net_income, s.total_equity, s.total_debt):
        base = (eq + debt) if eq is not None and debt is not None else None
        roic.append(ni / base if ni is not None and base else None)
    hurdle = treasury_yield + 0.05 if treasury_yield is not None else None
    moat = moat_check(roic, hurdle)
    if moat.reading is None:
        missing.append("moat_check (needs return series and a Treasury yield)")
    spread = equity_bond_spread(
        last_value(s.eps_diluted), last_value(s.price), treasury_yield
    )
    if spread is None:
        missing.append(
            "equity_bond_spread (needs eps_diluted > 0, latest close and treasury_yield)"
        )
    return BuffettTrack(
        owner_earnings_latest=oe, moat=moat,
        equity_bond_spread_latest=spread, missing=missing,
    )
