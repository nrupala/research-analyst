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

"""Tests for the figure-spec linter (research_analyst/reports/figlint.py).

Each linter check gets a violating fixture it must catch and a clean fixture
it must pass. The checks encode the house DataViz Playbook rules named in
docs/dataviz/RULES-MAP.md; every Finding names its playbook rule number(s).
"""
from __future__ import annotations

from research_analyst.reports.figlint import (
    FigureArtifact,
    Finding,
    lint_artifact,
    lint_svg_text,
    main,
)

CLEAN_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 80" role="img" '
    'aria-labelledby="t1 d1">'
    '<title id="t1">TEST \u2014 Revenue Trends (FY2022\u2013FY2024)</title>'
    '<desc id="d1">Revenue rose across the period; latest year is partial.</desc>'
    '<text x="10" y="20">FY2022</text><text x="60" y="20">FY2024</text>'
    '<metadata><table id="data-table"><tr><td>FY2022</td><td>50</td></tr></table></metadata>'
    "</svg>"
)

BARE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 80">'
    '<g id="text_1"><!-- TEST \u2014 Revenue Trends -->'
    '<path d="M 0 0 L 10 10"/></g></svg>'
)


def _clean_artifact(**overrides: object) -> FigureArtifact:
    """A fully compliant artifact; tests override one field to violate one check."""
    base: dict[str, object] = {
        "name": "fixture",
        "svg": CLEAN_SVG,
        "title": "TEST \u2014 Revenue Trends (FY2022\u2013FY2024)",
        "caption": "Revenue in billions USD.",
        "source_line": "Source: SEC EDGAR filings, FY2022\u2013FY2024, USD billions.",
        "processing_line": "Margins computed by RA from filed values.",
        "limitation_line": "Latest year is partial; indicative only.",
        "processing_performed": True,
        "periods": ("FY2022", "FY2023", "FY2024"),
        "entity": "TEST",
        "chart_type": "bar",
        "bar_length_encoded": True,
        "bar_axis_min": 0.0,
        "data_payload": {"periods": ["FY2022", "FY2023", "FY2024"]},
        "function_tag": "time-trend",
    }
    base.update(overrides)
    return FigureArtifact(**base)  # type: ignore[arg-type]


def _checks(findings: list[Finding]) -> set[str]:
    return {f.check for f in findings}


# ---------------------------------------------------------------------------
# Footer contract — title (Rules 1, 6, 7)
# ---------------------------------------------------------------------------


def test_title_missing_period_span_is_a_finding() -> None:
    """Rule 1/6: a time chart whose title omits the period span fails."""
    art = _clean_artifact(title="TEST \u2014 Revenue Trends")
    assert "title-period" in _checks(lint_artifact(art))


def test_title_with_period_span_passes() -> None:
    """Rule 1/6: title naming the first and last period passes."""
    assert "title-period" not in _checks(lint_artifact(_clean_artifact()))


def test_title_missing_entity_is_a_finding() -> None:
    """Rule 1: the entity shown must be named in the title."""
    art = _clean_artifact(title="Revenue Trends (FY2022\u2013FY2024)")
    assert "title-entity" in _checks(lint_artifact(art))


def test_empty_title_is_a_finding() -> None:
    """Rule 7: a chart with no title states no question."""
    art = _clean_artifact(title="")
    assert "title-present" in _checks(lint_artifact(art))


# ---------------------------------------------------------------------------
# Footer contract — source / processing / limitation lines (Rules 1, 4)
# ---------------------------------------------------------------------------


def test_missing_source_line_is_a_finding() -> None:
    """Rule 1/4: no source line naming the producer fails."""
    art = _clean_artifact(source_line=None)
    assert "source-line" in _checks(lint_artifact(art))


def test_processing_performed_but_not_declared_is_a_finding() -> None:
    """Rule 1/4: computed numbers with no processing line fail."""
    art = _clean_artifact(processing_line=None)
    assert "processing-line" in _checks(lint_artifact(art))


def test_processing_claimed_but_not_performed_is_a_finding() -> None:
    """Rule 1/4: a processing line for unprocessed data claims false credit."""
    art = _clean_artifact(processing_performed=False)
    assert "processing-line" in _checks(lint_artifact(art))


def test_processing_line_absent_and_not_performed_passes() -> None:
    """Rule 1/4: no processing and no processing line is the honest pair."""
    art = _clean_artifact(processing_performed=False, processing_line=None)
    assert "processing-line" not in _checks(lint_artifact(art))


def test_missing_limitation_line_is_a_finding() -> None:
    """Rule 1: every chart carries a limitation line."""
    art = _clean_artifact(limitation_line=None)
    assert "limitation-line" in _checks(lint_artifact(art))


# ---------------------------------------------------------------------------
# Substitution notice (Rule 2)
# ---------------------------------------------------------------------------


