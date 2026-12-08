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

"""Figure-spec linter — the DataViz Playbook as executable checks.

Lints the figure output of the svg_charts builders (or a standalone SVG
file) against the mechanically checkable rules of the house DataViz
Playbook (docs/dataviz/RULES-MAP.md names the disposition of all 48).
Every check names the playbook rule number(s) it encodes; every finding
prints as a rule-numbered line.

A FigureArtifact separates two kinds of fact:
  * output facts — properties of the rendered figure and its data that a
    harness can state truthfully (periods shown, entity, bar baseline as
    set in the builder, transforms applied, data-bound encodings); and
  * contract emissions — lines the builder itself must produce (source,
    processing, limitation lines; the function tag; the embedded data
    table). The harness never invents these: when a builder does not
    emit one, the linter reports the finding.

Usage:
    python -m research_analyst.reports.figlint [--all | --svg FILE]
Exit code is 1 when any finding stands, 0 when clean.
"""
# Module: research_analyst/reports/figlint.py | Version: 1.0 | Updated: 2026-12-08

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

FUNCTION_TAGS = frozenset(
    {
        "comparison",
        "distribution",
        "range",
        "uncertainty",
        "change",
        "parts-to-a-whole",
        "correlation",
        "flow",
        "time-trend",
        "hierarchy",
    }
)

# Chart types whose playbook "what it hides" clause (Rule 14) is named.
HIDES_CLAUSE_TYPES = frozenset({"range", "heatmap", "pie", "marimekko", "box"})

DEFAULT_ELEMENT_BUDGET = 2000


@dataclass
class FigureArtifact:
    """One rendered figure plus the facts and contract lines that describe it."""

    name: str
    svg: str
    title: str = ""
    caption: str = ""
    source_line: str | None = None
    processing_line: str | None = None
    limitation_line: str | None = None
    processing_performed: bool = False
    substitutions: tuple[tuple[str, str], ...] = ()
    transform: str | None = None
    periods: tuple[str, ...] = ()
    entity: str | None = None
    chart_type: str = ""
    bar_length_encoded: bool = False
    bar_axis_min: float | None = None
    data_payload: Any = None
    function_tag: str | None = None
    scale_encodings: tuple[str, ...] = ()
    hides_clause: str | None = None
    uncertainty_drawn: bool = False
    uncertainty_label: str | None = None
    extra_text: tuple[str, ...] = field(default_factory=tuple)


@dataclass
class Finding:
    """One linter finding: the playbook rule(s), the check, and the gap."""

    rules: str
    check: str
    subject: str
    message: str

    def line(self) -> str:
        """Render as one rule-numbered line: [R1, R4] check: subject: message."""
        return f"[R{self.rules}] {self.check}: {self.subject}: {self.message}"


def _local(tag: str) -> str:
    """Strip an XML namespace from a tag name."""
    return tag.rsplit("}", 1)[-1]


def _parse(svg: str) -> ET.Element | None:
    """Parse SVG text to an element tree; None when the text is not well-formed XML."""
    try:
        return ET.fromstring(svg)
    except ET.ParseError:
        return None


def _visible_text(art: FigureArtifact) -> str:
    """All reader-visible text the artifact carries outside the SVG geometry:
    title, caption, footer lines, and any extra declared text."""
    parts = [art.title, art.caption, *art.extra_text]
    for line in (art.source_line, art.processing_line, art.limitation_line, art.hides_clause):
        if line:
            parts.append(line)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Checks — each encodes the playbook rule(s) named in its Finding.
# ---------------------------------------------------------------------------


def check_title(art: FigureArtifact) -> list[Finding]:
    """Rules 1, 6, 7: the title states the question/finding, the entity, and the period shown."""
    out: list[Finding] = []
    if not art.title.strip():
        out.append(
            Finding("7", "title-present", art.name, "figure has no title stating its question")
        )
        return out
    if art.entity and art.entity not in art.title:
        out.append(
            Finding(
                "1",
                "title-entity",
                art.name,
                f"title does not name the entity shown ({art.entity})",
            )
        )
    if art.periods:
        first, last = art.periods[0], art.periods[-1]
        if first not in art.title or last not in art.title:
            out.append(
                Finding(
                    "1, 6",
                    "title-period",
                    art.name,
                    f"title does not state the period shown ({first}\u2013{last})",
                )
            )
    return out


