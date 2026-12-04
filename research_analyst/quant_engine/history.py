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
"""Long quarterly history support for the quant engine.

The engine's ``StatementSeries`` contract is period-agnostic. Cycle analysis
wants roughly ten years of quarterly periods (40 quarters). This module
assembles trailing-twelve-month (TTM) series from quarterly flow data and
reports coverage honestly: what is present and what is missing.

Null semantics
--------------
* No value is ever interpolated, extrapolated, or fabricated.
* A TTM value exists only when all four constituent quarters are present and
  finite; otherwise the TTM entry is ``None``.
* ``None`` in a source series means "unknown / not reported" and propagates as
  ``None`` in every derived series and in every coverage count.
* The first three TTM entries are always ``None`` because fewer than four
  quarters are available to sum.
* ``eps_diluted`` is summed as an approximation: share-count changes across
  quarters make the summed figure inexact. Treat it as indicative only.
"""
# Module: research_analyst/quant_engine/history.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

from .series import SERIES_KEYS, StatementSeries

# Flow (income statement / cash flow) series: summed over 4 quarters for TTM.
FLOW_KEYS: tuple[str, ...] = (
    "revenue",
    "gross_profit",
    "operating_income",
    "ebit",
    "net_income",
    # eps_diluted is summed as an approximation: share-count changes make it
    # inexact. It is included for convenience but should be treated with care.
    "eps_diluted",
    "sga_expense",
    "depreciation_amortization",
    "operating_cash_flow",
    "capital_expenditure",
    "free_cash_flow",
    "dividends_paid",
    "share_buybacks",
    "interest_expense",
    "tax_expense",
)

# Stock (balance sheet) series: taken at the quarter, never summed.
STOCK_KEYS: tuple[str, ...] = (
    "total_assets",
    "total_equity",
    "total_liabilities",
    "retained_earnings",
    "ppe_net",
    "accounts_payable",
    "total_debt",
    "cash",
    "current_assets",
    "current_liabilities",
    "inventory",
    "receivables",
    "shares_outstanding",
    "price",
)

# Every SERIES_KEYS entry must belong to exactly one of the two key sets.
assert set(FLOW_KEYS) | set(STOCK_KEYS) == set(SERIES_KEYS), (
    "FLOW_KEYS/STOCK_KEYS must cover exactly SERIES_KEYS"
)
assert not (set(FLOW_KEYS) & set(STOCK_KEYS)), (
    "FLOW_KEYS and STOCK_KEYS must be disjoint"
)


def _is_finite(value: float | None) -> bool:
    """Return True when ``value`` is a finite float (not None, not NaN/inf)."""
    return value is not None and math.isfinite(value)


def ttm_series(values: list[float | None]) -> list[float | None]:
    """Return the trailing-twelve-month series for a quarterly flow series.

    For each index ``i`` the result is the sum of ``values[i-3..i]`` when all
    four entries are present and finite, else ``None``. The output has the same
    length as the input. The first three entries are always ``None`` because
    fewer than four quarters are available.
    """
    out: list[float | None] = []
    for i in range(len(values)):
        if i < 3:
            out.append(None)
            continue
        window = values[i - 3 : i + 1]
        if all(_is_finite(v) for v in window):
            total = 0.0
            for v in window:
                assert v is not None  # narrowed by _is_finite above
                total += v
            out.append(total)
        else:
            out.append(None)
    return out


def ttm_statement_series(s: StatementSeries) -> StatementSeries:
    """Return a new StatementSeries with flow series converted to TTM.

    Ticker, currency, and periods are preserved. Every FLOW_KEYS series is
    replaced by its ``ttm_series``; every STOCK_KEYS series is copied unchanged.
    """
    out = StatementSeries(
        ticker=s.ticker,
        currency=s.currency,
        periods=list(s.periods),
    )
    for key in FLOW_KEYS:
        setattr(out, key, ttm_series(list(getattr(s, key))))
    for key in STOCK_KEYS:
        setattr(out, key, list(getattr(s, key)))
    return out


@dataclass
class HistoryCoverage:
    """Honest coverage report for a StatementSeries history."""

    n_periods: int
    span_years: float | None
    per_key_present: dict[str, int] = field(default_factory=dict)
    per_key_missing: dict[str, int] = field(default_factory=dict)
    fully_populated_periods: int = 0
    target_periods: int = 40
    meets_target: bool = False


def _parse_period_date(raw: str | None) -> date | None:
    """Parse an ISO date string; return None when missing or unparseable."""
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def history_coverage(
    s: StatementSeries,
    *,
    target_periods: int = 40,
) -> HistoryCoverage:
    """Compute coverage statistics for ``s``.

    ``target_periods`` defaults to 40 quarters (the ten-year quarterly target).
    """
    n_periods = len(s.periods)

    span_years: float | None = None
    if n_periods > 0:
        first = _parse_period_date(s.periods[0].period_end_date)
        last = _parse_period_date(s.periods[-1].period_end_date)
        if first is not None and last is not None:
            span_years = (last - first).days / 365.25

    per_key_present: dict[str, int] = {}
    per_key_missing: dict[str, int] = {}
    for key in SERIES_KEYS:
        series = list(getattr(s, key))
        present = 0
        for v in series:
            if _is_finite(v):
                present += 1
        per_key_present[key] = present
        per_key_missing[key] = n_periods - present

    def _at(key: str, i: int) -> float | None:
        values = list(getattr(s, key))
        return values[i] if 0 <= i < len(values) else None

    fully_populated_periods = 0
    for i in range(n_periods):
        if all(_is_finite(_at(key, i)) for key in SERIES_KEYS):
            fully_populated_periods += 1

    return HistoryCoverage(
        n_periods=n_periods,
        span_years=span_years,
        per_key_present=per_key_present,
        per_key_missing=per_key_missing,
        fully_populated_periods=fully_populated_periods,
        target_periods=target_periods,
        meets_target=n_periods >= target_periods,
    )
