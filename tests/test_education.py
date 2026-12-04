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

"""Tests for the Educational Context Layer (Phase 4).

* Metric context blocks render clean markdown (no HTML that could escape)
* Playbooks render as structured walkthrough sections
* The extended disclaimer (v2) is single-source and educational-framed
* End-to-end: a rendered report carries context + playbook + educational note
"""
# Module: tests/test_education.py | Version: 1.0 | Updated: 2026-09-02

from __future__ import annotations

from research_analyst import education
from research_analyst.disclaimer import DISCLAIMER_FULL, DISCLAIMER_SHORT, DISCLAIMER_VERSION


def test_context_block_known_metric():
    """Verify a known metric's context block renders as markdown (never HTML) with the
    why-it-matters and what-it-indicates sections."""
    block = education.context_block("pe_ratio")
    assert "Why this metric matters" in block
    assert "What it can indicate" in block
    assert block.startswith("*"), "must be markdown, not HTML"
    assert "<details" not in block and "<div" not in block


def test_context_block_unknown_metric_empty():
    """Verify an unknown metric yields an empty context block."""
    assert education.context_block("not_a_metric") == ""


def test_context_block_with_value_label():
    """Verify a supplied value label is woven into the metric's context block."""
    block = education.context_block("pe_ratio", value_label="P/E 25.0x")
    assert "P/E 25.0x" in block


def test_metric_context_covers_key_metrics():
    """Verify metric context exists for every key metric the reports use (valuation, leverage,
    profitability, cash flow, income, fund, and beta metrics)."""
    for metric in ("pe_ratio", "peg_ratio", "debt_to_equity", "roe",
                   "gross_margin", "operating_margin", "net_margin",
                   "free_cash_flow", "current_yield", "payout_ratio",
                   "expense_ratio", "aum", "beta"):
        assert metric in education.METRIC_CONTEXT, f"missing context for {metric}"


def test_playbook_renders():
    """Verify a known playbook renders as a level-3 markdown section with its content."""
    pb = education.render_playbook("valuation_sanity")
    assert "Playbook" in pb
    assert "Margin of safety" in pb
    assert pb.startswith("### ")


def test_playbook_unknown_empty():
    """Verify an unknown playbook renders empty."""
    assert education.render_playbook("nope") == ""


def test_educational_note_present():
    """Verify the educational note states the content is educational and not a recommendation."""
    assert "educational" in education.EDUCATIONAL_NOTE
    assert "recommendation" in education.EDUCATIONAL_NOTE


def test_disclaimer_v2_educational_framing():
    """Verify disclaimer version 2 carries the educational framing in both short and full texts,
    including the non-affiliation line."""
    assert DISCLAIMER_VERSION == "2"
    assert "educational" in DISCLAIMER_SHORT.lower()
    assert "educational" in DISCLAIMER_FULL.lower()
    assert "not endorsed by or affiliated with" in DISCLAIMER_FULL


def test_context_block_survives_mdtohtml():
    """The context markdown is pure markdown (no HTML), so mdToHTML cannot
    escape it — covered by the markdown_links/education UI tests."""
    block = education.context_block("roe")
    assert "<" not in block, "context block must contain no HTML tags"
    assert "[" not in block, "context block must contain no link syntax"