def check_source_line(art: FigureArtifact) -> list[Finding]:
    """Rules 1, 4: a source line names the data producer."""
    if not art.source_line or not art.source_line.strip():
        return [
            Finding(
                "1, 4",
                "source-line",
                art.name,
                "no source line naming the data producer",
            )
        ]
    return []


def check_processing_line(art: FigureArtifact) -> list[Finding]:
    """Rules 1, 4: a processing line is present exactly when processing was performed —
    never credit by default, never silent computation."""
    has_line = bool(art.processing_line and art.processing_line.strip())
    if art.processing_performed and not has_line:
        return [
            Finding(
                "1, 4",
                "processing-line",
                art.name,
                "values were computed but no processing line declares the computation",
            )
        ]
    if has_line and not art.processing_performed:
        return [
            Finding(
                "1, 4",
                "processing-line",
                art.name,
                "processing line present but no processing was performed (false credit)",
            )
        ]
    return []


def check_limitation_line(art: FigureArtifact) -> list[Finding]:
    """Rule 1: every chart carries the one thing the reader must not misunderstand."""
    if not art.limitation_line or not art.limitation_line.strip():
        return [
            Finding(
                "1",
                "limitation-line",
                art.name,
                "no limitation line (the caption, where present, is a description, "
                "not a stated limitation)",
            )
        ]
    return []


def check_substitution_notice(art: FigureArtifact) -> list[Finding]:
    """Rule 2: a substitution is announced in the playbook's sentence shape:
    'Where X is unavailable, Y is shown instead.'"""
    out: list[Finding] = []
    text = _visible_text(art)
    for unavailable, shown in art.substitutions:
        pattern = (
            r"Where\s+"
            + re.escape(unavailable)
            + r"\s+is unavailable,\s+"
            + re.escape(shown)
            + r"\s+is shown instead\."
        )
        if not re.search(pattern, text, flags=re.IGNORECASE):
            out.append(
                Finding(
                    "2",
                    "substitution-notice",
                    art.name,
                    f"substitution ({unavailable} -> {shown}) lacks the notice "
                    f"'Where {unavailable} is unavailable, {shown} is shown instead.'",
                )
            )
    return out


def check_bars_zero(art: FigureArtifact) -> list[Finding]:
    """Rule 3: bar-length encodings start at zero; a non-zero baseline is allowed
    only when the limitation line says why."""
    if not art.bar_length_encoded:
        return []
    if art.bar_axis_min is None:
        return [
            Finding(
                "3",
                "bars-zero",
                art.name,
                "bar-length encoding with no declared axis baseline; zero-start unverified",
            )
        ]
    if art.bar_axis_min != 0 and not art.limitation_line:
        return [
            Finding(
                "3",
                "bars-zero",
                art.name,
                f"bars start at {art.bar_axis_min}, not zero, and no limitation line says why",
            )
        ]
    return []


def check_transform_announced(art: FigureArtifact) -> list[Finding]:
    """Rule 3: any transform (per-share, indexed, relative change) is announced in the title."""
    if not art.transform:
        return []
    title = art.title.lower()
    phrase = art.transform.lower()
    keywords = [w for w in re.split(r"[^a-z0-9]+", phrase) if len(w) > 2]
    if phrase in title or all(k in title for k in keywords):
        return []
    return [
        Finding(
            "3",
            "transform-announced",
            art.name,
            f"transform '{art.transform}' is not announced in the title",
        )
    ]


def check_data_travels(art: FigureArtifact) -> list[Finding]:
    """Rule 5: the chart's raw numbers travel with it in inspectable form."""
    if art.data_payload is None:
        return [
            Finding(
                "5",
                "data-travels",
                art.name,
                "no data payload travels with the chart; 'trust the pixels' is not a model",
            )
        ]
    return []


