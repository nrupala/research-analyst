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
"""Peer ranking and relative valuation panel utilities.

Purpose
-------
This module provides research-grade, descriptive tools for comparing a set
of peers on capital-return and valuation multiples. It implements a
Greenblatt-style "Magic Formula" ranking (ROIC and earnings yield) and a
relative valuation panel that positions each peer's multiples against the
peer set.

Formulas
--------
Greenblatt ROIC::

    roic = ebit / (total_equity + total_debt - cash)

Earnings yield (enterprise-value based)::

    earnings_yield = ebit / (price * shares + total_debt - cash)

Magic Formula ranking:
    Each peer is ranked by ROIC descending and by earnings yield
    descending using *competition ranking*: rank = 1 + number of peers
    STRICTLY better. Ties share a rank. A missing (None) factor is treated
    as worse than every non-None value. The composite score is the sum of
    the two ranks; lower is better. Ties on composite are broken by peer
    id ascending for determinism.

Percentile positions:
    Each multiple is positioned within the peer set (including the
    company itself) via ``multiple_percentile(current, history)`` where
    ``history`` is that multiple across all peers in the panel.

Sources
-------
- Joel Greenblatt, "The Little Book That Beats the Market" (2005), for
  the ROIC / earnings-yield ranking concept. The ROIC and earnings-yield
  definitions here are research variants, not exact reproductions.
- Standard enterprise-value and invested-capital accounting identities.

Null semantics
--------------
Nulls in, nulls out. Any missing or non-finite input produces ``None``;
no exceptions are raised and no numbers are fabricated. A ``None`` factor
is ranked as worse than every non-None value. Medians ignore ``None`` and
return ``None`` when no defined values exist.

Research and education only. Nothing here is investment advice and no
buy/sell/hold language is implied or intended.
"""

# Module: research_analyst/quant_engine/peers.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass

from .valuation import multiple_percentile


@dataclass
class PeerDatum:
    """A single peer's fundamentals and (optional) valuation multiples."""

    id: str
    roic: float | None
    earnings_yield: float | None
    pe: float | None = None
    ev_ebitda: float | None = None
    ev_sales: float | None = None
    price_to_book: float | None = None
    dividend_yield: float | None = None


@dataclass
class PeerRank:
    """Competition-ranked position of a peer under the Magic Formula scheme."""

    id: str
    roic_rank: int
    ey_rank: int
    composite: int
    order: int


def _is_finite(value: float | None) -> bool:
    """Return True only when value is a finite float."""
    return value is not None and isinstance(value, (int, float)) and math.isfinite(value)


def _competition_rank(
    values: list[tuple[str, float | None]],
) -> dict[str, int]:
    """Competition rank by value descending; None ranks worse than all.

    rank = 1 + number of peers STRICTLY better. Ties share a rank.
    A None value is treated as worse than every non-None value.
    """
    defined = [v for _, v in values if v is not None and math.isfinite(v)]
    ranks: dict[str, int] = {}
    for peer_id, value in values:
        if value is None or not math.isfinite(value):
            # Worse than every non-None value.
            ranks[peer_id] = len(defined) + 1
        else:
            better = sum(1 for d in defined if d > value)
            ranks[peer_id] = better + 1
    return ranks


def rank_peers(peers: list[PeerDatum]) -> list[PeerRank]:
    """Rank peers via Greenblatt-style ROIC and earnings-yield ranks.

    Returns one ``PeerRank`` per peer in final order (composite ascending,
    ties broken by id ascending). Empty input returns ``[]``.
    """
    if not peers:
        return []

    roic_pairs = [(p.id, p.roic) for p in peers]
    ey_pairs = [(p.id, p.earnings_yield) for p in peers]

    roic_ranks = _competition_rank(roic_pairs)
    ey_ranks = _competition_rank(ey_pairs)

    rows: list[PeerRank] = []
    for peer in peers:
        rr = roic_ranks[peer.id]
        er = ey_ranks[peer.id]
        rows.append(
            PeerRank(
                id=peer.id,
                roic_rank=rr,
                ey_rank=er,
                composite=rr + er,
                order=0,
            )
        )

    rows.sort(key=lambda r: (r.composite, r.id))
    for index, row in enumerate(rows, start=1):
        row.order = index
    return rows


