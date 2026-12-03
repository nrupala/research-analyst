# Copyright (C) 2026 2351485 ALBERTA INC.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Quant Lab export (Wave 4 F2) — CSV of the computed series and a PDF report.

Exports carry the computed analysis only, never underlying source data
(the F1.6 licensing boundary). Missing values export as 'Not available',
never zero.
"""
# Module: research_analyst/quant_export.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import csv
import io
from typing import Any

from .api_models import QuantAPIResponse
from .disclaimer import DISCLAIMER_SHORT
from .report_export import NA, _markdown_lines, _pdf_escape, _pdf_text


def _val(value: Any) -> str:
    """Format one payload value for export: a float to 10 significant digits,
    NA when None, text as-is, and a series or mapping rendered inline as
    semicolon-joined entries — a field is never dropped for being nested."""
    if value is None:
        return NA
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:.10g}"
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "; ".join(f"{key}: {_val(item)}" for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return ";".join(_val(item) for item in value)
    return format(value)


def _row(group: str, period: str, metric: str, value: str) -> list[str]:
    """Build a single CSV row list."""
    return [group, period, metric, value]


def quant_csv(
    payload: QuantAPIResponse, citations: list[dict[str, Any]] | None = None
) -> str:
    """Return the computed quant analysis as a CSV string."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["group", "period", "metric", "value"])

    # meta
    writer.writerow(_row("meta", "", "ticker", payload.ticker))
    writer.writerow(_row("meta", "", "currency", payload.currency if payload.currency else NA))
    writer.writerow(
        _row(
            "meta",
            "",
            "statements_source",
            payload.statements_source if payload.statements_source else NA,
        )
    )
    writer.writerow(_row("meta", "", "generated_at", payload.generated_at.isoformat()))
    writer.writerow(_row("meta", "", "periods", ";".join(payload.periods)))

    # trends
    for name, value in payload.trends.model_dump().items():
        writer.writerow(_row("trends", "latest", name, _val(value)))

    # dupont
    for row in payload.dupont.rows:
        writer.writerow(_row("dupont", row.period, "roe", _val(row.roe)))
        writer.writerow(_row("dupont", row.period, "net_margin", _val(row.net_margin)))
        writer.writerow(
            _row("dupont", row.period, "asset_turnover", _val(row.asset_turnover))
        )
        writer.writerow(_row("dupont", row.period, "leverage", _val(row.leverage)))
    if payload.dupont.attribution is not None:
        for name, value in payload.dupont.attribution.model_dump().items():
            writer.writerow(_row("dupont", "first-to-latest", name, _val(value)))

    # forensics
    forensics = payload.forensics
    writer.writerow(_row("forensics", "latest", "altman_z", _val(forensics.altman_z)))
    writer.writerow(
        _row(
            "forensics",
            "latest",
            "altman_zone",
            forensics.altman_zone if forensics.altman_zone else NA,
        )
    )
    writer.writerow(_row("forensics", "latest", "beneish_m", _val(forensics.beneish_m)))
    writer.writerow(
        _row("forensics", "latest", "sloan_accruals", _val(forensics.sloan_accruals))
    )
    writer.writerow(
        _row("forensics", "latest", "cash_conversion", _val(forensics.cash_conversion))
    )

    # valuation
    valuation = payload.valuation
    writer.writerow(
        _row("valuation", "latest", "graham_number", _val(valuation.graham_number))
    )
    writer.writerow(
        _row("valuation", "latest", "lynch_fair_value", _val(valuation.lynch_fair_value))
    )
    writer.writerow(
        _row(
            "valuation",
            "latest",
            "implied_explicit_stage_growth",
            _val(valuation.implied_explicit_stage_growth),
        )
    )
    writer.writerow(
        _row(
            "valuation",
            "latest",
            "implied_perpetual_growth",
            _val(valuation.implied_perpetual_growth),
        )
    )
    writer.writerow(
        _row("valuation", "latest", "discount_rate_used", _val(valuation.discount_rate_used))
    )

    # allocation
    for name, value in payload.allocation.model_dump().items():
        writer.writerow(_row("allocation", "latest", name, _val(value)))

    # expected value
    ev = payload.expected_value
    writer.writerow(_row("expected_value", "latest", "expected", _val(ev.expected)))
    for contribution in ev.contributions or []:
        # Contributions are plain dicts on the wire model:
        # {"label": <str>, "contribution": <float>}.
        raw_contribution = contribution.get("contribution")
        contribution_value: float | None = (
            float(raw_contribution)
            if isinstance(raw_contribution, (int, float))
            and not isinstance(raw_contribution, bool)
            else None
        )
        writer.writerow(
            _row(
                "expected_value",
                "latest",
                f"contribution[{contribution.get('label', '?')}]",
                _val(contribution_value),
            )
        )
    if ev.reason is not None:
        writer.writerow(_row("expected_value", "latest", "reason", ev.reason))

    # assumptions
    for i, assumption in enumerate(payload.assumptions):
        writer.writerow(_row("assumptions", "", f"assumption[{i}]", assumption))

    # missing inputs
    for i, missing in enumerate(payload.missing_inputs):
        writer.writerow(_row("missing_inputs", "", f"missing[{i}]", missing))

    # citations
    if citations:
        for citation in citations:
            shown = citation["value"] if citation["value"] is not None else NA
            value = (
                f"{shown} (source: {citation['source']}, "
                f"as of {citation['as_of']})"
            )
            writer.writerow(_row("citations", "", citation["input"], value))

    return buf.getvalue()