def test_substitution_without_notice_is_a_finding() -> None:
    """Rule 2: a substituted value with no on-chart notice fails."""
    art = _clean_artifact(substitutions=(("EBIT", "operating income"),))
    assert "substitution-notice" in _checks(lint_artifact(art))


def test_substitution_with_owid_sentence_passes() -> None:
    """Rule 2: the playbook sentence shape in the caption satisfies the notice."""
    art = _clean_artifact(
        substitutions=(("EBIT", "operating income"),),
        caption="Where EBIT is unavailable, operating income is shown instead.",
    )
    assert "substitution-notice" not in _checks(lint_artifact(art))


def test_no_substitution_needs_no_notice() -> None:
    """Rule 2: nothing substituted, no notice owed."""
    assert "substitution-notice" not in _checks(lint_artifact(_clean_artifact()))


# ---------------------------------------------------------------------------
# Scale honesty — bars at zero, transforms announced (Rule 3)
# ---------------------------------------------------------------------------


def test_bars_not_starting_at_zero_is_a_finding() -> None:
    """Rule 3: bar-length encodings start at zero or explain why not."""
    art = _clean_artifact(bar_axis_min=-10.0, limitation_line=None)
    assert "bars-zero" in _checks(lint_artifact(art))


def test_bars_nonzero_with_limitation_explanation_passes() -> None:
    """Rule 3: a non-zero baseline named in the limitation line is allowed."""
    art = _clean_artifact(bar_axis_min=-10.0)
    assert "bars-zero" not in _checks(lint_artifact(art))


def test_bars_at_zero_pass() -> None:
    """Rule 3: zero baseline passes."""
    assert "bars-zero" not in _checks(lint_artifact(_clean_artifact()))


def test_unannounced_transform_is_a_finding() -> None:
    """Rule 3: a per-share transform the title does not announce fails."""
    art = _clean_artifact(transform="per share", title="TEST \u2014 Dividends (2022\u20132024)")
    assert "transform-announced" in _checks(lint_artifact(art))


def test_announced_transform_passes() -> None:
    """Rule 3: 'per share' in the title announces the transform."""
    art = _clean_artifact(
        transform="per share", title="TEST \u2014 Dividend Per Share (2022\u20132024)"
    )
    assert "transform-announced" not in _checks(lint_artifact(art))


# ---------------------------------------------------------------------------
# Data travels with the chart (Rule 5)
# ---------------------------------------------------------------------------


def test_missing_data_payload_is_a_finding() -> None:
    """Rule 5: no inspectable data travelling with the chart fails."""
    art = _clean_artifact(data_payload=None)
    assert "data-travels" in _checks(lint_artifact(art))


def test_static_svg_without_embedded_table_is_a_finding() -> None:
    """Rule 5: a static export must embed its data table."""
    art = _clean_artifact(svg=BARE_SVG)
    assert "data-table-embed" in _checks(lint_artifact(art))


def test_static_svg_with_embedded_table_passes() -> None:
    """Rule 5: the clean fixture embeds its table in <metadata>."""
    assert "data-table-embed" not in _checks(lint_artifact(_clean_artifact()))


# ---------------------------------------------------------------------------
# Accessibility and SVG structure (Rules 25, 26, 27, 30)
# ---------------------------------------------------------------------------


def test_bare_svg_fails_accessibility() -> None:
    """Rule 27: no role/title/desc is not an accessible chart."""
    art = _clean_artifact(svg=BARE_SVG)
    assert "a11y" in _checks(lint_artifact(art))


def test_accessible_svg_passes() -> None:
    """Rule 27: role=img with labelledby title+desc passes."""
    assert "a11y" not in _checks(lint_artifact(_clean_artifact()))


