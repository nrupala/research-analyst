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

"""Assertive arithmetic forecasts for the quant engine.

This module compounds a base value through a sequence of period growth rates and
returns both a plain factual conclusion and a full, hand-checkable arithmetic
trace. Every projected number can be re-performed by a reader using only the
steps provided; there are no hidden models or black boxes.

Null semantics: missing (None) or non-finite inputs never raise. Instead the
public functions return None, signalling that no arithmetic result can be
stated. Numbers are never fabricated or substituted. A finite base value with a
non-empty list of finite growth rates always yields a result.
"""

# Module: research_analyst/quant_engine/forecast.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class ArithmeticStep:
    """A single, hand-checkable arithmetic step in a forecast trace."""

    label: str
    expression: str
    result: float


@dataclass
class AssertiveForecast:
    """A forecast with a plain conclusion and a full arithmetic step trace."""

    conclusion: str
    steps: list[ArithmeticStep] = field(default_factory=list)
    projected: list[float] = field(default_factory=list)
    base_value: float = 0.0
    growth_rates: list[float] = field(default_factory=list)


def _is_finite(value: float | None) -> bool:
    """Return True only when value is a finite real number."""
    if value is None:
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _valid_inputs(base_value: float | None, growth_rates: list[float]) -> bool:
    """Validate base value and growth-rate list for forecasting."""
    if not _is_finite(base_value):
        return False
    if not growth_rates:
        return False
    for rate in growth_rates:
        if not _is_finite(rate):
            return False
    return True


def _compound(base_value: float, growth_rates: list[float]) -> list[float]:
    """Compound base_value through growth_rates, returning the projected series."""
    projected: list[float] = []
    prev = float(base_value)
    for rate in growth_rates:
        new = prev * (1.0 + float(rate))
        projected.append(new)
        prev = new
    return projected


def assertive_forecast(
    base_value: float | None,
    growth_rates: list[float],
    *,
    quantity: str,
    unit: str = "",
) -> AssertiveForecast | None:
    """Compound base_value through growth_rates and return a traced forecast.

    Each period t applies v_t = v_{t-1} * (1 + g_t). The result carries a plain
    factual conclusion describing the direction the arithmetic gives, plus one
    ArithmeticStep per period showing the literal numbers used.

    Returns None when base_value is None or non-finite, growth_rates is empty,
    or any growth rate is non-finite.
    """
    if not _valid_inputs(base_value, growth_rates):
        return None

    assert base_value is not None  # narrowed by _valid_inputs
    base = float(base_value)
    rates = [float(g) for g in growth_rates]
    projected = _compound(base, rates)

    steps: list[ArithmeticStep] = []
    prev = base
    for index, rate in enumerate(rates, start=1):
        new = prev * (1.0 + rate)
        expression = f"{prev:.6g} × (1 + {rate:.2%}) = {new:.6g}"
        steps.append(ArithmeticStep(label=f"Period {index}", expression=expression, result=new))
        prev = new

    final = projected[-1]
    n = len(rates)
    if final > base:
        conclusion = (
            f"{quantity} grows from {base:.6g}{unit} to {final:.6g}{unit} "
            f"over {n} periods at the stated growth rates."
        )
    elif final < base:
        conclusion = (
            f"{quantity} falls from {base:.6g}{unit} to {final:.6g}{unit} "
            f"over {n} periods at the stated growth rates."
        )
    else:
        conclusion = (
            f"{quantity} stays at {base:.6g}{unit} "
            f"over {n} periods at the stated growth rates."
        )

    return AssertiveForecast(
        conclusion=conclusion,
        steps=steps,
        projected=projected,
        base_value=base,
        growth_rates=rates,
    )


def forecast_table(
    base_value: float | None,
    growth_rates: list[float],
) -> list[tuple[int, float, float]] | None:
    """Return (period, growth_rate, projected_value) rows, or None on invalid input.

    This is the machine-readable companion to the arithmetic trace. Period indices
    start at 1. Returns None under the same guards as assertive_forecast.
    """
    if not _valid_inputs(base_value, growth_rates):
        return None

    assert base_value is not None  # narrowed by _valid_inputs
    base = float(base_value)
    rates = [float(g) for g in growth_rates]
    projected = _compound(base, rates)

    return [
        (index, rate, value)
        for index, (rate, value) in enumerate(zip(rates, projected), start=1)
    ]
