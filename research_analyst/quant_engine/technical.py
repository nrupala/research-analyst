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

"""Technical analysis toolkit (Wave 3: G2).

RSI, MACD, Bollinger Bands, moving-average systems and volume-price
analysis as pure arithmetic over price series. Honesty standard: every
indicator ships with its formula and its evidence base stated, and the
module makes NO predictive claim — an indicator describes the series
it is computed from; whether any pattern forecasts anything is an
empirical question this code does not settle. Hit rates, where shown,
are computed from supplied outcomes, never asserted.

Evidence base (stated, not endorsed): moving-average and momentum
rules have the strongest academic record (Brock, Lakonishok &
LeBaron 1992 for MA rules; Jegadeesh & Titman 1993 for momentum);
RSI/MACD/Bollinger are widely used practitioner tools with mixed
out-of-sample evidence once costs and data-snooping are counted.
"""
# Module: research_analyst/quant_engine/technical.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import math
from dataclasses import dataclass

from .series import Series

#: One-line evidence note shipped with every technical payload.
EVIDENCE_BASE = (
    "Indicators describe the computed series only. MA/momentum rules have the "
    "strongest academic record (Brock et al. 1992; Jegadeesh & Titman 1993); "
    "RSI/MACD/Bollinger evidence is mixed out of sample after costs. No "
    "predictive claim is made."
)


def sma(values: Series, window: int) -> Series:
    """Simple moving average; None until a full clean window exists.

    Golden: [1, 2, 3, 4] with window 2 -> [None, 1.5, 2.5, 3.5].
    """
    n = len(values)
    out: Series = [None] * n
    if window < 1:
        return out
    for t in range(window - 1, n):
        chunk = values[t - window + 1: t + 1]
        if any(v is None or not math.isfinite(v) for v in chunk):
            continue
        out[t] = sum(v for v in chunk if v is not None) / window
    return out


def ema(values: Series, window: int) -> Series:
    """Exponential moving average, seeded by the SMA of the first window.

    k = 2/(window+1). A None inside the seed window leaves the whole
    recurrence undefined until a fresh full window appears (DeepSeek's
    draft never re-seeded after a gap; this implementation re-seeds —
    defect fixed pre-integration).
    """
    n = len(values)
    out: Series = [None] * n
    if window < 1 or n < window:
        return out
    k = 2.0 / (window + 1)
    prev: float | None = None
    run: list[float] = []
    for t, x in enumerate(values):
        if x is None or not math.isfinite(x):
            prev = None
            run = []
            continue
        if prev is None:
            run.append(x)
            if len(run) == window:
                prev = sum(run) / window
                out[t] = prev
                run = []
            continue
        prev = x * k + prev * (1 - k)
        out[t] = prev
    return out


def _rsi_from_avgs(avg_gain: float, avg_loss: float) -> float:
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def rsi(closes: Series, period: int = 14) -> Series:
    """Wilder RSI. Golden: strictly rising closes -> 100.0 at every
    defined point; a flat series -> 50.0 by convention (no gains, no
    losses). A None close restarts the smoothing (the draft carried
    stale averages across a gap without flagging it — fixed here by
    resetting, so post-gap values are honestly None until re-seeded).
    """
    n = len(closes)
    out: Series = [None] * n
    if period < 1 or n <= period:
        return out
    gains: list[tuple[float, float]] = []
    avg_gain: float | None = None
    avg_loss: float | None = None
    prev_close: float | None = None
    for t, x in enumerate(closes):
        if x is None or not math.isfinite(x):
            gains = []
            avg_gain = avg_loss = None
            prev_close = None
            continue
        if prev_close is None:
            prev_close = x
            continue
        d = x - prev_close
        prev_close = x
        g, loss = max(d, 0.0), max(-d, 0.0)
        if avg_gain is None or avg_loss is None:
            gains.append((g, loss))
            if len(gains) == period:
                avg_gain = sum(a for a, _ in gains) / period
                avg_loss = sum(b for _, b in gains) / period
                out[t] = _rsi_from_avgs(avg_gain, avg_loss)
            continue
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[t] = _rsi_from_avgs(avg_gain, avg_loss)
    return out


@dataclass
class MacdResult:
    """MACD lines aligned to the input series."""

    macd_line: Series
    signal_line: Series
    histogram: Series


