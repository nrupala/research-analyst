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
"""Point-in-time backtesting for the financial quant engine.

This module answers a descriptive question: "what would this framework have
shown N fiscal periods ago, and what happened in the periods that followed?"

The series is truncated at an as-of index so that every as-of figure is
computed only from periods at or before that index (no look-ahead). The
framework's standard screens are then run on the truncated series, and the
realized outcomes over the following periods of the full series are reported
next to them.

Null semantics:
- A snapshot figure is ``None`` when its inputs are unavailable or
  non-computable; the reason is recorded in ``BacktestResult.missing``.
- A realized growth figure is ``None`` when either endpoint is missing, or
  when the as-of base value is non-positive (growth from a non-positive base
  is not meaningful). ``revenue_growth_realized`` additionally returns
  ``None`` when the as-of revenue is exactly zero.
- ``backtest_as_of`` returns ``None`` when there is no forward window (the
  as-of index is out of range or is the last index).

This module is research/education only. It reports what the framework showed
at a point in time and what happened next, side by side, descriptively.
"""

# Module: research_analyst/quant_engine/backtest.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass

from .forensics import altman_z, beneish_m, cash_conversion, sloan_accruals
from .guards import last_value
from .series import SERIES_KEYS, StatementSeries
from .trends import series_cagr


def truncate_series(s: StatementSeries, end_index: int) -> StatementSeries:
    """Return a new series truncated to periods ``[:end_index + 1]``.

    Every numeric series key is sliced the same way. ``end_index`` out of
    range is a programmer error and raises ``ValueError`` (it is not a data
    gap).
    """
    n = len(s.periods)
    if end_index < 0 or end_index >= n:
        raise ValueError(
            f"end_index {end_index} out of range for series with {n} periods"
        )
    truncated = StatementSeries(
        ticker=s.ticker,
        currency=s.currency,
        periods=list(s.periods[: end_index + 1]),
    )
    for key in SERIES_KEYS:
        values = getattr(s, key)
        setattr(truncated, key, list(values[: end_index + 1]))
    return truncated


@dataclass
class BacktestSnapshot:
    """The as-of view of the framework, computed from truncated data only."""

    as_of_period: str
    as_of_index: int
    revenue_cagr_to_date: float | None
    altman_z: float | None
    altman_zone: str | None
    beneish_m: float | None
    beneish_flag: bool | None
    sloan_accruals: float | None
    cash_conversion: float | None
    price: float | None


@dataclass
class RealizedOutcome:
    """What happened over the periods following the as-of index."""

    periods_forward: int
    revenue_growth_realized: float | None
    fcf_growth_realized: float | None
    price_change: float | None
    net_income_growth_realized: float | None


@dataclass
class BacktestResult:
    """A snapshot paired with its realized outcome and missing-input notes."""

    snapshot: BacktestSnapshot
    outcome: RealizedOutcome
    missing: list[str]


def _growth_ratio(
    base: float | None, final: float | None, *, require_positive_base: bool
) -> float | None:
    """Return ``final / base - 1`` or ``None`` when not meaningful."""
    if base is None or final is None:
        return None
    if require_positive_base:
        if base <= 0:
            return None
    else:
        if base == 0:
            return None
    return final / base - 1.0


def _last_at(values: list[float | None], index: int) -> float | None:
    """Return the value at ``index`` when present and finite, else ``None``."""
    if index < 0 or index >= len(values):
        return None
    value = values[index]
    if value is None or not math.isfinite(value):
        return None
    return value


def _snapshot(s: StatementSeries, as_of_index: int) -> tuple[BacktestSnapshot, list[str]]:
    """Compute the as-of snapshot on the truncated series and collect missing."""
    missing: list[str] = []
    last_index = len(s.periods) - 1

    revenue_cagr = series_cagr(s.revenue)
    if revenue_cagr is None:
        missing.append("revenue_cagr")

    altman = altman_z(s, last_index)
    altman_value = altman.z
    altman_zone = altman.zone
    if altman_value is None:
        missing.append("altman_z")
    for name in altman.missing:
        missing.append(f"altman_z: {name}")

    beneish = beneish_m(s, last_index)
    beneish_value = beneish.m
    beneish_flag = beneish.flag
    if beneish_value is None:
        missing.append("beneish_m")
    for name in beneish.missing:
        missing.append(f"beneish_m: {name}")

    # Sloan accruals and cash conversion use the as-of period's own
    # values (index-exact): mixing last-known values from different
    # periods would quietly compare different fiscal periods.
    net_income = _last_at(s.net_income, last_index)
    operating_cash_flow = _last_at(s.operating_cash_flow, last_index)
    total_assets = _last_at(s.total_assets, last_index)

    sloan_value = sloan_accruals(net_income, operating_cash_flow, total_assets)
    if sloan_value is None:
        missing.append("sloan_accruals")

    cash_conv_value = cash_conversion(operating_cash_flow, net_income)
    if cash_conv_value is None:
        missing.append("cash_conversion")

    price = last_value(s.price)
    if price is None:
        missing.append("price")

    snapshot = BacktestSnapshot(
        as_of_period=s.periods[as_of_index].period,
        as_of_index=as_of_index,
        revenue_cagr_to_date=revenue_cagr,
        altman_z=altman_value,
        altman_zone=altman_zone,
        beneish_m=beneish_value,
        beneish_flag=beneish_flag,
        sloan_accruals=sloan_value,
        cash_conversion=cash_conv_value,
        price=price,
    )
    return snapshot, missing


def _outcome(full: StatementSeries, as_of_index: int) -> RealizedOutcome:
    """Compute realized outcomes from ``as_of_index`` to the final index."""
    final_index = len(full.periods) - 1
    periods_forward = final_index - as_of_index

    revenue_base = _last_at(full.revenue, as_of_index)
    revenue_final = _last_at(full.revenue, final_index)
    revenue_growth = _growth_ratio(
        revenue_base, revenue_final, require_positive_base=False
    )

    fcf_base = _last_at(full.free_cash_flow, as_of_index)
    fcf_final = _last_at(full.free_cash_flow, final_index)
    fcf_growth = _growth_ratio(fcf_base, fcf_final, require_positive_base=True)

    price_base = _last_at(full.price, as_of_index)
    price_final = _last_at(full.price, final_index)
    price_change = _growth_ratio(price_base, price_final, require_positive_base=False)

    ni_base = _last_at(full.net_income, as_of_index)
    ni_final = _last_at(full.net_income, final_index)
    ni_growth = _growth_ratio(ni_base, ni_final, require_positive_base=True)

    return RealizedOutcome(
        periods_forward=periods_forward,
        revenue_growth_realized=revenue_growth,
        fcf_growth_realized=fcf_growth,
        price_change=price_change,
        net_income_growth_realized=ni_growth,
    )


def backtest_as_of(s: StatementSeries, as_of_index: int) -> BacktestResult | None:
    """Backtest the framework as of ``as_of_index``.

    Returns ``None`` when ``as_of_index`` is out of range or is the last
    index (there is no forward window to realize against). Otherwise the
    series is truncated at ``as_of_index``, the snapshot is computed on the
    truncated series, and realized outcomes are computed from the full
    series.
    """
    n = len(s.periods)
    if as_of_index < 0 or as_of_index >= n:
        return None
    if as_of_index == n - 1:
        return None

    truncated = truncate_series(s, as_of_index)
    snapshot, missing = _snapshot(truncated, as_of_index)
    outcome = _outcome(s, as_of_index)
    return BacktestResult(snapshot=snapshot, outcome=outcome, missing=missing)