@dataclass
class _SvgFacts:
    """The facts the SVG checks judge, gathered from the parsed tree or,
    when the file is not well-formed XML, from a regex scan of the text."""

    role_img: bool
    labelledby: list[str]
    title_ids: set[str]
    desc_ids: set[str]
    has_text: bool
    preserve: str | None
    elements: int
    embeds_table: bool


def _facts_from_tree(root: ET.Element) -> _SvgFacts:
    """Gather the checkable facts from a parsed SVG tree."""
    elements = list(root.iter())
    title_ids: set[str] = set()
    desc_ids: set[str] = set()
    for child in root:
        cid = child.get("id")
        if cid and _local(child.tag) == "title":
            title_ids.add(cid)
        if cid and _local(child.tag) == "desc":
            desc_ids.add(cid)
    return _SvgFacts(
        role_img=root.get("role") == "img",
        labelledby=(root.get("aria-labelledby") or "").split(),
        title_ids=title_ids,
        desc_ids=desc_ids,
        has_text=any(_local(el.tag) == "text" for el in elements),
        preserve=root.get("preserveAspectRatio"),
        elements=len(elements),
        embeds_table=any(
            _local(el.tag) == "table" or el.get("id") == "data-table" for el in elements
        ),
    )


def _facts_from_text(svg: str) -> _SvgFacts:
    """Gather the same facts by regex when the SVG is not well-formed XML,
    so one defect cannot mask the remaining checks."""
    root_match = re.search(r"<svg\b[^>]*>", svg)
    tag = root_match.group(0) if root_match else ""

    def attr(name: str) -> str | None:
        m = re.search(name + r'="([^"]*)"', tag)
        return m.group(1) if m else None

    return _SvgFacts(
        role_img=attr("role") == "img",
        labelledby=(attr("aria-labelledby") or "").split(),
        title_ids=set(re.findall(r"<title[^>]*\bid=\"([^\"]+)\"", svg)),
        desc_ids=set(re.findall(r"<desc[^>]*\bid=\"([^\"]+)\"", svg)),
        has_text="<text" in svg,
        preserve=attr("preserveAspectRatio"),
        elements=len(re.findall(r"<[a-zA-Z]", svg)),
        embeds_table=("<table" in svg) or ('id="data-table"' in svg),
    )


def _svg_findings(art: FigureArtifact, element_budget: int) -> list[Finding]:
    """Checks on the SVG text itself (Rules 5, 25, 26, 27, 30)."""
    out: list[Finding] = []
    root = _parse(art.svg)
    if root is None:
        out.append(
            Finding(
                "30",
                "svg-parse",
                art.name,
                "SVG is not well-formed XML (the root element carries a duplicate "
                "attribute); the file is not the auditable artefact Rule 30 requires",
            )
        )
        facts = _facts_from_text(art.svg)
    else:
        facts = _facts_from_tree(root)

    # Rule 27 — the accessible-SVG pattern: role + <title>/<desc> wired by aria-labelledby.
    a11y_gaps: list[str] = []
    if not facts.role_img:
        a11y_gaps.append('root <svg> lacks role="img"')
    if not any(i in facts.title_ids for i in facts.labelledby):
        a11y_gaps.append("no <title> child referenced by aria-labelledby")
    if not any(i in facts.desc_ids for i in facts.labelledby):
        a11y_gaps.append("no <desc> child referenced by aria-labelledby")
    if a11y_gaps:
        out.append(Finding("27", "a11y", art.name, "; ".join(a11y_gaps)))

    # Rules 25/27/30 — labels are real <text>, never outlined paths or comments.
    if not facts.has_text:
        out.append(
            Finding(
                "25, 27, 30",
                "real-text",
                art.name,
                "SVG contains no <text> elements; labels are paths/comments, "
                "not real text (numbers not greppable, screen readers get nothing)",
            )
        )

    # Rule 26 — scaling never distorts: preserveAspectRatio stays xMidYMid meet.
    par = facts.preserve
    if par is not None and ("none" in par or "slice" in par):
        out.append(
            Finding(
                "26",
                "viewbox",
                art.name,
                f'preserveAspectRatio="{par}" distorts or crops data; banned on data charts',
            )
        )

    # Rule 25 — element budget for hand-built SVG panels.
    if facts.elements > element_budget:
        out.append(
            Finding(
                "25",
                "element-budget",
                art.name,
                f"{facts.elements} elements exceeds the {element_budget}-element budget; "
                "aggregate with counts or go hybrid and say so",
            )
        )

    # Rule 5 — a static export embeds its data table in the file.
    if not facts.embeds_table:
        out.append(
            Finding(
                "5",
                "data-table-embed",
                art.name,
                "static SVG does not embed its data table in the file",
            )
        )
    return out