def _quant_markdown(
    payload: QuantAPIResponse, citations: list[dict[str, Any]] | None = None
) -> str:
    """Return the computed quant analysis as markdown."""
    lines: list[str] = []
    lines.append(f"# Quant Lab — {payload.ticker}")
    lines.append("")
    lines.append(
        "*Research and education only — computed quantities from reported financial "
        "statements, not investment advice.*"
    )
    lines.append("")

    lines.append("## Growth & Margins")
    lines.append("")
    for name, value in payload.trends.model_dump().items():
        lines.append(f"- {name}: {_val(value)}")
    lines.append("")

    lines.append("## DuPont ROE Decomposition")
    lines.append("")
    lines.append("| period | roe | net_margin | asset_turnover | leverage |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in payload.dupont.rows:
        lines.append(
            f"| {row.period} | {_val(row.roe)} | {_val(row.net_margin)} | "
            f"{_val(row.asset_turnover)} | {_val(row.leverage)} |"
        )
    if payload.dupont.attribution is not None:
        lines.append("")
        for name, value in payload.dupont.attribution.model_dump().items():
            lines.append(f"- {name}: {_val(value)}")
    lines.append("")

    lines.append("## Forensic Screens")
    lines.append("")
    forensics = payload.forensics
    lines.append(f"- altman_z: {_val(forensics.altman_z)}")
    lines.append(
        f"- altman_zone: {forensics.altman_zone if forensics.altman_zone else NA}"
    )
    lines.append(f"- beneish_m: {_val(forensics.beneish_m)}")
    lines.append(f"- sloan_accruals: {_val(forensics.sloan_accruals)}")
    lines.append(f"- cash_conversion: {_val(forensics.cash_conversion)}")
    lines.append("")

    lines.append("## Valuation Checks")
    lines.append("")
    valuation = payload.valuation
    lines.append(f"- graham_number: {_val(valuation.graham_number)}")
    lines.append(f"- lynch_fair_value: {_val(valuation.lynch_fair_value)}")
    lines.append(
        f"- implied_explicit_stage_growth: "
        f"{_val(valuation.implied_explicit_stage_growth)}"
    )
    lines.append(
        f"- implied_perpetual_growth: {_val(valuation.implied_perpetual_growth)}"
    )
    lines.append(f"- discount_rate_used: {_val(valuation.discount_rate_used)}")
    lines.append("")

    lines.append("## Capital Allocation")
    lines.append("")
    for name, value in payload.allocation.model_dump().items():
        lines.append(f"- {name}: {_val(value)}")
    lines.append("")

    lines.append("## Assumptions & Sources")
    lines.append("")
    for assumption in payload.assumptions:
        lines.append(f"- {assumption}")
    if citations:
        for citation in citations:
            shown = citation["value"] if citation["value"] is not None else NA
            lines.append(
                f"- {citation['input']}: {shown} — source: "
                f"{citation['source']}, as of {citation['as_of']}"
            )
    lines.append("")

    lines.append("## Missing inputs")
    lines.append("")
    if payload.missing_inputs:
        for missing in payload.missing_inputs:
            lines.append(f"- {missing}")
    else:
        lines.append("None reported.")
    lines.append("")

    lines.append(DISCLAIMER_SHORT)
    return "\n".join(lines)


def quant_pdf(
    payload: QuantAPIResponse, citations: list[dict[str, Any]] | None = None
) -> bytes:
    """Return the computed quant analysis rendered as PDF bytes."""
    markdown = _quant_markdown(payload, citations)
    rendered = _markdown_lines(markdown)

    page_width = 612.0
    page_height = 792.0
    margin = 48.0
    start_y = 752.0
    bottom_limit = 56.0
    line_heights = {"h1": 22.0, "h2": 17.0, "body": 13.2}
    fonts = {
        "body": ("F1", 9.5),
        "h1": ("F2", 15.0),
        "h2": ("F2", 11.5),
    }

    # Build page content streams.
    pages: list[list[str]] = []
    current: list[str] = []
    y = start_y

    for kind, text in rendered:
        height = line_heights.get(kind, line_heights["body"])
        if y - height < bottom_limit and current:
            pages.append(current)
            current = []
            y = start_y
        font_name, font_size = fonts.get(kind, fonts["body"])
        escaped = _pdf_escape(_pdf_text(text))
        current.append(
            f"BT /{font_name} {font_size:g} Tf "
            f"{margin:g} {y:g} Td ({escaped}) Tj ET"
        )
        y -= height

    if current or not pages:
        pages.append(current)

    total_pages = len(pages)

    # Footer for each page.
    footer_text = (
        "Research Analyst - research and analysis, not investment advice.  "
        "Page {i} of {n}"
    )
    for index, content in enumerate(pages, start=1):
        footer = footer_text.format(i=index, n=total_pages)
        escaped_footer = _pdf_escape(_pdf_text(footer))
        content.append(
            f"BT /F1 7.5 Tf {margin:g} 30 Td ({escaped_footer}) Tj ET"
        )

    # Assemble PDF objects.
    objects: list[bytes] = []

    def add_object(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    # Object 1: catalog (reserve, set later).
    add_object(b"")  # placeholder index 1
    # Object 2: pages (reserve, set later).
    add_object(b"")  # placeholder index 2
    # Object 3 / 4: fonts.
    add_object(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding >>"
    )
    add_object(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
        b"/Encoding /WinAnsiEncoding >>"
    )

    page_obj_nums: list[int] = []
    # Page/content pairs from object 5.
    for content in pages:
        stream = "\n".join(content).encode("cp1252", errors="replace")
        content_obj_num = len(objects) + 2  # next after page object
        page_obj_num = len(objects) + 1
        page_body = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {page_width:g} {page_height:g}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {content_obj_num} 0 R >>"
        ).encode("cp1252")
        add_object(page_body)
        stream_body = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("cp1252")
            + stream
            + b"\nendstream"
        )
        add_object(stream_body)
        page_obj_nums.append(page_obj_num)

    # Fill in catalog and pages objects.
    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_obj_nums)} >>"
    ).encode("cp1252")

    # Serialize.
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode("cp1252"))
        out.write(body)
        out.write(b"\nendobj\n")

    xref_pos = out.tell()
    count = len(objects) + 1
    out.write(f"xref\n0 {count}\n".encode("cp1252"))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode("cp1252"))
    out.write(
        (
            f"trailer\n<< /Size {count} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("cp1252")
    )
    return out.getvalue()