def test_role_without_desc_is_a_finding() -> None:
    """Rule 27: a bare <title> alone is not accessibility."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" role="img" '
        'aria-labelledby="t1"><title id="t1">T</title><text x="1" y="1">x</text></svg>'
    )
    art = _clean_artifact(svg=svg)
    assert "a11y" in _checks(lint_artifact(art))


def test_path_only_text_is_a_finding() -> None:
    """Rules 25/27/30: labels rendered as paths are not real text."""
    art = _clean_artifact(svg=BARE_SVG)
    assert "real-text" in _checks(lint_artifact(art))


def test_real_text_passes() -> None:
    """Rules 25/27/30: real <text> labels pass."""
    assert "real-text" not in _checks(lint_artifact(_clean_artifact()))


def test_preserve_aspect_ratio_none_is_a_finding() -> None:
    """Rule 26: non-uniform stretch distorts data and is banned."""
    svg = CLEAN_SVG.replace(
        'viewBox="0 0 100 80"', 'viewBox="0 0 100 80" preserveAspectRatio="none"'
    )
    art = _clean_artifact(svg=svg)
    assert "viewbox" in _checks(lint_artifact(art))


def test_preserve_aspect_ratio_slice_is_a_finding() -> None:
    """Rule 26: slice silently crops edges and is banned on data charts."""
    svg = CLEAN_SVG.replace(
        'viewBox="0 0 100 80"', 'viewBox="0 0 100 80" preserveAspectRatio="xMidYMid slice"'
    )
    art = _clean_artifact(svg=svg)
    assert "viewbox" in _checks(lint_artifact(art))


def test_default_viewbox_passes() -> None:
    """Rule 26: the default xMidYMid meet behaviour passes."""
    assert "viewbox" not in _checks(lint_artifact(_clean_artifact()))


def test_element_budget_exceeded_is_a_finding() -> None:
    """Rule 25: an SVG past the element budget fails with its count."""
    art = _clean_artifact()
    findings = lint_artifact(art, element_budget=5)
    assert "element-budget" in _checks(findings)


def test_element_budget_within_passes() -> None:
    """Rule 25: the clean fixture is far under the default budget."""
    assert "element-budget" not in _checks(lint_artifact(_clean_artifact()))


# ---------------------------------------------------------------------------
# Function tag, what-it-hides, declared scales, uncertainty (Rules 13-15, 23)
# ---------------------------------------------------------------------------


def test_missing_function_tag_is_a_finding() -> None:
    """Rule 13: an untagged panel gets redesigned or cut."""
    art = _clean_artifact(function_tag=None)
    assert "function-tag" in _checks(lint_artifact(art))


def test_unknown_function_tag_is_a_finding() -> None:
    """Rule 13: the tag comes from the playbook's closed set."""
    art = _clean_artifact(function_tag="impressive")
    assert "function-tag" in _checks(lint_artifact(art))


def test_range_chart_without_hides_clause_is_a_finding() -> None:
    """Rule 14: a range chart hides everything between the extremes; say so."""
    art = _clean_artifact(chart_type="range")
    assert "hides-clause" in _checks(lint_artifact(art))


def test_range_chart_with_hides_clause_passes() -> None:
    """Rule 14: the clause stated in the limitation line satisfies the check."""
    art = _clean_artifact(
        chart_type="range",
        hides_clause="Range bars show scenario extremes only; nothing between them is shown.",
    )
    assert "hides-clause" not in _checks(lint_artifact(art))


def test_undeclared_scale_encoding_is_a_finding() -> None:
    """Rule 23: size bound to data must declare its scale in words."""
    art = _clean_artifact(scale_encodings=("size",), caption="Bubbles everywhere.")
    assert "scale-declared" in _checks(lint_artifact(art))


def test_declared_scale_encoding_passes() -> None:
    """Rule 23: the caption naming the encoding and its basis declares the scale."""
    art = _clean_artifact(
        scale_encodings=("size", "color"),
        caption="Bubble size and color encode severity (probability x impact).",
    )
    assert "scale-declared" not in _checks(lint_artifact(art))


def test_unlabelled_uncertainty_is_a_finding() -> None:
    """Rule 15: a band that does not name its uncertainty type fails."""
    art = _clean_artifact(uncertainty_drawn=True)
    assert "uncertainty-label" in _checks(lint_artifact(art))


def test_labelled_uncertainty_passes() -> None:
    """Rule 15: naming the measure (95% CI) labels the band."""
    art = _clean_artifact(uncertainty_drawn=True, uncertainty_label="95% confidence interval")
    assert "uncertainty-label" not in _checks(lint_artifact(art))


# ---------------------------------------------------------------------------
# Finding format, SVG-file mode, and the --all harness
# ---------------------------------------------------------------------------


def test_finding_lines_are_rule_numbered() -> None:
    """Every finding prints as a rule-numbered line naming its playbook rules."""
    findings = lint_artifact(_clean_artifact(source_line=None))
    assert findings
    for f in findings:
        line = f.line()
        assert line.startswith("[R")
        assert f.check in line


def test_lint_svg_text_flags_bare_svg() -> None:
    """--svg mode: a bare matplotlib-style SVG fails the structural checks."""
    checks = _checks(lint_svg_text(BARE_SVG, name="file.svg"))
    assert {"a11y", "real-text", "data-table-embed"} <= checks


def test_lint_svg_text_passes_clean_svg() -> None:
    """--svg mode: the clean fixture passes every structural check."""
    assert lint_svg_text(CLEAN_SVG, name="file.svg") == []


def test_cli_all_mode_reports_findings_and_exits_1(capsys) -> None:  # type: ignore[no-untyped-def]
    """The --all run lints all seven builders and exits 1 while findings stand."""
    code = main(["--all"])
    out = capsys.readouterr().out
    assert code == 1
    assert "svg_financial_trends" in out
    assert "svg_unit_economics" in out