def check_function_tag(art: FigureArtifact) -> list[Finding]:
    """Rule 13: every chart carries a function tag chosen from the question."""
    if art.function_tag is None:
        return [
            Finding(
                "13", "function-tag", art.name, "no function tag emitted with the figure"
            )
        ]
    if art.function_tag not in FUNCTION_TAGS:
        return [
            Finding(
                "13",
                "function-tag",
                art.name,
                f"function tag '{art.function_tag}' is not in the playbook's closed set",
            )
        ]
    return []


def check_hides_clause(art: FigureArtifact) -> list[Finding]:
    """Rule 14: chart types with a named 'what it hides' clause must state it."""
    if art.chart_type not in HIDES_CLAUSE_TYPES:
        return []
    if not (art.hides_clause or "").strip():
        return [
            Finding(
                "14",
                "hides-clause",
                art.name,
                f"{art.chart_type} chart states no 'what it hides' clause",
            )
        ]
    return []


def check_scale_declared(art: FigureArtifact) -> list[Finding]:
    """Rules 17, 23: a visual encoding bound to data (size, color) declares its
    scale in words — in the caption, title, or footer."""
    out: list[Finding] = []
    corpus = _visible_text(art).lower()
    for encoding in art.scale_encodings:
        if encoding.lower() not in corpus:
            out.append(
                Finding(
                    "23",
                    "scale-declared",
                    art.name,
                    f"encoding '{encoding}' is bound to data but never declared in words",
                )
            )
    return out


def check_uncertainty_label(art: FigureArtifact) -> list[Finding]:
    """Rule 15: drawn uncertainty names its type (SD, SE, CI, min/max)."""
    if art.uncertainty_drawn and not (art.uncertainty_label or "").strip():
        return [
            Finding(
                "15",
                "uncertainty-label",
                art.name,
                "uncertainty is drawn but its type (SD / SE / CI / min-max) is not named",
            )
        ]
    return []


ARTIFACT_CHECKS = (
    check_title,
    check_source_line,
    check_processing_line,
    check_limitation_line,
    check_substitution_notice,
    check_bars_zero,
    check_transform_announced,
    check_data_travels,
    check_function_tag,
    check_hides_clause,
    check_scale_declared,
    check_uncertainty_label,
)


def lint_artifact(
    art: FigureArtifact, element_budget: int = DEFAULT_ELEMENT_BUDGET
) -> list[Finding]:
    """Run every artifact-level and SVG-structural check over one figure."""
    findings: list[Finding] = []
    for check in ARTIFACT_CHECKS:
        findings.extend(check(art))
    findings.extend(_svg_findings(art, element_budget))
    return findings


def lint_svg_text(svg: str, name: str = "<svg>") -> list[Finding]:
    """Run only the SVG-structural checks (the --svg file mode): footer and
    contract checks need the figure's metadata, which a bare file lacks."""
    art = FigureArtifact(name=name, svg=svg)
    return _svg_findings(art, DEFAULT_ELEMENT_BUDGET)