def macd(closes: Series, fast: int = 12, slow: int = 26, signal: int = 9) -> MacdResult:
    """MACD = EMA(fast) - EMA(slow); signal = EMA(signal) of the MACD line.

    Golden: a constant series gives MACD 0 wherever defined.
    """
    n = len(closes)
    ef, es = ema(closes, fast), ema(closes, slow)
    line: Series = [
        (a - b) if a is not None and b is not None else None for a, b in zip(ef, es)
    ]
    # Signal EMA over defined MACD values, mapped back to their indices.
    defined = [(i, v) for i, v in enumerate(line) if v is not None]
    sig: Series = [None] * n
    if len(defined) >= signal and signal >= 1:
        compact = ema([v for _, v in defined], signal)
        for (i, _), sv in zip(defined, compact):
            sig[i] = sv
    hist: Series = [
        (m - s) if m is not None and s is not None else None for m, s in zip(line, sig)
    ]
    return MacdResult(macd_line=line, signal_line=sig, histogram=hist)


@dataclass
class BollingerResult:
    """Bollinger Bands aligned to the input series (population stdev)."""

    mid: Series
    upper: Series
    lower: Series


def bollinger(closes: Series, window: int = 20, k: float = 2.0) -> BollingerResult:
    """Bollinger Bands: SMA +/- k * population stdev over the window.

    Golden: a flat series gives upper == mid == lower (zero stdev).
    """
    n = len(closes)
    mid = sma(closes, window)
    upper: Series = [None] * n
    lower: Series = [None] * n
    if window >= 1:
        for t in range(window - 1, n):
            m = mid[t]
            if m is None:
                continue
            chunk = [v for v in closes[t - window + 1: t + 1] if v is not None]
            var = sum((v - m) ** 2 for v in chunk) / window
            sd = math.sqrt(var)
            upper[t] = m + k * sd
            lower[t] = m - k * sd
    return BollingerResult(mid=mid, upper=upper, lower=lower)


def obv(closes: Series, volumes: Series) -> Series:
    """On-balance volume: cumulative signed volume by close direction.

    A None close or volume carries the prior OBV forward for that step
    (the step contributes nothing it cannot know).
    """
    n = min(len(closes), len(volumes))
    out: Series = [None] * len(closes)
    total = 0.0
    started = False
    for t in range(n):
        c, v = closes[t], volumes[t]
        if c is None or v is None:
            if started:
                out[t] = total
            continue
        prev_close = closes[t - 1] if t > 0 else None
        if prev_close is not None:
            if c > prev_close:
                total += v
            elif c < prev_close:
                total -= v
        started = True
        out[t] = total
    return out


def vwap(typical_prices: Series, volumes: Series) -> Series:
    """Cumulative VWAP: sum(tp * v) / sum(v) up to each point.

    None until the first usable (price, volume) pair; a None pair leaves
    the running VWAP unchanged.
    """
    n = min(len(typical_prices), len(volumes))
    out: Series = [None] * len(typical_prices)
    pv = 0.0
    vol = 0.0
    for t in range(n):
        p, v = typical_prices[t], volumes[t]
        if p is not None and v is not None and v > 0:
            pv += p * v
            vol += v
        if vol > 0:
            out[t] = pv / vol
    return out


@dataclass
class MaSystemState:
    """Descriptive moving-average system state — a reading, not a signal."""

    fast_sma: float | None
    slow_sma: float | None
    #: Latest close vs the fast average.
    price_above_fast: bool | None
    #: Fast average vs slow average (the "golden/death cross" geometry,
    #: reported as geometry only).
    fast_above_slow: bool | None


def ma_system_state(closes: Series, fast: int = 50, slow: int = 200) -> MaSystemState:
    """Latest SMA(fast)/SMA(slow) state. Descriptive only: the module
    states where price sits relative to its averages and makes no claim
    about what happens next.
    """
    f = sma(closes, fast)
    s = sma(closes, slow)
    last_close = next((v for v in reversed(closes) if v is not None), None)
    lf = next((v for v in reversed(f) if v is not None), None)
    ls = next((v for v in reversed(s) if v is not None), None)
    return MaSystemState(
        fast_sma=lf,
        slow_sma=ls,
        price_above_fast=None if last_close is None or lf is None else last_close > lf,
        fast_above_slow=None if lf is None or ls is None else lf > ls,
    )
