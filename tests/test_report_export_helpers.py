# Copyright (C) 2026 2351485 ALBERTA INC.
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# See LICENSE and COMMERCIAL-LICENSE.md for licensing terms.

"""Direct tests for the report-export helpers that the export tests reach
only indirectly: PDF text escaping, markdown flattening for the PDF writer,
and the price-source name resolution used by the CSV export.

Tests only: no production code. Values asserted are the documented behaviour
of each helper (see its docstring and inline comments in report_export.py).
"""

from __future__ import annotations

from research_analyst.report_export import (
    _markdown_lines,
    _pdf_escape,
    _pdf_text,
    _price_source_name,
)
from tests.test_report_export import _api_response


def test_pdf_escape_escapes_backslash_and_parentheses():
    """Verify backslashes and both parentheses are escaped so they cannot close or corrupt a PDF
    string literal."""
    assert _pdf_escape("a\\b (c)") == "a\\\\b \\(c\\)"


def test_pdf_escape_leaves_plain_text_alone():
    """Verify text without backslashes or parentheses passes through the PDF string escaper
    unchanged."""
    assert _pdf_escape("Revenue grew 8.0%") == "Revenue grew 8.0%"


def test_pdf_text_maps_rupee_arrows_and_marks():
    """Verify the rupee sign, arrow, tick and cross map to their plain-text forms rather than
    being dropped or corrupted."""
    assert _pdf_text("₹5 → 6 ✓ ✗") == "Rs. 5 -> 6 v x"


def test_pdf_text_keeps_cp1252_and_replaces_the_rest():
    """Verify cp1252 characters (here the euro sign) survive, while characters outside cp1252
    become '?' instead of crashing the encoder."""
    assert _pdf_text("€5 中") == "€5 ?"


def test_markdown_lines_styles_headings_and_strips_markup():
    """Verify # and ## / ### map to h1 and h2 styles, bold and code markers are stripped, and rule
    lines become blank body lines."""
    md = "# Title\n\n## Section\n### Sub\nBody **bold** `code`\n---"
    assert _markdown_lines(md) == [
        ("h1", "Title"),
        ("body", ""),
        ("h2", "Section"),
        ("h2", "Sub"),
        ("body", "Body bold code"),
        ("body", ""),
    ]


def test_markdown_lines_wraps_long_body_text_at_108_columns():
    """Verify long body text is wrapped to 108 columns and no wrapped line exceeds that width."""
    lines = _markdown_lines("word " * 60)
    assert len(lines) > 1
    assert all(style == "body" for style, _ in lines)
    assert all(len(text) <= 108 for _, text in lines)


def test_price_source_name_resolves_legacy_raw_key():
    """Verify the legacy raw key ('yfinance (price data)') resolves to its display name, 'Yahoo
    Finance'."""
    assert _price_source_name(_api_response()) == "Yahoo Finance"


def test_price_source_name_accepts_canonical_display_name():
    """Verify the canonical display name ('Yahoo Finance (price data)') resolves to itself, not
    blank."""
    resp = _api_response()
    resp.metadata.data_sources = ["Yahoo Finance (price data)"]
    assert _price_source_name(resp) == "Yahoo Finance"


def test_price_source_name_blank_when_unrecognised():
    """Verify an unrecognised price source resolves to '' rather than a guessed name."""
    resp = _api_response()
    resp.metadata.data_sources = ["Mystery Feed (price data)"]
    assert _price_source_name(resp) == ""


def test_price_source_name_blank_when_no_price_declaration():
    """Verify a report that declares no price data at all resolves to '' rather than a guessed
    name."""
    resp = _api_response()
    resp.metadata.data_sources = ["Example Filings (statements)"]
    assert _price_source_name(resp) == ""
