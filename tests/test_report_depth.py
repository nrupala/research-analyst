# Copyright (C) 2026 2351485 ALBERTA INC.
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# See LICENSE and COMMERCIAL-LICENSE.md for licensing terms.

"""Value-depth tests for report helpers that were only reached indirectly.

Proposal D (claude/ra-tests-depth-2026-12-03): tests only. Each test asserts
an output value, not merely that the function runs. Where a test exposes a
real defect the test is to be reported, not silently fixed in this change.
"""

from __future__ import annotations

from types import SimpleNamespace

import research_analyst.reports.diagrams as diagrams
from research_analyst.reports.currency import compact_money, currency_symbol
from research_analyst.reports.diagrams import _fallback_block, diagram_visual, render_diagram
from research_analyst.reports.svg_charts import svg_peer_comparison


def test_compact_money_scales_by_magnitude():
    """Verify compact_money scales to T, B, M and K at their thresholds and keeps values below
    1,000 whole."""
    assert compact_money(1.5e12) == "$1.5T"
    assert compact_money(32.1e9) == "$32.1B"
    assert compact_money(450e6) == "$450.0M"
    assert compact_money(12_500) == "$12.5K"
    assert compact_money(999) == "$999"


def test_compact_money_uses_the_currency_symbol():
    """Verify compact_money prefixes the symbol for the given currency code, not a hardcoded
    dollar sign."""
    assert compact_money(2.5e9, "EUR") == f"{currency_symbol('EUR')}2.5B"


def test_render_diagram_falls_back_to_escaped_source(monkeypatch):
    """Verify that without a d2 binary render_diagram returns a fallback block holding the escaped
    source, never a blank gap."""
    monkeypatch.setattr(diagrams.shutil, "which", lambda _name: None)
    result = render_diagram("A -> B <x>")
    assert result == _fallback_block("A -> B <x>")
    assert result.startswith('<pre class="diagram-fallback">')
    assert "&lt;x&gt;" in result
    assert "<x>" not in result


def test_diagram_visual_packages_the_rendered_diagram(monkeypatch):
    """Verify diagram_visual carries the title, ties_to and caption through, and its content is
    the rendered diagram."""
    monkeypatch.setattr(diagrams.shutil, "which", lambda _name: None)
    visual = diagram_visual("A -> B", title="Flow", ties_to="Step 2", caption="The flow")
    assert visual.visual_type == "svg"
    assert visual.title == "Flow"
    assert visual.ties_to == "Step 2"
    assert visual.caption == "The flow"
    assert visual.content == render_diagram("A -> B")


def test_svg_peer_comparison_interactive_values_match_inputs():
    """Verify the peer chart payload lists the target first with no margins, and converts each
    peer's margins and ROE to percentages rounded to 2 places."""
    peers = [
        SimpleNamespace(ticker="PEER1", gross_margin=0.5, operating_margin=0.2, roe=0.3),
        SimpleNamespace(ticker="PEER2", gross_margin=0.4123, operating_margin=None, roe=0.1),
    ]
    visual = svg_peer_comparison("MSFT", peers)
    data = visual.interactive
    assert data["tickers"] == ["MSFT", "PEER1", "PEER2"]
    assert data["gross_margin_pct"] == [None, 50.0, 41.23]
    assert data["op_margin_pct"] == [None, 20.0, None]
