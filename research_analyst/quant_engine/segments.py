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
"""Segment / sum-of-the-parts (SOTP) DCF valuation.

Purpose
-------
Value a company as the sum of its business segments. Each segment is run
through its own two-stage DCF (its own base free cash flow, explicit growth
path, discount rate, and terminal growth) using the package's ``dcf``
function, and the resulting enterprise values are aggregated into an SOTP
enterprise value, then bridged to equity value and per-share value.

Method
------
1. Each ``SegmentInput`` is valued independently via ``dcf``.
2. Segment enterprise values are summed ONLY when every segment valued
   successfully. A partial sum would misstate the whole, so the total is
   withheld (``None``) and the failed segments are named in ``incomplete``.
3. Equity value = enterprise value - net_debt + cash, computed only when the
   enterprise value is available and both bridge inputs are provided.
4. Per-share value = equity value / shares_outstanding, computed only when
   equity value is available and shares are a positive number.

Segment FCF figures must be on a consistent basis (e.g. after allocated
corporate costs). This function sums what it is given and does not audit
allocations.

Null semantics
--------------
Nulls in, nulls out. Any segment input that is ``None`` (or otherwise
invalid for the DCF, e.g. an empty growth path) marks that segment as failed
and is recorded in its ``missing`` list. If ``dcf`` returns ``None`` despite
all inputs being present (e.g. discount rate <= terminal growth), the segment
is marked failed with ``"dcf_guards"`` in ``missing``. Missing bridge inputs
(``net_debt``, ``cash``) yield a ``None`` equity value -- zero debt or zero
cash is never assumed. A missing or non-positive share count yields a
``None`` per-share value.
"""

# Module: research_analyst/quant_engine/segments.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .valuation import DcfResult, dcf


@dataclass
class SegmentInput:
    """Inputs for valuing a single business segment with a two-stage DCF."""

    name: str
    fcf0: float | None
    growth_rates: list[float]
    discount_rate: float | None
    terminal_growth: float | None


@dataclass
class SegmentValue:
    """Valuation outcome for a single segment.

    ``missing`` names the inputs that were ``None`` or invalid for this
    segment ("fcf0", "growth_rates", "discount_rate", "terminal_growth"),
    or "dcf_guards" when ``dcf`` returned ``None`` despite present inputs.
    It is empty when the segment valued successfully.
    """

    name: str
    result: DcfResult | None
    missing: list[str] = field(default_factory=list)


@dataclass
class SotpResult:
    """Aggregate sum-of-the-parts valuation outcome.

    ``enterprise_value`` is the sum of segment enterprise values, or ``None``
    when any segment failed to value (``incomplete`` names the failures).
    ``equity_value`` and ``per_share`` are ``None`` whenever their required
    upstream inputs are unavailable.
    """

    segments: list[SegmentValue]
    enterprise_value: float | None
    incomplete: list[str]
    equity_value: float | None
    per_share: float | None


def _segment_missing(seg: SegmentInput) -> list[str]:
    """Return the names of segment inputs that are None or invalid."""
    missing: list[str] = []
    if seg.fcf0 is None:
        missing.append("fcf0")
    if not seg.growth_rates:
        missing.append("growth_rates")
    if seg.discount_rate is None:
        missing.append("discount_rate")
    if seg.terminal_growth is None:
        missing.append("terminal_growth")
    return missing


def _value_segment(seg: SegmentInput) -> SegmentValue:
    """Value a single segment, recording any missing or invalid inputs."""
    missing = _segment_missing(seg)
    if missing:
        return SegmentValue(name=seg.name, result=None, missing=missing)

    result = dcf(
        fcf0=seg.fcf0,
        growth_rates=seg.growth_rates,
        discount_rate=seg.discount_rate,
        terminal_growth=seg.terminal_growth,
    )
    if result is None:
        return SegmentValue(name=seg.name, result=None, missing=["dcf_guards"])
    return SegmentValue(name=seg.name, result=result, missing=[])


def sum_of_the_parts(
    segments: list[SegmentInput],
    *,
    net_debt: float | None = None,
    cash: float | None = None,
    shares_outstanding: float | None = None,
) -> SotpResult:
    """Value a company as the sum of its segments.

    Each segment is valued with ``dcf``. The SOTP enterprise value is the sum
    of segment enterprise values only when every segment valued; otherwise it
    is ``None`` and ``incomplete`` names the failed segments. Equity value is
    ``enterprise_value - net_debt + cash`` only when all three are available.
    Per-share value is ``equity_value / shares_outstanding`` only when equity
    value is available and shares are positive.

    Segment FCF figures must be on a consistent basis (e.g. after allocated
    corporate costs); this function sums what it is given and does not audit
    allocations.
    """
    segment_values: list[SegmentValue] = []
    incomplete: list[str] = []

    for seg in segments:
        value = _value_segment(seg)
        segment_values.append(value)
        if value.result is None:
            incomplete.append(seg.name)

    enterprise_value: float | None = None
    if segments and not incomplete:
        total = 0.0
        for seg_value in segment_values:
            result = seg_value.result
            assert result is not None  # incomplete is empty, so all valued
            total += result.enterprise_value
        enterprise_value = total

    equity_value: float | None = None
    if (
        enterprise_value is not None
        and net_debt is not None
        and math.isfinite(net_debt)
        and cash is not None
        and math.isfinite(cash)
    ):
        equity_value = enterprise_value - net_debt + cash

    per_share: float | None = None
    if (
        equity_value is not None
        and shares_outstanding is not None
        and math.isfinite(shares_outstanding)
        and shares_outstanding > 0
    ):
        per_share = equity_value / shares_outstanding

    return SotpResult(
        segments=segment_values,
        enterprise_value=enterprise_value,
        incomplete=incomplete,
        equity_value=equity_value,
        per_share=per_share,
    )
