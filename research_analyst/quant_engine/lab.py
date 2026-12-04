# Copyright (C) 2026 2351485 ALBERTA INC.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Quant Lab assumption sets (Wave 4: F1 presets, F2 share-link codec, F3 citations).

Research and education only; presets are documented template conventions,
not market data or advice.
"""
# Module: research_analyst/quant_engine/lab.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass
from typing import Any

_LINK_PREFIX = "ra1."

# Stated C2(b) budgets for the quant payload path.
LAB_PERF_BUDGET: dict[str, float] = {
    "compute_ms_median_max": 250.0,
    "payload_bytes_max": 262144.0,
}

_ASSUMPTION_KEYS = {
    "ticker",
    "preset",
    "discount_rate",
    "terminal_growth",
    "scenarios",
}


@dataclass(frozen=True)
class PresetTemplate:
    """Documented template convention for a named assumption preset."""

    name: str
    discount_rate_delta: float
    terminal_growth: float
    probabilities: dict[str, float]


PRESETS: dict[str, PresetTemplate] = {
    "bear": PresetTemplate(
        name="bear",
        discount_rate_delta=0.02,
        terminal_growth=0.015,
        probabilities={"bear": 0.50, "base": 0.35, "bull": 0.15},
    ),
    "base": PresetTemplate(
        name="base",
        discount_rate_delta=0.0,
        terminal_growth=0.025,
        probabilities={"bear": 0.25, "base": 0.50, "bull": 0.25},
    ),
    "bull": PresetTemplate(
        name="bull",
        discount_rate_delta=-0.01,
        terminal_growth=0.035,
        probabilities={"bear": 0.15, "base": 0.35, "bull": 0.50},
    ),
}


@dataclass
class ScenarioValue:
    """A single named scenario value with an optional probability."""

    label: str
    value: float | None
    probability: float | None


@dataclass
class AssumptionSet:
    """A ticker's assumption set, optionally derived from a preset template."""

    ticker: str
    preset: str | None
    discount_rate: float | None
    terminal_growth: float | None
    scenarios: list[ScenarioValue]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe dict representation of the assumption set."""
        return {
            "ticker": self.ticker,
            "preset": self.preset,
            "discount_rate": self.discount_rate,
            "terminal_growth": self.terminal_growth,
            "scenarios": [
                {
                    "label": s.label,
                    "value": s.value,
                    "probability": s.probability,
                }
                for s in self.scenarios
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AssumptionSet:
        """Build an assumption set from a dict, validating keys and types."""
        if not isinstance(data, dict):
            raise ValueError(
                f"assumption set must be an object, got {type(data).__name__}"
            )
        keys = set(data.keys())
        if keys != _ASSUMPTION_KEYS:
            missing = sorted(_ASSUMPTION_KEYS - keys)
            extra = sorted(keys - _ASSUMPTION_KEYS)
            parts: list[str] = []
            if missing:
                parts.append(f"missing keys {missing}")
            if extra:
                parts.append(f"unexpected keys {extra}")
            raise ValueError("assumption set key mismatch: " + "; ".join(parts))

        ticker = data["ticker"]
        if not isinstance(ticker, str):
            raise ValueError(
                f"assumption set 'ticker' must be a string, got {type(ticker).__name__}"
            )

        preset = data["preset"]
        if preset is not None and not isinstance(preset, str):
            raise ValueError(
                f"assumption set 'preset' must be a string or null, got {type(preset).__name__}"
            )

        discount_rate = data["discount_rate"]
        if discount_rate is not None and (
            not isinstance(discount_rate, (int, float))
            or isinstance(discount_rate, bool)
            or not math.isfinite(discount_rate)
        ):
            raise ValueError(
                "assumption set 'discount_rate' must be a finite number or null, "
                f"got {type(discount_rate).__name__}"
            )

        terminal_growth = data["terminal_growth"]
        if terminal_growth is not None and (
            not isinstance(terminal_growth, (int, float))
            or isinstance(terminal_growth, bool)
            or not math.isfinite(terminal_growth)
        ):
            raise ValueError(
                "assumption set 'terminal_growth' must be a finite number or null, "
                f"got {type(terminal_growth).__name__}"
            )

        raw_scenarios = data["scenarios"]
        if not isinstance(raw_scenarios, list):
            raise ValueError(
                "assumption set 'scenarios' must be a list, "
                f"got {type(raw_scenarios).__name__}"
            )

        scenarios: list[ScenarioValue] = []
        for index, item in enumerate(raw_scenarios):
            if not isinstance(item, dict):
                raise ValueError(
                    f"scenario[{index}] must be an object, got {type(item).__name__}"
                )
            item_keys = set(item.keys())
            if item_keys != {"label", "value", "probability"}:
                raise ValueError(
                    f"scenario[{index}] key mismatch: expected "
                    "{'label', 'value', 'probability'}, got "
                    f"{sorted(item_keys)}"
                )
            label = item["label"]
            if not isinstance(label, str):
                raise ValueError(
                    f"scenario[{index}].label must be a string, got {type(label).__name__}"
                )
            value = item["value"]
            if value is not None and (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
            ):
                raise ValueError(
                    f"scenario[{index}].value must be a finite number or null, "
                    f"got {type(value).__name__}"
                )
            probability = item["probability"]
            if probability is not None and (
                not isinstance(probability, (int, float))
                or isinstance(probability, bool)
                or not math.isfinite(probability)
            ):
                raise ValueError(
                    f"scenario[{index}].probability must be a finite number or null, "
                    f"got {type(probability).__name__}"
                )
            scenarios.append(
                ScenarioValue(
                    label=label,
                    value=None if value is None else float(value),
                    probability=None if probability is None else float(probability),
                )
            )

        return cls(
            ticker=ticker,
            preset=preset,
            discount_rate=None if discount_rate is None else float(discount_rate),
            terminal_growth=None if terminal_growth is None else float(terminal_growth),
            scenarios=scenarios,
        )


def list_presets() -> list[dict[str, Any]]:
    """Return a JSON-safe listing of preset templates in bear/base/bull order."""
    result: list[dict[str, Any]] = []
    for name in ("bear", "base", "bull"):
        template = PRESETS[name]
        result.append(
            {
                "name": template.name,
                "discount_rate_delta": template.discount_rate_delta,
                "terminal_growth": template.terminal_growth,
                "probabilities": dict(template.probabilities),
            }
        )
    return result


def _scenario_probability(
    label: str, template: PresetTemplate
) -> float | None:
    """Return the template probability for a scenario label, or None."""
    key = label.strip().lower()
    if key in ("bear", "base", "bull"):
        return template.probabilities.get(key)
    return None


def build_assumption_set(
    preset: str,
    *,
    ticker: str,
    anchor_discount_rate: float | None,
    scenario_values: list[tuple[str, float | None]],
) -> tuple[AssumptionSet, list[str]]:
    """Build an assumption set from a preset template and caller-supplied inputs."""
    if preset not in PRESETS:
        raise ValueError(
            f"unknown preset '{preset}'; expected one of {sorted(PRESETS)}"
        )
    template = PRESETS[preset]
    missing: list[str] = []

    if anchor_discount_rate is None:
        discount_rate: float | None = None
        missing.append("discount_rate (no anchor discount rate supplied)")
    else:
        discount_rate = anchor_discount_rate + template.discount_rate_delta

    scenarios: list[ScenarioValue] = []
    for label, value in scenario_values:
        probability = _scenario_probability(label, template)
        if probability is None:
            missing.append(
                f"scenario probability for '{label}' (no preset template match)"
            )
        scenarios.append(
            ScenarioValue(label=label, value=value, probability=probability)
        )

    assumption_set = AssumptionSet(
        ticker=ticker.upper(),
        preset=preset,
        discount_rate=discount_rate,
        terminal_growth=template.terminal_growth,
        scenarios=scenarios,
    )
    return assumption_set, missing


def assumption_set_to_params(a: AssumptionSet) -> dict[str, Any]:
    """Return compute params: discount rate and JSON-encoded scenarios."""
    if not a.scenarios:
        scenarios_json: str | None = None
    else:
        scenarios_json = json.dumps(
            [
                {
                    "label": s.label,
                    "value": s.value,
                    "probability": s.probability,
                }
                for s in a.scenarios
            ],
            sort_keys=True,
            separators=(",", ":"),
        )
    return {"discount_rate": a.discount_rate, "scenarios": scenarios_json}


def encode_assumption_link(a: AssumptionSet) -> str:
    """Encode an assumption set into a compact share-link token."""
    canonical = json.dumps(
        a.to_dict(), sort_keys=True, separators=(",", ":")
    )
    encoded = base64.urlsafe_b64encode(canonical.encode("utf-8")).decode("ascii")
    return _LINK_PREFIX + encoded.rstrip("=")


def decode_assumption_link(token: str) -> AssumptionSet:
    """Decode a share-link token back into an assumption set."""
    if not isinstance(token, str):
        raise ValueError(
            f"share-link token must be a string, got {type(token).__name__}"
        )
    if not token.startswith(_LINK_PREFIX):
        raise ValueError(
            f"share-link token missing required prefix '{_LINK_PREFIX}'"
        )
    payload = token[len(_LINK_PREFIX):]
    if not payload:
        raise ValueError("share-link token has empty payload")
    padding = "=" * (-len(payload) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload + padding)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"share-link token has invalid base64 payload: {exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"share-link payload is not valid UTF-8: {exc}") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"share-link payload is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(
            "share-link payload must decode to a JSON object, "
            f"got {type(parsed).__name__}"
        )
    return AssumptionSet.from_dict(parsed)


@dataclass
class Citation:
    """A provenance record for a single assumption input."""

    input: str
    value: float | str | None
    source: str
    as_of: str | None
    kind: str


def assumption_citations(
    a: AssumptionSet,
    *,
    statements_source: str | None,
    latest_period: str | None,
    generated_at: str,
) -> list[dict[str, Any]]:
    """Return one provenance citation dict per assumption input."""
    citations: list[Citation] = []

    citations.append(
        Citation(
            input="financial_statements",
            value=a.ticker,
            source=statements_source or "not declared",
            as_of=latest_period,
            kind="statement_data",
        )
    )

    if a.preset:
        discount_source = (
            f"preset template '{a.preset}' applied to the caller-supplied anchor"
        )
        growth_source = f"preset template '{a.preset}'"
    else:
        discount_source = "caller-supplied analyst assumption"
        growth_source = "caller-supplied analyst assumption"

    citations.append(
        Citation(
            input="discount_rate",
            value=a.discount_rate,
            source=discount_source,
            as_of=generated_at,
            kind="analyst_assumption",
        )
    )
    citations.append(
        Citation(
            input="terminal_growth",
            value=a.terminal_growth,
            source=growth_source,
            as_of=generated_at,
            kind="analyst_assumption",
        )
    )

    for scenario in a.scenarios:
        citations.append(
            Citation(
                input=f"scenario[{scenario.label}].value",
                value=scenario.value,
                source="caller-supplied scenario value",
                as_of=generated_at,
                kind="analyst_assumption",
            )
        )
        if scenario.probability is None:
            probability_source = "not supplied (no preset template match)"
        elif a.preset:
            probability_source = f"preset template '{a.preset}'"
        else:
            probability_source = "caller-supplied"
        citations.append(
            Citation(
                input=f"scenario[{scenario.label}].probability",
                value=scenario.probability,
                source=probability_source,
                as_of=generated_at,
                kind="analyst_assumption",
            )
        )

    return [
        {
            "input": c.input,
            "value": c.value,
            "source": c.source,
            "as_of": c.as_of,
            "kind": c.kind,
        }
        for c in citations
    ]
