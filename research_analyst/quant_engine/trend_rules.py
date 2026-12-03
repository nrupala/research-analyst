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

"""Trend investing methods as testable rules (Wave 3: G1).

Time-series momentum, cross-sectional momentum, trend filters,
Weinstein stage analysis and Darvas/O'Neil breakout geometry — each
implemented as an explicit rule whose arithmetic is shown, plus a
hit-rate helper that COMPUTES the rate from supplied outcomes. No
rule output is a recommendation; a rule state describes what the rule
would have flagged on the data given, and the evidence base is stated
in the payload (momentum: Jegadeesh & Titman 1993 and Moskowitz, Ooi &
Pedersen 2012 are the canonical references; stage/breakout methods are
practitioner frameworks with thinner peer-reviewed support).
"""
# Module: research_analyst/quant_engine/trend_rules.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass

from .series import Series
from .technical import sma

#: Evidence note shipped with every trend payload.
EVIDENCE_BASE = (
    "Momentum has peer-reviewed support (Jegadeesh & Titman 1993; Moskowitz, "
    "Ooi & Pedersen 2012). Weinstein stages and Darvas/O'Neil breakouts are "
    "practitioner frameworks with thinner evidence. Rule states describe the "
    "data given; hit rates are computed from supplied outcomes, never asserted."
)


def time_series_momentum(prices: Series, lookback: int) -> float | None:
    """Time-series momentum: last / price[lookback periods ago] - 1.

    Uses the first and last usable points ``lookback`` apart at the end
    of the series. Golden: [..., 100, 105, 110] lookback 2 -> 110/100-1
    = +0.10. None when fewer than lookback+1 usable points exist.
    """
    usable = [v for v in prices if v is not None and math.isfinite(v)]
    if lookback < 1 or len(usable) < lookback + 1:
        return None
    base = usable[-1 - lookback]
    last = usable[-1]
    if base <= 0:
        return None
    return last / base - 1


def cross_sectional_momentum(
    returns_by_ticker: dict[str, float | None],
) -> list[tuple[str, float, int]]:
    """Rank tickers by past return, best first: [(ticker, return, rank)].

    Rank 1 is the highest return (the cross-sectional momentum ordering
    of Jegadeesh & Titman). Tickers with missing returns are excluded
    and the exclusion is the caller's to surface — a rank never invents
    a return. Golden: {A: 0.05, B: 0.20, C: -0.01} -> B rank 1, A rank 2,
    C rank 3.
    """
    usable = [(t, r) for t, r in returns_by_ticker.items() if r is not None
              and math.isfinite(r)]
    usable.sort(key=lambda x: x[1], reverse=True)
    return [(t, r, i + 1) for i, (t, r) in enumerate(usable)]


@dataclass
class TrendFilterState:
    """Price-vs-long-average trend filter state (descriptive)."""

    latest_price: float | None
    long_average: float | None
    #: (price - MA) / MA — how far the filter reads from its line.
    distance: float | None
    #: "above" / "below" / "at" the average; None without data.
    position: str | None


def trend_filter(prices: Series, window: int = 200) -> TrendFilterState:
    """Trend filter: latest price vs its long moving average.

    The classic filter (e.g. price above/below the 200-day average)
    reported as a state and a distance — not as an in/out instruction.
    """
    avgs = sma(prices, window)
    last_price = next((v for v in reversed(prices) if v is not None), None)
    last_avg = next((v for v in reversed(avgs) if v is not None), None)
    dist = None
    pos = None
    if last_price is not None and last_avg is not None and last_avg != 0:
        dist = (last_price - last_avg) / last_avg
        pos = "above" if dist > 0 else "below" if dist < 0 else "at"
    return TrendFilterState(
        latest_price=last_price, long_average=last_avg, distance=dist, position=pos
    )


def weinstein_stage(prices: Series, window: int = 30) -> int | None:
    """Weinstein stage (1-4) from price vs a long average and its slope.

    Documented simplification of Weinstein's method (the original uses a
    30-week average and volume judgment): MA slope over the last 5
    defined points is "flat" within +/-0.1% per point. Stage 2 = price
    above a rising MA; stage 4 = price below a falling MA; stage 3 =
    price below a flat/rising MA after strength; stage 1 = basing
    (flat MA with price at/above it, or price above a falling MA).
    Returns None without a full average.
    """
    avgs = sma(prices, window)
    defined = [(i, a) for i, a in enumerate(avgs) if a is not None]
    if len(defined) < 5:
        return None
    last_price = next((v for v in reversed(prices) if v is not None), None)
    if last_price is None:
        return None
    recent = [a for _, a in defined[-5:]]
    slope = (recent[-1] - recent[0]) / 4 / recent[0] if recent[0] else 0.0
    ma = recent[-1]
    flat = abs(slope) < 0.001
    above = last_price >= ma
    if not flat and slope > 0 and above:
        return 2
    if not flat and slope < 0 and not above:
        return 4
    if not above:
        return 3
    return 1


@dataclass
class BreakoutState:
    """Darvas-box / breakout geometry over a lookback window."""

    #: Highest price in the window before the latest point (the box top).
    box_top: float | None
    #: Lowest price in the window before the latest point (the box bottom).
    box_bottom: float | None
    latest_price: float | None
    #: Latest price strictly above the box top (an O'Neil-style breakout
    #: print on the data given — geometry, not a forecast).
    above_box: bool | None


def darvas_box(prices: Series, window: int = 20) -> BreakoutState:
    """Darvas box: the trading range of the prior ``window`` points, and
    whether the latest price prints above its top.
    """
    usable = [v for v in prices if v is not None and math.isfinite(v)]
    if window < 2 or len(usable) < window + 1:
        return BreakoutState(box_top=None, box_bottom=None,
                             latest_price=usable[-1] if usable else None,
                             above_box=None)
    prior = usable[-1 - window: -1]
    latest = usable[-1]
    top, bottom = max(prior), min(prior)
    return BreakoutState(
        box_top=top, box_bottom=bottom, latest_price=latest, above_box=latest > top
    )


@dataclass
class HitRate:
    """A computed hit rate: hits / trials, with the count beside it."""

    hits: int
    trials: int
    #: hits / trials; None when trials == 0.
    rate: float | None


def hit_rate(outcomes: list[bool]) -> HitRate:
    """Hit rate computed from supplied boolean outcomes.

    Golden: [True, True, False, True] -> 3/4 = 0.75. The rate is only
    ever this fraction of the outcomes actually supplied — the function
    exists so no payload ever carries an asserted rate.
    """
    trials = len(outcomes)
    hits = sum(1 for o in outcomes if o)
    return HitRate(hits=hits, trials=trials, rate=(hits / trials) if trials else None)