def greenblatt_roic(
    ebit: float | None,
    total_equity: float | None,
    total_debt: float | None,
    cash: float | None,
) -> float | None:
    """Return ebit / (total_equity + total_debt - cash), or None.

    Returns None when any input is missing/non-finite or invested capital
    is zero.
    """
    if not (
        _is_finite(ebit)
        and _is_finite(total_equity)
        and _is_finite(total_debt)
        and _is_finite(cash)
    ):
        return None
    assert ebit is not None
    assert total_equity is not None
    assert total_debt is not None
    assert cash is not None
    invested_capital = total_equity + total_debt - cash
    if invested_capital == 0:
        return None
    return ebit / invested_capital


def earnings_yield(
    ebit: float | None,
    price: float | None,
    shares: float | None,
    total_debt: float | None,
    cash: float | None,
) -> float | None:
    """Return ebit / (price*shares + total_debt - cash), or None.

    Returns None when any input is missing/non-finite or enterprise value
    is zero.
    """
    if not (
        _is_finite(ebit)
        and _is_finite(price)
        and _is_finite(shares)
        and _is_finite(total_debt)
        and _is_finite(cash)
    ):
        return None
    assert ebit is not None
    assert price is not None
    assert shares is not None
    assert total_debt is not None
    assert cash is not None
    enterprise_value = price * shares + total_debt - cash
    if enterprise_value == 0:
        return None
    return ebit / enterprise_value


@dataclass
class MultiplePanelRow:
    """A peer's multiples with descriptive percentile positions in the panel."""

    id: str
    pe: float | None
    ev_ebitda: float | None
    ev_sales: float | None
    price_to_book: float | None
    dividend_yield: float | None
    pe_percentile: float | None
    ev_ebitda_percentile: float | None
    ev_sales_percentile: float | None
    price_to_book_percentile: float | None
    dividend_yield_percentile: float | None


@dataclass
class RelativeValuationPanel:
    """A relative valuation panel over a peer set.

    Percentiles are descriptive positions within this peer set only; they
    are not a valuation verdict.
    """

    rows: list[MultiplePanelRow]
    peer_median_pe: float | None
    peer_median_ev_ebitda: float | None
    peer_median_ev_sales: float | None
    peer_median_price_to_book: float | None
    peer_median_dividend_yield: float | None
    ranks: list[PeerRank]


def _median_of(values: list[float | None]) -> float | None:
    """Median over finite values; None when no defined values exist."""
    defined = [v for v in values if v is not None and math.isfinite(v)]
    if not defined:
        return None
    return statistics.median(defined)


def _percentile(current: float | None, history: list[float | None]) -> float | None:
    """Percentile of current within history, or None on missing data."""
    if current is None or not math.isfinite(current):
        return None
    clean_history: list[float | None] = [
        v for v in history if v is not None and math.isfinite(v)
    ]
    if not clean_history:
        return None
    return multiple_percentile(current, clean_history)


def relative_valuation_panel(peers: list[PeerDatum]) -> RelativeValuationPanel:
    """Build a relative valuation panel over the given peers.

    Each multiple percentile is descriptive position within this peer set
    only (including the company itself) -- it is not a valuation verdict.
    Medians are computed over non-None values of all rows passed in.
    """
    pe_history = [p.pe for p in peers]
    ev_ebitda_history = [p.ev_ebitda for p in peers]
    ev_sales_history = [p.ev_sales for p in peers]
    price_to_book_history = [p.price_to_book for p in peers]
    dividend_yield_history = [p.dividend_yield for p in peers]

    rows: list[MultiplePanelRow] = []
    for peer in peers:
        rows.append(
            MultiplePanelRow(
                id=peer.id,
                pe=peer.pe,
                ev_ebitda=peer.ev_ebitda,
                ev_sales=peer.ev_sales,
                price_to_book=peer.price_to_book,
                dividend_yield=peer.dividend_yield,
                pe_percentile=_percentile(peer.pe, pe_history),
                ev_ebitda_percentile=_percentile(peer.ev_ebitda, ev_ebitda_history),
                ev_sales_percentile=_percentile(peer.ev_sales, ev_sales_history),
                price_to_book_percentile=_percentile(
                    peer.price_to_book, price_to_book_history
                ),
                dividend_yield_percentile=_percentile(
                    peer.dividend_yield, dividend_yield_history
                ),
            )
        )

    return RelativeValuationPanel(
        rows=rows,
        peer_median_pe=_median_of(pe_history),
        peer_median_ev_ebitda=_median_of(ev_ebitda_history),
        peer_median_ev_sales=_median_of(ev_sales_history),
        peer_median_price_to_book=_median_of(price_to_book_history),
        peer_median_dividend_yield=_median_of(dividend_yield_history),
        ranks=rank_peers(peers),
    )
