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

"""Famous quant methods for the common person (Wave 3: B4).

The dependency-ordered curriculum: fourteen methods, each with what
the reader must know first (its literacy requirements) and the engine
function that computes it in this codebase. The list IS the TWF blog
topic queue (docs/QUANT-WAVE3.md ships the same order for the blog);
the order is a teaching order — no method appears before the methods
it depends on. Two entries depend on Wave 1 (PR #151, unmerged):
Monte Carlo DCF and mean reversion are named with that dependency
rather than silently assumed present on main.
"""
# Module: research_analyst/quant_engine/curriculum.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MethodEntry:
    """One curriculum method, in dependency order."""

    #: Stable slug.
    slug: str
    #: Reader-facing name.
    name: str
    #: Slugs that must be understood first (all earlier in the list).
    depends_on: tuple[str, ...]
    #: What the reader must know first, in plain terms.
    literacy_requirements: tuple[str, ...]
    #: Engine function (module.function) that computes it here, or a
    #: named dependency when it lives on an unmerged branch.
    engine_ref: str
    #: One-line statement of what the method does — arithmetic, not lore.
    summary: str


#: The dependency-ordered curriculum (B4). Order is load-bearing:
#: validation in the test suite asserts every dependency appears earlier.
METHODS: tuple[MethodEntry, ...] = (
    MethodEntry(
        slug="expected-value",
        name="Expected value",
        depends_on=(),
        literacy_requirements=("probabilities sum to 1", "weighted averages"),
        engine_ref="quant_engine.expected.expected_value",
        summary="Probability-weight the outcomes; the weights must sum to 1.",
    ),
    MethodEntry(
        slug="base-rates",
        name="Base rates",
        depends_on=("expected-value",),
        literacy_requirements=("expected value", "counting a reference class"),
        engine_ref="quant_engine.trend_rules.hit_rate",
        summary="Start from how often the thing usually happens, computed "
        "from counted outcomes — never from a story.",
    ),
    MethodEntry(
        slug="multiples",
        name="Multiples",
        depends_on=(),
        literacy_requirements=("division", "what EPS and EBITDA mean"),
        engine_ref="quant_engine.valuation.multiple_percentile",
        summary="Price divided by a per-share fundamental; comparable only "
        "across genuinely comparable companies.",
    ),
    MethodEntry(
        slug="dupont",
        name="DuPont decomposition",
        depends_on=("multiples",),
        literacy_requirements=("the three financial statements", "ratios"),
        engine_ref="quant_engine.dupont.dupont_series",
        summary="ROE = margin x turnover x leverage — which lever moved "
        "is the whole question.",
    ),
    MethodEntry(
        slug="accruals",
        name="Accruals (Sloan)",
        depends_on=("dupont",),
        literacy_requirements=("cash flow vs profit", "balance-sheet basics"),
        engine_ref="quant_engine.forensics.sloan_accruals",
        summary="(Net income - operating cash flow) / assets: profit the "
        "cash did not confirm.",
    ),
    MethodEntry(
        slug="capm",
        name="CAPM",
        depends_on=("expected-value",),
        literacy_requirements=("expected value", "what a risk-free rate is",
                               "volatility as a risk proxy"),
        engine_ref="quant_engine.valuation.capm_cost_of_equity",
        summary="Required return = risk-free + beta x equity risk premium.",
    ),
    MethodEntry(
        slug="dcf",
        name="Discounted cash flow",
        depends_on=("capm",),
        literacy_requirements=("CAPM / discount rates", "present value",
                               "free cash flow"),
        engine_ref="quant_engine.valuation.dcf",
        summary="Value = future free cash flow discounted at the required "
        "return; every input is an assumption to state.",
    ),
    MethodEntry(
        slug="reverse-dcf",
        name="Reverse DCF",
        depends_on=("dcf",),
        literacy_requirements=("DCF", "solving for an unknown"),
        engine_ref="quant_engine.valuation.reverse_dcf",
        summary="Run the DCF backwards: what growth does today's price "
        "already assume?",
    ),
    MethodEntry(
        slug="margin-of-safety",
        name="Margin of safety",
        depends_on=("dcf",),
        literacy_requirements=("DCF", "the idea that estimates are wrong"),
        engine_ref="quant_engine.expected.margin_of_safety",
        summary="(Estimated value - price) / estimated value: the discount "
        "that absorbs your own error.",
    ),
    MethodEntry(
        slug="monte-carlo-dcf",
        name="Monte Carlo DCF",
        depends_on=("dcf", "expected-value"),
        literacy_requirements=("DCF", "distributions, not point estimates"),
        engine_ref="DEPENDENCY: Wave 1 PR #151 monte_carlo_dcf (unmerged)",
        summary="DCF over sampled input distributions; read P10/P50/P90, "
        "not a single number.",
    ),
    MethodEntry(
        slug="diversification-math",
        name="Diversification math (Dalio holy grail)",
        depends_on=("expected-value",),
        literacy_requirements=("variance and correlation, intuitively",
                               "expected value"),
        engine_ref="quant_engine.masters.diversification_factor",
        summary="Portfolio variance factor (1 + (n-1)rho)/n: uncorrelated "
        "streams cut risk without cutting return.",
    ),
    MethodEntry(
        slug="kelly-criterion",
        name="Kelly criterion",
        depends_on=("expected-value",),
        literacy_requirements=("expected value", "logarithms, intuitively",
                               "odds and payout ratios"),
        engine_ref="quant_engine.curriculum.kelly_fraction",
        summary="Bet size f = p - (1-p)/b that maximises long-run growth — "
        "and why full Kelly is too violent for most people.",
    ),
    MethodEntry(
        slug="mean-reversion",
        name="Mean reversion",
        depends_on=("multiples",),
        literacy_requirements=("averages over a full cycle", "multiples"),
        engine_ref="DEPENDENCY: Wave 1 PR #151 mean_reversion (unmerged)",
        summary="Margins and multiples drift back toward their long-run "
        "medians; the fade is the forecast.",
    ),
    MethodEntry(
        slug="magic-formula",
        name="Magic Formula (Greenblatt)",
        depends_on=("multiples", "accruals"),
        literacy_requirements=("earnings yield", "return on capital",
                               "ranking, not picking"),
        engine_ref="engines.lenses.greenblatt (lens) + quant_engine "
        "ranking in reports",
        summary="Rank all companies by earnings yield and return on "
        "capital; the method holds the combined-rank leaders as a "
        "basket, rebalanced mechanically.",
    ),
)


def kelly_fraction(win_probability: float | None, payout_ratio: float | None) -> float | None:
    """Kelly fraction: f = p - (1 - p) / b.

    Golden: p 0.6, b 1.0 -> 0.6 - 0.4 = 0.2. A negative result is
    reported as computed (the arithmetic says the bet has no edge);
    None on missing inputs or b <= 0.
    """
    if win_probability is None or payout_ratio is None or payout_ratio <= 0:
        return None
    return win_probability - (1 - win_probability) / payout_ratio


def methods_curriculum() -> list[MethodEntry]:
    """The full dependency-ordered curriculum (the B4 topic queue)."""
    return list(METHODS)