# ---------------------------------------------------------------------------
# The --all harness: render the seven builders on fixture data.
#
# Output facts below are read from the builder code (svg_charts.py) and the
# fixture data; contract emissions are taken only from what the builder
# actually returns in its ReportVisual. Where a builder computes values
# (margins, severity, implied prices, calendar-year sums), processing is
# declared performed — the linter then judges whether the figure says so.
# ---------------------------------------------------------------------------


def _fixtures() -> dict[str, FigureArtifact]:
    """Render each svg_charts builder on representative fixture data and wrap
    the results as artifacts with their output facts declared."""
    from datetime import date
    from decimal import Decimal

    from ..enums import RiskCategory, RiskDuration, RiskNature, ScenarioType
    from ..models import (
        Competitor,
        DividendAnalysis,
        FinancialStatement,
        RiskMatrix,
        StructuredRisk,
        ValuationRange,
        ValuationScenario,
    )
    from . import svg_charts

    arts: dict[str, FigureArtifact] = {}

    def fin(period: str, rev: int) -> FinancialStatement:
        return FinancialStatement(
            period=period,
            period_end_date=date(int(period[-4:]), 12, 31),
            revenue=Decimal(rev),
            gross_profit=Decimal(rev * 2 // 5),
            operating_income=Decimal(rev * 3 // 10),
            net_income=Decimal(rev // 5),
            free_cash_flow=Decimal(rev * 3 // 20),
            gross_margin=0.40,
            operating_margin=0.30,
            net_margin=0.20,
            eps_diluted=5.0,
            roe=0.15,
            debt_to_equity=0.5,
        )

    financials = [fin("FY2022", 80_000_000_000), fin("FY2023", 95_000_000_000),
                  fin("FY2024", 110_000_000_000)]
    v = svg_charts.svg_financial_trends(financials, "TEST")
    if v is not None:
        arts["svg_financial_trends"] = FigureArtifact(
            name="svg_financial_trends",
            svg=v.content,
            title=v.title,
            caption=v.caption,
            processing_performed=True,  # margins are ratios computed from filed values
            periods=tuple(f.period for f in financials),
            entity="TEST",
            chart_type="bar",
            bar_length_encoded=True,
            bar_axis_min=0.0,  # builder sets ylim(0, ...)
            data_payload=v.interactive,
        )

    valuation = ValuationRange(
        ticker="TEST",
        current_price=100.0,
        scenarios=[
            ValuationScenario(
                scenario_type=ScenarioType.BULL, label="Bull Case", assumptions=[],
                implied_price_low=150.0, implied_price_high=200.0,
            ),
            ValuationScenario(
                scenario_type=ScenarioType.BASE, label="Base Case", assumptions=[],
                implied_price_low=100.0, implied_price_high=130.0,
            ),
            ValuationScenario(
                scenario_type=ScenarioType.BEAR, label="Bear Case", assumptions=[],
                implied_price_low=60.0, implied_price_high=90.0,
            ),
        ],
    )
    v = svg_charts.svg_scenario_valuation(valuation)
    arts["svg_scenario_valuation"] = FigureArtifact(
        name="svg_scenario_valuation",
        svg=v.content,
        title=v.title,
        caption=v.caption,
        processing_performed=True,  # implied prices are model-computed
        chart_type="range",
        data_payload=v.interactive,
    )

    peers = [
        Competitor(
            ticker="AAA", name="Alpha", market_cap=Decimal(2_000_000_000_000),
            gross_margin=0.68, operating_margin=0.42, pe_ratio=30.0,
            ev_ebitda=20.0, revenue_growth_yoy=0.15, roe=0.35, debt_to_equity=0.4,
        ),
        Competitor(
            ticker="BBB", name="Beta", market_cap=Decimal(1_500_000_000_000),
            gross_margin=0.58, operating_margin=0.30, pe_ratio=25.0,
            ev_ebitda=18.0, revenue_growth_yoy=0.12, roe=0.30, debt_to_equity=0.2,
        ),
    ]
    v = svg_charts.svg_peer_comparison("TEST", peers)
    arts["svg_peer_comparison"] = FigureArtifact(
        name="svg_peer_comparison",
        svg=v.content,
        title=v.title,
        caption=v.caption,
        processing_performed=True,  # margins and ROE are computed ratios
        chart_type="bar",
        bar_length_encoded=True,
        bar_axis_min=0.0,  # builder sets ylim(0, ...)
        data_payload=v.interactive,
    )

    matrix = RiskMatrix(
        ticker="TEST",
        overall_risk_score=6,
        key_risk_summary="fixture",
        risks=[
            StructuredRisk(
                title="Regulatory", description="", category=RiskCategory.REGULATORY,
                probability="High (>50%)", impact="Critical",
                timing=RiskDuration.NEAR_TERM, nature=RiskNature.STRUCTURAL,
            ),
            StructuredRisk(
                title="Demand", description="", category=RiskCategory.MACRO,
                probability="Low (<20%)", impact="Low",
                timing=RiskDuration.LONG_TERM, nature=RiskNature.TRANSITORY,
            ),
        ],
    )
    v = svg_charts.svg_risk_heatmap(matrix)
    arts["svg_risk_heatmap"] = FigureArtifact(
        name="svg_risk_heatmap",
        svg=v.content,
        title=v.title,
        caption=v.caption,
        processing_performed=True,  # severity = probability x impact, computed in the builder
        chart_type="heatmap",
        scale_encodings=("size", "color"),
        data_payload=v.interactive,
    )

    div = DividendAnalysis(
        ticker="TEST",
        pays_dividend=True,
        annual_dividend_rate=2.5,
        current_yield=0.025,
        annual_dividends={"2021": 1.8, "2022": 2.0, "2023": 2.25, "2024": 2.4, "2025": 2.5},
    )
    v = svg_charts.svg_dividend_history(div)
    arts["svg_dividend_history"] = FigureArtifact(
        name="svg_dividend_history",
        svg=v.content,
        title=v.title,
        caption=v.caption,
        processing_performed=True,  # calendar-year sums, per the builder's caption
        periods=("2021", "2022", "2023", "2024", "2025"),
        entity="TEST",
        chart_type="bar",
        bar_length_encoded=True,
        bar_axis_min=0.0,  # builder sets ylim(0, ...)
        transform="per share",
        data_payload=v.interactive,
    )

    v = svg_charts.svg_thesis_balance("TEST", 4, 2, "positive")
    arts["svg_thesis_balance"] = FigureArtifact(
        name="svg_thesis_balance",
        svg=v.content,
        title=v.title,
        caption=v.caption,
        processing_performed=False,  # counts are passed in and plotted, not computed
        chart_type="bar",
        bar_length_encoded=True,
        bar_axis_min=0.0,  # diverging bars are anchored at the zero line
        data_payload=v.interactive,
    )

    v = svg_charts.svg_unit_economics(
        "TEST", {"Gross margin": 0.40, "Operating margin": 0.30, "Net margin": 0.20}
    )
    if v is not None:
        arts["svg_unit_economics"] = FigureArtifact(
            name="svg_unit_economics",
            svg=v.content,
            title=v.title,
            caption=v.caption,
            processing_performed=True,  # margins are ratios computed from filed values
            chart_type="bar",
            bar_length_encoded=True,
            bar_axis_min=0.0,  # bars are anchored at the zero line
            data_payload=v.interactive,
        )
    return arts


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: lint all builders (--all) or one SVG file (--svg)."""
    parser = argparse.ArgumentParser(
        prog="figlint", description="Lint figures against the DataViz Playbook."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="lint all seven chart builders")
    group.add_argument("--svg", metavar="FILE", help="lint one standalone SVG file")
    args = parser.parse_args(argv)

    findings: list[Finding] = []
    if args.svg:
        with open(args.svg, encoding="utf-8") as fh:
            findings = lint_svg_text(fh.read(), name=args.svg)
    else:
        for art in _fixtures().values():
            findings.extend(lint_artifact(art))
    for finding in findings:
        print(finding.line())
    print(f"figlint: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
