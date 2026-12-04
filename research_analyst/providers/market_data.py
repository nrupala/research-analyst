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

"""Market data provider — price data, fundamentals, and macro indicators.

Design:
  - Prices: the owner's declared cascade (2026-10-15) — market-direct
    (Nasdaq) -> free key services (Tiingo, Alpha Vantage) -> Stooq ->
    yfinance last; the serving step is stamped on the series and
    labeled next to the price (see _cascade_download). yfinance also
    serves the remaining non-price datasets.
  - Disk-based TTL cache to avoid redundant API calls (O(1) lookup via hash key)
  - All data returned as typed Pydantic models
  - Thread-safe: yfinance calls wrapped in asyncio.to_thread for non-blocking I/O
  - Input sanitized before any external call
  - Graceful degradation: missing fields logged, never crash
"""
# Module: research_analyst/providers/market_data.py | Version: 0.1.1 | Updated: 2026-06-02

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..config import settings
from ..enums import SecurityType
from ..models import (
    AnalystEstimates,
    CompanyProfile,
    Competitor,
    DividendData,
    DividendPayment,
    ETFMetadata,
    ETFTopHolding,
    FinancialStatement,
    InstitutionalHolder,
    MacroSnapshot,
    PeerSetProvenance,
    PriceData,
    PriceSeries,
    SymbolMatch,
)
from . import markets
from .abs import AbsProvider
from .alphavantage import AlphaVantageProvider
from .bcb import BcbProvider
from .boc import BankOfCanadaProvider
from .boj import BankOfJapanProvider
from .eia import EiaProvider
from .nasdaq import NasdaqProvider
from .psa import PsaProvider
from .sdmx import BundesbankProvider, EcbProvider, EurostatProvider
from .source_registry import fred_series_displayable
from .statcan import StatCanProvider
from .stooq import StooqProvider
from .tiingo import TiingoProvider
from .treasury import TreasuryProvider

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------
_TICKER_RE = re.compile(r"^[A-Z0-9\.\-]{1,20}$")


def _sanitize_ticker(ticker: str) -> str:
    """Validate ticker: 1-20 chars, uppercase alphanumeric + dot/hyphen only.

    The 20-char cap matches the API layer (api_models ResearchAPIRequest),
    which was raised to admit suffixed international tickers such as
    RELIANCE.NS (11) and TATAMOTORS.NS (13). The provider cap stayed at
    10 and silently rejected those symbols — found live 2026-10-15 when
    RELIANCE.NS returned "Invalid ticker" while INFY.NS served.
    """
    cleaned = ticker.strip().upper()
    if not _TICKER_RE.match(cleaned):
        raise ValueError(f"Invalid ticker: must be 1-20 alphanumeric chars, got '{cleaned}'")
    return cleaned


def _safe_decimal(val: Any) -> Decimal | None:
    """Convert a raw value to Decimal via its string form, returning None for missing, NaN,
    infinite, or unconvertible input."""
    if val is None or (isinstance(val, float) and (np.isnan(val) or np.isinf(val))):
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _safe_float(val: Any) -> float | None:
    """Convert a raw value to float, returning None for missing, NaN, infinite, or unconvertible
    input."""
    if val is None:
        return None
    try:
        f = float(val)
        return None if (np.isnan(f) or np.isinf(f)) else f
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> int | None:
    """Convert a raw value to int via float, returning None for missing, NaN, infinite, or
    unconvertible input."""
    if val is None:
        return None
    try:
        f = float(val)
        return None if (np.isnan(f) or np.isinf(f)) else int(f)
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Disk cache — avoids hammering yfinance on repeat requests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Slice 0 (data-integrity): curated peer universe + FRED client
# ---------------------------------------------------------------------------

# Deterministic sector -> representative large-cap peers. Replaces the fragile
# yfinance funds_data.top_holdings lookup (empty from datacenter IPs). yfinance
# is still used to ENRICH per-peer metrics, but discovery no longer depends on it.
_SECTOR_PEERS: dict[str, list[str]] = {
    "Technology": [
        "AAPL",
        "MSFT",
        "NVDA",
        "AVGO",
        "ORCL",
        "CRM",
        "ADBE",
        "AMD",
        "CSCO",
        "ACN",
        "INTC",
        "QCOM",
        "TXN",
        "IBM",
        "NOW",
        "INTU",
        "AMAT",
        "LRCX",
        "MU",
        "ADI",
    ],
    "Communication Services": [
        "GOOGL",
        "META",
        "NFLX",
        "DIS",
        "CMCSA",
        "T",
        "VZ",
        "TMUS",
        "CHTR",
        "EA",
    ],
    "Consumer Cyclical": [
        "AMZN",
        "TSLA",
        "HD",
        "MCD",
        "NKE",
        "LOW",
        "SBUX",
        "BKNG",
        "TJX",
        "GM",
        "F",
    ],
    "Consumer Defensive": ["WMT", "PG", "KO", "PEP", "COST", "MDLZ", "CL", "MO", "PM", "TGT"],
    "Financial Services": [
        "JPM",
        "BAC",
        "WFC",
        "GS",
        "MS",
        "C",
        "BLK",
        "SCHW",
        "AXP",
        "SPGI",
        "V",
        "MA",
    ],
    "Financials": ["JPM", "BAC", "WFC", "GS", "MS", "C", "BLK", "SCHW", "AXP", "SPGI"],
    "Healthcare": [
        "UNH",
        "JNJ",
        "LLY",
        "PFE",
        "MRK",
        "ABBV",
        "TMO",
        "ABT",
        "DHR",
        "BMY",
        "AMGN",
        "GILD",
    ],
    "Industrials": [
        "CAT",
        "BA",
        "HON",
        "UPS",
        "GE",
        "RTX",
        "UNP",
        "DE",
        "LMT",
        "MMM",
        "EMR",
        "ETN",
    ],
    "Energy": ["XOM", "CVX", "COP", "SLB", "EOG", "MPC", "PSX", "VLO", "OXY", "WMB"],
    "Utilities": ["NEE", "DUK", "SO", "D", "AEP", "EXC", "SRE", "XEL", "ED", "PEG"],
    "Real Estate": ["PLD", "AMT", "EQIX", "CCI", "PSA", "O", "SPG", "WELL", "DLR", "VICI"],
    "Basic Materials": ["LIN", "SHW", "APD", "ECL", "FCX", "NEM", "DOW", "DD", "NUE", "CTVA"],
}


def _sector_peer_candidates(sector: str, industry: str = "") -> list[str]:
    """Return a deterministic peer universe for a sector (no network call)."""
    return list(_SECTOR_PEERS.get(sector or "", []))


# Issue #67: the peer map is versioned and content-hashed so every report
# can prove exactly which peer universe it used.
PEER_MAP_VERSION = "2026.09"
"""Version of the curated sector -> peers map. Bump whenever the map changes."""


def peer_map_hash() -> str:
    """Content hash of the curated peer map (first 16 hex of sha256).

    The hash is over canonical JSON (sorted keys) so it is stable across
    runs, processes and machines — the final peer set is deterministic
    even though per-peer enrichment happens over the network.
    """
    canonical = json.dumps(_SECTOR_PEERS, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _fred_observations(
    series_id: str, api_key: str, base_url: str, limit: int = 14
) -> list[tuple[str, float]]:
    """Fetch recent FRED observations as (date, value), newest first. Stdlib only.

    Missing values (a literal dot) are skipped. Raises on transport/HTTP
    errors so the caller can degrade gracefully.
    """
    import json
    import urllib.parse
    import urllib.request

    params = urllib.parse.urlencode(
        {
            "series_id": series_id,
            "api_key": api_key,
            "file_type": "json",
            "sort_order": "desc",
            "limit": limit,
        }
    )
    url = f"{base_url.rstrip('/')}/series/observations?{params}"
    with urllib.request.urlopen(url, timeout=15) as resp:
        payload = json.loads(resp.read().decode())
    out: list[tuple[str, float]] = []
    for obs in payload.get("observations", []):
        val = obs.get("value")
        if val in (None, ".", ""):
            continue
        try:
            out.append((obs.get("date", ""), float(val)))
        except (TypeError, ValueError):
            continue
    return out


class _DiskCache:
    """Simple TTL-based disk cache using JSON files.

    Key: SHA-256 hash of (ticker + data_type + params)
    Value: JSON payload + timestamp
    Lookup: O(1) via filesystem hash
    """

    def __init__(self, cache_dir: Path, ttl_seconds: int) -> None:
        """Create a disk cache in the given directory (created when missing) with a per-entry TTL in
        seconds."""
        self._dir = cache_dir
        self._ttl = ttl_seconds
        self._dir.mkdir(parents=True, exist_ok=True)

    def _key_path(self, key: str) -> Path:
        """Map a cache key to its file: the first 16 hex characters of the key's SHA-256, as a .json
        file in the cache directory."""
        h = hashlib.sha256(key.encode()).hexdigest()[:16]
        return self._dir / f"{h}.json"

    def get(self, key: str) -> Any | None:
        """Return cached data for a key when a fresh entry exists; expired or corrupt entries are
        deleted and read as a miss."""
        path = self._key_path(key)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text())
            if time.time() - raw.get("ts", 0) > self._ttl:
                path.unlink(missing_ok=True)
                return None
            return raw.get("data")
        except (json.JSONDecodeError, OSError):
            path.unlink(missing_ok=True)
            return None

    def put(self, key: str, data: Any) -> None:
        """Write data to the cache under a key with the current timestamp; write failures are
        logged, not raised."""
        path = self._key_path(key)
        try:
            path.write_text(json.dumps({"ts": time.time(), "data": data}))
        except OSError as e:
            logger.warning("Cache write failed: %s", e)


# ---------------------------------------------------------------------------
# Price-source selection (owner decision, 2026-10-14)
# ---------------------------------------------------------------------------





# Stooq returns the full daily history in one fetch, so yfinance-style
# periods are applied as calendar windows back from the newest bar.
_PERIOD_WINDOW_DAYS: dict[str, int] = {
    "1d": 0,
    "5d": 6,
    "1mo": 31,
    "3mo": 92,
    "6mo": 183,
    "1y": 366,
    "2y": 731,
    "3y": 1096,
    "5y": 1827,
    "10y": 3653,
}


def _trim_frame_to_period(df: pd.DataFrame, period: str) -> pd.DataFrame:
    """Trim a full-history daily frame to a yfinance-style period.

    "max" (and any frame whose newest bar is older than the window)
    keeps at least the newest bar. Unknown periods fall back to the
    1y window the orchestrator itself defaults to.
    """
    if df.empty or period == "max":
        return df
    days = _PERIOD_WINDOW_DAYS.get(period)
    if days is None:
        logger.debug("Unknown price period %r; defaulting to 1y window", period)
        days = _PERIOD_WINDOW_DAYS["1y"]
    last = df.index[-1]
    last_date = last.date() if hasattr(last, "date") else last
    cutoff = pd.Timestamp(last_date - timedelta(days=days))
    return df[df.index >= cutoff]


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


# Exchanges that quote in a MINOR currency unit (Yahoo convention):
# the quote-currency code names the minor unit (GBp = pence) while
# statements and yfinance's info rate/value fields use the MAJOR unit
# (GBP). Prices, analyst targets, the info current price and dividend
# history arrive in the minor unit; left unscaled they inflate every
# price-relative ratio exactly 100x (an HSBA.L report showed P/E
# 1185.5x against EPS in pounds, live-probed 2026-10-16). Ingestion
# normalizes quote-unit figures to the major unit; the profile speaks
# the major currency code so a report uses one currency throughout.
_MINOR_UNIT_CURRENCIES: dict[str, tuple[str, int]] = {
    "GBp": ("GBP", 100),  # London Stock Exchange — pence
    "ZAc": ("ZAR", 100),  # Johannesburg Stock Exchange — cents
    "ILA": ("ILS", 100),  # Tel Aviv Stock Exchange — agorot
}


def _minor_unit_factor(currency_code: str | None) -> int:
    """Scaling divisor for a quote currency (100 for minor units)."""
    entry = _MINOR_UNIT_CURRENCIES.get((currency_code or "").strip())
    return entry[1] if entry else 1


def _major_currency(currency_code: str | None) -> str:
    """Major-unit currency code for a (possibly minor) quote code."""
    entry = _MINOR_UNIT_CURRENCIES.get((currency_code or "").strip())
    return entry[0] if entry else (currency_code or "USD")


def _scale(value: float | None, factor: int) -> float | None:
    """Divide a quote-unit figure into the major unit (factor 1 = no-op)."""
    if value is None or factor == 1:
        return value
    return value / factor


class MarketDataProvider:
    """Async market data provider.

    Prices come from Stooq free EOD (providers/stooq.py); profile,
    estimates, financials, dividends and peers come from yfinance,
    with SEC EDGAR as the authoritative filings source.

    Usage:
        provider = MarketDataProvider()
        prices = await provider.get_price_series("AAPL", period="1y")
        profile = await provider.get_company_profile("AAPL")
    """

    def __init__(self) -> None:
        """Create the market-data provider from the market settings, with its disk cache and an
        empty quote-factor cache."""
        self._cfg = settings.market
        self._cache = _DiskCache(
            cache_dir=self._cfg.cache_dir,
            ttl_seconds=self._cfg.cache_ttl_seconds,
        )
        self._quote_factor_cache: dict[str, int] = {}

    async def _quote_factor(self, ticker: str) -> int:
        """Minor-unit divisor for the ticker's quote currency.

        Resolved from yfinance fast_info (the listing's own quote
        currency — step-agnostic, unlike the price cascade). Cached
        per ticker. Any lookup failure yields 1 (no scaling — the
        pre-2026-10-16 behavior), never a guess from the suffix: some
        LSE listings quote in USD, and a suffix rule would corrupt
        exactly those.
        """
        if ticker in self._quote_factor_cache:
            return self._quote_factor_cache[ticker]
        factor = 1
        try:
            yf_ticker = await self._yf_ticker(ticker)
            code = await asyncio.to_thread(
                lambda: yf_ticker.fast_info.get("currency")
            )
            factor = _minor_unit_factor(code)
            if factor != 1:
                logger.info(
                    "minor-unit quote currency %s for %s: scaling by %d",
                    code,
                    ticker,
                    factor,
                )
        except Exception as e:
            logger.debug("quote currency lookup failed for %s: %s", ticker, e)
        self._quote_factor_cache[ticker] = factor
        return factor

    # ------------------------------------------------------------------
    # yfinance wrapper — runs blocking calls in thread pool
    # ------------------------------------------------------------------

    @staticmethod
    async def _yf_ticker(ticker: str) -> Any:
        """Create yfinance Ticker object in thread pool.

        yfinance is synchronous; wrapping in to_thread prevents
        blocking the event loop.
        """
        import yfinance as yf

        return await asyncio.to_thread(lambda: yf.Ticker(ticker))

    @staticmethod
    async def _yf_download(ticker: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
        """Download OHLCV data via yfinance in thread pool."""
        import yfinance as yf

        def _dl() -> pd.DataFrame:
            df = yf.download(
                ticker,
                period=period,
                interval=interval,
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            return df

        return await asyncio.to_thread(_dl)

    @staticmethod
    def _history_frame(bars: list[Any], period: str, interval: str) -> pd.DataFrame:
        """Build the standard OHLCV frame from provider bars.

        Shared by the single-series cascade providers (Nasdaq, Stooq):
        the frame is trimmed to the requested period and resampled for
        weekly/monthly intervals so its shape matches the yfinance
        frame the rest of this module has always consumed
        (DatetimeIndex; Open/High/Low/Close/Adj Close/Volume). Adj
        Close equals Close because these providers ship a single
        adjusted series (each provider's module documents its basis).
        """
        df = pd.DataFrame(
            {
                "Date": pd.to_datetime([b.date.isoformat() for b in bars]),
                "Open": [b.open for b in bars],
                "High": [b.high for b in bars],
                "Low": [b.low for b in bars],
                "Close": [b.close for b in bars],
                "Adj Close": [b.close for b in bars],
                "Volume": [b.volume for b in bars],
            }
        ).set_index("Date")
        df = _trim_frame_to_period(df, period)
        if interval in ("1wk", "1mo"):
            rule = "W-FRI" if interval == "1wk" else "ME"
            df = (
                df.resample(rule)
                .agg(
                    {
                        "Open": "first",
                        "High": "max",
                        "Low": "min",
                        "Close": "last",
                        "Adj Close": "last",
                        "Volume": "sum",
                    }
                )
                .dropna(subset=["Close"])
            )
        return df

    async def _nasdaq_download(
        self, ticker: str, period: str = "1y", interval: str = "1d"
    ) -> pd.DataFrame:
        """Daily OHLCV frame from Nasdaq — cascade step 1 (US).

        Market-direct: the listing exchange's own published history
        (see providers/nasdaq.py for the split-adjustment basis). An
        empty frame means Nasdaq has no data for the ticker — the
        cascade falls through to the next step.
        """
        history = await NasdaqProvider().get_daily_history(ticker)
        if history is None or not history.bars:
            return pd.DataFrame()
        return self._history_frame(history.bars, period, interval)

    async def _stooq_download(
        self, ticker: str, period: str = "1y", interval: str = "1d"
    ) -> pd.DataFrame:
        """Daily OHLCV frame from Stooq EOD — cascade step 3.

        One CSV fetch returns the full history (see providers/stooq.py
        for the split- and dividend-adjustment basis). An empty frame
        means Stooq has no data for the ticker — the cascade falls
        through to the next step.
        """
        history = await StooqProvider().get_daily_history(ticker)
        if history is None or not history.bars:
            return pd.DataFrame()
        return self._history_frame(history.bars, period, interval)

    async def _tiingo_download(
        self, ticker: str, period: str = "1y", interval: str = "1d"
    ) -> pd.DataFrame:
        """Daily OHLCV frame from Tiingo — cascade step 2 (key-gated)."""
        history = await TiingoProvider().get_daily_history(ticker)
        if history is None or not history.bars:
            return pd.DataFrame()
        return self._history_frame(history.bars, period, interval)

    async def _alphavantage_download(
        self, ticker: str, period: str = "1y", interval: str = "1d"
    ) -> pd.DataFrame:
        """Daily OHLCV frame from Alpha Vantage — step 2 gap-filler."""
        history = await AlphaVantageProvider().get_daily_history(ticker)
        if history is None or not history.bars:
            return pd.DataFrame()
        return self._history_frame(history.bars, period, interval)

    async def _cascade_download(
        self, ticker: str, period: str = "1y", interval: str = "1d"
    ) -> tuple[pd.DataFrame, str]:
        """Serve a price frame through the owner's declared cascade.

        Order (owner directive, 2026-10-15): (1) market-direct —
        Nasdaq, the exchange's own published data (TMX joins for
        Canada when its route lands; Canada's secondaries serve in
        the meantime, per the owner's Canada rule); (2) the free key
        services — Tiingo, then Alpha Vantage (Twelve Data and FMP
        join as their providers land), each dormant until its key is
        configured; (3) Stooq; (4) yfinance, last. The first step that
        returns data serves, and its id is returned with the frame so
        the caller stamps it on the series — the served source is
        labeled next to the price, never silently substituted. Every
        step's failure falls through, logged. All steps empty ->
        (empty frame, "") and the price surfaces as Not available.
        """
        steps = [
            ("nasdaq", self._nasdaq_download),
            ("tiingo", self._tiingo_download),
            ("alphavantage", self._alphavantage_download),
            ("stooq", self._stooq_download),
            ("yfinance", self._yf_download),
        ]
        for source, fetch in steps:
            try:
                df = await fetch(ticker, period=period, interval=interval)
            except Exception:
                logger.warning(
                    "price cascade: %s errored for %s; falling through",
                    source,
                    ticker,
                    exc_info=True,
                )
                continue
            if df is not None and not df.empty:
                return df, source
            logger.info(
                "price cascade: %s has no data for %s; falling through", source, ticker
            )
        return pd.DataFrame(), ""

    async def fetch_etf_metadata(self, ticker: str, yf_ticker: Any = None) -> ETFMetadata:
        """Fetch ETF-specific metadata from yfinance (.info + .funds_data).

        Populates each field where the source supplies it and records an
        explicit data gap for every field it does not. Holdings and sector
        weights are normalised to plain Python here so the pure extractor
        (_extract_etf_metadata) stays testable without pandas or a network call.
        Never raises — degrades to an empty/gapped ETFMetadata.
        """
        if yf_ticker is None:
            yf_ticker = await self._yf_ticker(ticker)

        info: dict[str, Any] = {}
        try:
            info = await asyncio.to_thread(lambda: yf_ticker.info) or {}
        except Exception as e:  # noqa: BLE001 - degrade, never crash the pipeline
            logger.warning("ETF .info fetch failed for %s: %s", ticker, e)

        holdings: list[dict[str, Any]] | None = None
        sector_weights: dict[str, Any] | None = None
        try:
            funds_data = await asyncio.to_thread(lambda: yf_ticker.funds_data)
            holdings = self._normalize_top_holdings(funds_data)
            sector_weights = self._normalize_sector_weights(funds_data)
        except Exception as e:  # noqa: BLE001 - holdings/sectors are best-effort
            logger.info("ETF funds_data unavailable for %s: %s", ticker, e)

        return _extract_etf_metadata(ticker, info, holdings, sector_weights)

    @staticmethod
    def _normalize_top_holdings(funds_data: Any) -> list[dict[str, Any]] | None:
        """Best-effort conversion of yfinance funds_data.top_holdings to a list."""
        if funds_data is None:
            return None
        try:
            df = funds_data.top_holdings
        except Exception:
            return None
        if df is None:
            return None
        rows: list[dict[str, Any]] = []
        try:
            for symbol, row in df.iterrows():
                name = ""
                weight = None
                for key in ("Name", "name", "Holding Name"):
                    if key in row.index:
                        name = str(row[key])
                        break
                for key in ("Holding Percent", "% Assets", "weight"):
                    if key in row.index:
                        weight = row[key]
                        break
                rows.append({"symbol": str(symbol), "name": name, "weight": weight})
        except Exception:
            return None
        return rows or None

    @staticmethod
    def _normalize_sector_weights(funds_data: Any) -> dict[str, Any] | None:
        """Best-effort conversion of yfinance funds_data.sector_weightings to a dict."""
        if funds_data is None:
            return None
        try:
            sw = funds_data.sector_weightings
        except Exception:
            return None
        if not sw:
            return None
        try:
            return {str(k): v for k, v in dict(sw).items()}
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Price data
    # ------------------------------------------------------------------

    async def get_price_series(
        self,
        ticker: str,
        period: str = "1y",
        interval: str = "1d",
    ) -> PriceSeries:
        """Fetch OHLCV price series.

        Args:
            ticker: Security ticker.
            period: yfinance period string (1d, 5d, 1mo, 3mo, 6mo, 1y, 2y, 5y, 10y, max).
            interval: Bar interval (1d, 1wk, 1mo).

        Returns:
            PriceSeries with computed summary stats.
        """
        ticker = _sanitize_ticker(ticker)

        # Prices are served by the declared cascade (see
        # _cascade_download); the serving step is stamped on the
        # series and labeled next to the price.
        cache_key = f"prices:cascade:{ticker}:{period}:{interval}"
        cached = self._cache.get(cache_key)
        if cached:
            return PriceSeries.model_validate(cached)

        df, source = await self._cascade_download(
            ticker, period=period, interval=interval
        )

        if df.empty:
            logger.warning("No price data returned for %s (period=%s)", ticker, period)
            return PriceSeries(
                ticker=ticker,
                data=[],
                period_start=date.today(),
                period_end=date.today(),
                data_source=source,
            )

        # Handle multi-level columns from yfinance
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        # Minor-unit quote currencies (GBp/ZAc/ILA): the cascade's
        # bars are in the minor unit — normalize to the major unit so
        # prices share a unit with statements and per-share figures.
        factor = await self._quote_factor(ticker)
        if factor != 1:
            for col in ("Open", "High", "Low", "Close", "Adj Close"):
                if col in df.columns:
                    df[col] = df[col] / factor

        data_points: list[PriceData] = []
        for idx, row in df.iterrows():
            dt = idx.date() if hasattr(idx, "date") else idx
            o = _safe_float(row.get("Open"))
            h = _safe_float(row.get("High"))
            l_ = _safe_float(row.get("Low"))
            c = _safe_float(row.get("Close"))
            ac = _safe_float(row.get("Adj Close", row.get("Close")))
            v = _safe_int(row.get("Volume"))

            if c is not None:
                data_points.append(
                    PriceData(
                        date=dt,
                        open=o or c,
                        high=h or c,
                        low=l_ or c,
                        close=c,
                        adj_close=ac or c,
                        volume=v or 0,
                    )
                )

        if not data_points:
            return PriceSeries(
                ticker=ticker,
                data=[],
                period_start=date.today(),
                period_end=date.today(),
                data_source=source,
            )

        # Compute summary stats — O(n) single pass where possible
        closes = [p.adj_close for p in data_points]
        volumes = [p.volume for p in data_points]
        current = closes[-1]
        high_52w = max(p.high for p in data_points[-252:]) if len(data_points) >= 1 else current
        low_52w = min(p.low for p in data_points[-252:]) if len(data_points) >= 1 else current

        # Average volumes
        avg_vol_30 = (
            float(np.mean(volumes[-30:])) if len(volumes) >= 30 else float(np.mean(volumes))
        )
        avg_vol_90 = (
            float(np.mean(volumes[-90:])) if len(volumes) >= 90 else float(np.mean(volumes))
        )

        # YTD return
        year_start = date(data_points[-1].date.year, 1, 1)
        ytd_start_price = next(
            (p.adj_close for p in data_points if p.date >= year_start), closes[0]
        )
        ytd_return = (current - ytd_start_price) / ytd_start_price if ytd_start_price else 0.0

        # 1Y return
        if len(closes) >= 252:
            ret_1y = (current - closes[-252]) / closes[-252] if closes[-252] else 0.0
        elif len(closes) >= 2:
            ret_1y = (current - closes[0]) / closes[0] if closes[0] else 0.0
        else:
            ret_1y = 0.0

        series = PriceSeries(
            ticker=ticker,
            data=data_points,
            period_start=data_points[0].date,
            period_end=data_points[-1].date,
            current_price=current,
            price_52w_high=high_52w,
            price_52w_low=low_52w,
            avg_volume_30d=avg_vol_30,
            avg_volume_90d=avg_vol_90,
            ytd_return=ytd_return,
            total_return_1y=ret_1y,
            data_source=source,
        )

        self._cache.put(cache_key, series.model_dump(mode="json"))
        return series

    # ------------------------------------------------------------------
    # Company profile (from yfinance .info)
    # ------------------------------------------------------------------

    async def get_company_profile(self, ticker: str) -> CompanyProfile:
        """Fetch company profile from yfinance.

        This is richer than SEC for market data fields (market cap, EV, etc.)
        but SEC is authoritative for legal/filing data.
        """
        ticker = _sanitize_ticker(ticker)

        cache_key = f"profile:{ticker}"
        cached = self._cache.get(cache_key)
        if cached:
            return CompanyProfile.model_validate(cached)

        yf_ticker = await self._yf_ticker(ticker)
        info = await asyncio.to_thread(lambda: yf_ticker.info)

        if not info:
            raise ValueError(f"No data returned from yfinance for '{ticker}'")

        # Resolution guard: reject symbols that do not map to a real listed
        # security. yfinance returns a sparse dict for unknown tickers (no
        # name, no price), which previously fell through to a *fabricated*
        # report (name defaulted to the raw ticker). A real equity/ETF —
        # including international listings such as RY.TO — always has at least
        # a name or a market price, so require one before proceeding.
        _name = info.get("longName") or info.get("shortName")
        _price_fields = (
            "regularMarketPrice",
            "currentPrice",
            "previousClose",
            "regularMarketPreviousClose",
            "open",
            "navPrice",
            "bid",
            "ask",
        )
        _has_price = any(_safe_float(info.get(f)) not in (None, 0) for f in _price_fields)
        if not _name and not _has_price:
            raise ValueError(
                f"Could not resolve ticker '{ticker}' to a listed security "
                f"(no company name or market price returned). "
                f"Check the symbol and try again."
            )

        # Determine security type
        quote_type = info.get("quoteType", "EQUITY").upper()
        is_etf = quote_type == "ETF"

        profile = CompanyProfile(
            ticker=ticker,
            name=info.get("longName") or info.get("shortName") or ticker,
            security_type=SecurityType.ETF if is_etf else SecurityType.EQUITY,
            sector=info.get("sector", ""),
            industry=info.get("industry", ""),
            market_cap=_safe_decimal(info.get("marketCap")),
            enterprise_value=_safe_decimal(info.get("enterpriseValue")),
            employees=_safe_int(info.get("fullTimeEmployees")),
            country=info.get("country", ""),
            exchange=info.get("exchange", ""),
            # The profile speaks the MAJOR currency (GBP, not GBp):
            # statements, market cap and info rate fields are already
            # major-unit, and prices are normalized to match.
            currency=_major_currency(info.get("currency")),
            description=info.get("longBusinessSummary", ""),
            website=info.get("website", ""),
        )

        self._cache.put(cache_key, profile.model_dump(mode="json"))
        return profile

    # ------------------------------------------------------------------
    # Symbol / name search (v0.3.0 Slice A.4)
    # ------------------------------------------------------------------

    async def search_symbols(self, query: str, max_results: int = 8) -> list[SymbolMatch]:
        """Resolve a name or symbol to candidate listings via yfinance search.

        Thin wrapper over yfinance's Search; the safe-confirm disambiguation lives
        in research_analyst.resolver. Returns [] on any lookup failure (no silent
        exception leaks). Each match's market/currency is enriched from the ticker
        suffix via the market registry. v0.3.0 Slice A.4.
        """
        q = (query or "").strip()
        if not q:
            return []

        def _search() -> list[dict[str, Any]]:
            import yfinance as yf

            try:
                s = yf.Search(q, max_results=max_results, enable_fuzzy_query=True)
            except TypeError:
                s = yf.Search(q)
            except Exception:
                return []
            try:
                return list(getattr(s, "quotes", []) or [])
            except Exception:
                return []

        raw = await asyncio.to_thread(_search)
        out: list[SymbolMatch] = []
        for r in raw:
            sym = str(r.get("symbol") or "").strip().upper()
            if not sym:
                continue
            mkt = markets.resolve(sym)
            out.append(
                SymbolMatch(
                    symbol=sym,
                    name=r.get("longname")
                    or r.get("shortname")
                    or r.get("longName")
                    or r.get("shortName")
                    or "",
                    exchange=r.get("exchDisp") or r.get("exchange") or "",
                    quote_type=str(r.get("quoteType") or r.get("typeDisp") or "").upper(),
                    market=mkt.code,
                    market_name=mkt.name,
                    currency=mkt.currency,
                    score=float(r.get("score") or 0.0),
                )
            )
        return out

    # ------------------------------------------------------------------
    # Analyst estimates
    # ------------------------------------------------------------------

    async def get_analyst_estimates(self, ticker: str) -> AnalystEstimates:
        """Fetch analyst consensus estimates from yfinance."""
        ticker = _sanitize_ticker(ticker)

        cache_key = f"estimates:{ticker}"
        cached = self._cache.get(cache_key)
        if cached:
            return AnalystEstimates.model_validate(cached)

        yf_ticker = await self._yf_ticker(ticker)
        info = await asyncio.to_thread(lambda: yf_ticker.info)

        # Analyst targets are quoted in the listing's quote currency —
        # the minor unit where applicable (verified: HSBA.L targets
        # bracket the pence price). Normalize like the price series.
        factor = await self._quote_factor(ticker)
        estimates = AnalystEstimates(
            target_price_mean=_scale(_safe_float(info.get("targetMeanPrice")), factor),
            target_price_median=_scale(_safe_float(info.get("targetMedianPrice")), factor),
            target_price_high=_scale(_safe_float(info.get("targetHighPrice")), factor),
            target_price_low=_scale(_safe_float(info.get("targetLowPrice")), factor),
            num_analysts=_safe_int(info.get("numberOfAnalystOpinions")) or 0,
            recommendation_mean=_safe_float(info.get("recommendationMean")),
            eps_estimate_current_year=_safe_float(info.get("epsCurrentYear")),
            eps_estimate_next_year=_safe_float(info.get("epsForward")),
            revenue_estimate_current_year=_safe_decimal(info.get("revenueEstimate")),
            earnings_growth_5y=_safe_float(info.get("earningsQuarterlyGrowth")),
        )

        self._cache.put(cache_key, estimates.model_dump(mode="json"))
        return estimates

    # ------------------------------------------------------------------
    # Institutional holders
    # ------------------------------------------------------------------

    async def get_institutional_holders(self, ticker: str) -> list[InstitutionalHolder]:
        """Fetch top institutional holders."""
        ticker = _sanitize_ticker(ticker)

        cache_key = f"inst_holders:{ticker}"
        cached = self._cache.get(cache_key)
        if cached:
            return [InstitutionalHolder.model_validate(h) for h in cached]

        yf_ticker = await self._yf_ticker(ticker)
        try:
            holders_df = await asyncio.to_thread(lambda: yf_ticker.institutional_holders)
        except Exception as e:
            logger.warning("Could not fetch institutional holders for %s: %s", ticker, e)
            return []

        if holders_df is None or holders_df.empty:
            return []

        holders: list[InstitutionalHolder] = []
        for _, row in holders_df.iterrows():
            holders.append(
                InstitutionalHolder(
                    holder_name=str(row.get("Holder", "")),
                    shares=_safe_int(row.get("Shares")) or 0,
                    value=_safe_decimal(row.get("Value")),
                    pct_held=_safe_float(row.get("% Out")),
                    date_reported=(
                        row["Date Reported"].date() if pd.notna(row.get("Date Reported")) else None
                    ),
                )
            )

        data = [h.model_dump(mode="json") for h in holders]
        self._cache.put(cache_key, data)
        return holders

    # ------------------------------------------------------------------
    # Financials from yfinance (supplement to SEC XBRL)
    # ------------------------------------------------------------------

    async def get_financials(self, ticker: str) -> list[FinancialStatement]:
        """Fetch annual financials from yfinance as a supplement/fallback to SEC.

        yfinance provides pre-computed ratios and cleaner data for recent periods.
        SEC XBRL is authoritative; use this to fill gaps.
        """
        ticker = _sanitize_ticker(ticker)

        cache_key = f"yf_financials:{ticker}"
        cached = self._cache.get(cache_key)
        if cached:
            return [FinancialStatement.model_validate(f) for f in cached]

        yf_ticker = await self._yf_ticker(ticker)

        try:
            income = await asyncio.to_thread(lambda: yf_ticker.financials)
            balance = await asyncio.to_thread(lambda: yf_ticker.balance_sheet)
            cashflow = await asyncio.to_thread(lambda: yf_ticker.cashflow)
        except Exception as e:
            logger.warning("Could not fetch yfinance financials for %s: %s", ticker, e)
            return []

        statements: list[FinancialStatement] = []

        if income is not None and not income.empty:
            for col in income.columns:
                period_date = col.date() if hasattr(col, "date") else None
                fy_label = f"FY{period_date.year}" if period_date else str(col)

                # Helper to pull row value safely
                def _row(df: pd.DataFrame | None, key: str) -> Any:
                    if df is None or df.empty or key not in df.index:
                        return None
                    val = df.loc[key, col] if col in df.columns else None
                    return val if pd.notna(val) else None

                # yfinance row labels drift across versions; take the first
                # non-null among the known aliases.
                def _first(df: pd.DataFrame | None, *keys: str) -> Any:
                    for key in keys:
                        v = _row(df, key)
                        if v is not None:
                            return v
                    return None

                revenue = _safe_decimal(_row(income, "Total Revenue"))
                gross_profit = _safe_decimal(_row(income, "Gross Profit"))
                op_income = _safe_decimal(_row(income, "Operating Income"))
                ebitda = _safe_decimal(_row(income, "EBITDA"))
                net_income = _safe_decimal(_row(income, "Net Income"))
                eps = _safe_float(_row(income, "Diluted EPS"))
                ebit = (
                    _safe_decimal(_first(income, "EBIT", "Earnings Before Interest and Taxes"))
                    or op_income
                )

                # Expense lines are stored as positive magnitudes on the model
                # (mirroring the engine's StatementSeries contract); yfinance
                # reports them as negative outflows, so normalize here.
                def _magnitude(v: Decimal | None) -> Decimal | None:
                    return abs(v) if v is not None else None

                interest_expense = _magnitude(
                    _safe_decimal(
                        _first(
                            income,
                            "Interest Expense",
                            "Total Interest Expense",
                            "Interest Expense Net",
                        )
                    )
                )
                tax_expense = _magnitude(
                    _safe_decimal(_first(income, "Tax Provision", "Income Tax Expense"))
                )
                sga = _magnitude(
                    _safe_decimal(
                        _first(
                            income,
                            "Selling General And Administrative",
                            "Selling General and Administrative",
                            "Selling, General and Administrative",
                        )
                    )
                )
                dep_amort = _magnitude(
                    _safe_decimal(
                        _first(
                            income, "Depreciation And Amortization", "Depreciation & Amortization"
                        )
                    )
                    or _safe_decimal(
                        _first(
                            cashflow,
                            "Depreciation And Amortization",
                            "Depreciation & Amortization",
                        )
                    )
                )
                shares_basic = _safe_int(
                    _first(income, "Basic Average Shares", "Basic Shares Outstanding")
                )
                shares_dil = _safe_int(
                    _first(income, "Diluted Average Shares", "Diluted Shares Outstanding")
                )

                total_assets = _safe_decimal(_row(balance, "Total Assets"))
                total_liabilities = _safe_decimal(
                    _row(balance, "Total Liabilities Net Minority Interest")
                )
                total_equity = _safe_decimal(_row(balance, "Stockholders Equity"))
                cash = _safe_decimal(_row(balance, "Cash And Cash Equivalents"))
                total_debt = _safe_decimal(_row(balance, "Total Debt"))
                current_assets = _safe_decimal(
                    _first(balance, "Total Current Assets", "Current Assets")
                )
                current_liabilities = _safe_decimal(
                    _first(balance, "Total Current Liabilities", "Current Liabilities")
                )
                retained_earnings = _safe_decimal(_row(balance, "Retained Earnings"))
                ppe_net = _safe_decimal(
                    _first(
                        balance,
                        "Net PPE",
                        "Net Property, Plant & Equipment",
                        "Net Property, Plant and Equipment",
                    )
                )
                receivables = _safe_decimal(
                    _first(balance, "Net Receivables", "Accounts Receivable")
                )
                inventory = _safe_decimal(_first(balance, "Inventory"))
                accounts_payable = _safe_decimal(
                    _first(balance, "Accounts Payable", "Trade and Other Payables Current")
                )

                op_cf = _safe_decimal(_row(cashflow, "Operating Cash Flow"))
                capex = _safe_decimal(_row(cashflow, "Capital Expenditure"))
                fcf = _safe_decimal(_row(cashflow, "Free Cash Flow"))
                divs = _safe_decimal(_row(cashflow, "Cash Dividends Paid"))
                buybacks = _safe_decimal(_row(cashflow, "Repurchase Of Capital Stock"))

                # Margins
                gm = (
                    float(gross_profit / revenue)
                    if gross_profit and revenue and revenue != 0
                    else None
                )
                om = float(op_income / revenue) if op_income and revenue and revenue != 0 else None
                nm = (
                    float(net_income / revenue) if net_income and revenue and revenue != 0 else None
                )
                em = float(ebitda / revenue) if ebitda and revenue and revenue != 0 else None

                # Ratios
                roe = (
                    float(net_income / total_equity)
                    if net_income and total_equity and total_equity != 0
                    else None
                )
                roa = (
                    float(net_income / total_assets)
                    if net_income and total_assets and total_assets != 0
                    else None
                )
                d_e = (
                    float(total_debt / total_equity)
                    if total_debt and total_equity and total_equity != 0
                    else None
                )

                net_debt = (
                    total_debt - cash if total_debt is not None and cash is not None else None
                )

                statements.append(
                    FinancialStatement(
                        period=fy_label,
                        period_end_date=period_date,
                        is_annual=True,
                        revenue=revenue,
                        gross_profit=gross_profit,
                        operating_income=op_income,
                        ebitda=ebitda,
                        ebit=ebit,
                        net_income=net_income,
                        eps_diluted=eps,
                        shares_outstanding=shares_basic,
                        shares_diluted=shares_dil,
                        interest_expense=interest_expense,
                        tax_expense=tax_expense,
                        sga_expense=sga,
                        depreciation_amortization=dep_amort,
                        gross_margin=gm,
                        operating_margin=om,
                        net_margin=nm,
                        ebitda_margin=em,
                        total_assets=total_assets,
                        total_liabilities=total_liabilities,
                        total_equity=total_equity,
                        cash_and_equivalents=cash,
                        total_debt=total_debt,
                        net_debt=net_debt,
                        current_assets=current_assets,
                        current_liabilities=current_liabilities,
                        retained_earnings=retained_earnings,
                        ppe_net=ppe_net,
                        receivables=receivables,
                        inventory=inventory,
                        accounts_payable=accounts_payable,
                        source="yfinance",
                        operating_cash_flow=op_cf,
                        capex=capex,
                        free_cash_flow=fcf,
                        dividends_paid=divs,
                        share_buybacks=buybacks,
                        roe=roe,
                        roa=roa,
                        debt_to_equity=d_e,
                    )
                )

        data = [s.model_dump(mode="json") for s in statements]
        self._cache.put(cache_key, data)
        return statements

    # ------------------------------------------------------------------
    # Dividend / yield data (v0.1.1)
    # ------------------------------------------------------------------

    async def get_dividend_data(self, ticker: str) -> DividendData:
        """Fetch dividend / yield data from yfinance (.info + .dividends).

        Returns raw figures only — the DividendEngine computes the headline
        yield, payout ratios, safety, and attractiveness from these. Graceful:
        missing fields are left None and never crash the pipeline.
        """
        ticker = _sanitize_ticker(ticker)

        cache_key = f"dividends:{ticker}"
        cached = self._cache.get(cache_key)
        if cached:
            return DividendData.model_validate(cached)

        def _to_date(ts: Any) -> date | None:
            """yfinance returns ex/last dividend dates as UNIX epoch seconds."""
            if ts is None:
                return None
            try:
                f = float(ts)
                if np.isnan(f) or np.isinf(f) or f <= 0:
                    return None
                return datetime.utcfromtimestamp(f).date()
            except (ValueError, TypeError, OverflowError, OSError):
                return None

        yf_ticker = await self._yf_ticker(ticker)
        try:
            info = await asyncio.to_thread(lambda: yf_ticker.info)
        except Exception as e:
            logger.warning("Could not fetch dividend info for %s: %s", ticker, e)
            info = {}
        info = info or {}

        quote_type = str(info.get("quoteType", "EQUITY")).upper()
        is_etf = quote_type == "ETF"
        currency = _major_currency(info.get("currency"))
        # The info current price and the dividend HISTORY are in the
        # quote (minor) unit; yfinance's rate/value fields below
        # (dividendRate, trailingAnnualDividendRate, lastDividendValue)
        # are already major-unit — verified live on HSBA.L — and are
        # deliberately NOT scaled.
        factor = await self._quote_factor(ticker)
        current_price = _scale(
            _safe_float(info.get("currentPrice"))
            or _safe_float(info.get("regularMarketPrice"))
            or _safe_float(info.get("previousClose")),
            factor,
        )

        # Full per-share dividend history
        history: list[DividendPayment] = []
        try:
            div_series = await asyncio.to_thread(lambda: yf_ticker.dividends)
            if div_series is not None and not div_series.empty:
                for idx, val in div_series.items():
                    d = idx.date() if hasattr(idx, "date") else idx
                    amt = _scale(_safe_float(val), factor)
                    if isinstance(d, date) and amt is not None and amt > 0:
                        history.append(DividendPayment(ex_date=d, amount=amt))
        except Exception as e:
            logger.debug("Dividend history unavailable for %s: %s", ticker, e)

        data = DividendData(
            ticker=ticker,
            currency=currency,
            is_etf=is_etf,
            current_price=current_price,
            dividend_rate=_safe_float(info.get("dividendRate")),
            trailing_dividend_rate=_safe_float(info.get("trailingAnnualDividendRate")),
            info_dividend_yield=_safe_float(info.get("dividendYield")),
            info_payout_ratio=_safe_float(info.get("payoutRatio")),
            five_year_avg_yield=_safe_float(info.get("fiveYearAvgDividendYield")),
            etf_ttm_yield=_safe_float(info.get("yield")),
            ex_dividend_date=_to_date(info.get("exDividendDate")),
            last_dividend_value=_safe_float(info.get("lastDividendValue")),
            last_dividend_date=_to_date(info.get("lastDividendDate")),
            history=history,
        )

        self._cache.put(cache_key, data.model_dump(mode="json"))
        return data

    # ------------------------------------------------------------------
    # Peer / competitor lookup
    # ------------------------------------------------------------------

    async def get_sector_peers(self, ticker: str, max_peers: int = 8) -> list[Competitor]:
        """Discover sector peers via a curated sector -> peers map.

        Discovery is deterministic (no network) — it replaces the fragile
        yfinance funds_data.top_holdings lookup that returned empty from
        datacenter IPs (Fly/Render) and left the Competitive/Moat step blank.
        yfinance is used ONLY to enrich each peer's metrics, with retry +
        backoff and per-peer graceful skip.
        """
        peers, _provenance = await self.get_sector_peers_with_provenance(ticker, max_peers)
        return peers

    async def get_sector_peers_with_provenance(
        self, ticker: str, max_peers: int = 8
    ) -> tuple[list[Competitor], PeerSetProvenance]:
        """Like :meth:`get_sector_peers` but also returns peer-set provenance (#67).

        Peers that fail enrichment after retries are reported in
        ``provenance.missing_tickers`` — loudly, never silently dropped.
        """
        ticker = _sanitize_ticker(ticker)

        profile = await self.get_company_profile(ticker)
        if not profile.sector:
            logger.warning("No sector data for %s; cannot discover peers.", ticker)
            return [], PeerSetProvenance(map_version=PEER_MAP_VERSION, map_hash=peer_map_hash())

        peer_tickers = [
            t for t in _sector_peer_candidates(profile.sector, profile.industry) if t != ticker
        ]
        if not peer_tickers:
            logger.info("No curated peer set for sector '%s'", profile.sector)
            return [], PeerSetProvenance(map_version=PEER_MAP_VERSION, map_hash=peer_map_hash())

        attempted = peer_tickers[: max_peers * 2]
        peers: list[Competitor] = []
        failed: list[str] = []

        # Enrich peers in parallel — bounded concurrency, retry + graceful skip.
        sem = asyncio.Semaphore(4)

        async def _fetch_peer(pt: str) -> Competitor | None:
            async with sem:
                for attempt in range(3):
                    try:
                        pp = await self.get_company_profile(pt)
                        info = await self._yf_ticker(pt)
                        yf_info = await asyncio.to_thread(lambda: info.info)

                        # yfinance reports debtToEquity as a percent (e.g. 152.3);
                        # normalize to a ratio so it is comparable to the target's
                        # fundamental debt_to_equity (populated as a ratio by Fix B).
                        de = _safe_float(yf_info.get("debtToEquity"))
                        de_ratio = (de / 100.0) if de is not None else None

                        return Competitor(
                            ticker=pt,
                            name=pp.name,
                            market_cap=pp.market_cap,
                            revenue=_safe_decimal(yf_info.get("totalRevenue")),
                            gross_margin=_safe_float(yf_info.get("grossMargins")),
                            operating_margin=_safe_float(yf_info.get("operatingMargins")),
                            pe_ratio=_safe_float(yf_info.get("trailingPE")),
                            ev_ebitda=_safe_float(yf_info.get("enterpriseToEbitda")),
                            revenue_growth_yoy=_safe_float(yf_info.get("revenueGrowth")),
                            roe=_safe_float(yf_info.get("returnOnEquity")),
                            debt_to_equity=de_ratio,
                            dividend_yield=_safe_float(yf_info.get("trailingAnnualDividendYield")),
                        )
                    except Exception as e:
                        if attempt == 2:
                            logger.debug("Could not fetch peer %s after retries: %s", pt, e)
                            return None
                        await asyncio.sleep(0.5 * (attempt + 1))
                return None

        tasks = [_fetch_peer(pt) for pt in attempted]
        results = await asyncio.gather(*tasks)

        for pt, r in zip(attempted, results):
            if r is not None and len(peers) < max_peers:
                peers.append(r)
            elif r is None:
                failed.append(pt)

        # Issue #67: total deterministic order — market cap descending, ticker
        # ascending as the tie-break, so equal/unknown market caps never depend
        # on sort stability for their relative order.
        peers.sort(key=lambda p: (-float(p.market_cap or 0.0), p.ticker or ""))
        peers = peers[:max_peers]
        resolved = [p.ticker for p in peers]
        missing = [t for t in failed if t not in resolved]

        provenance = PeerSetProvenance(
            map_version=PEER_MAP_VERSION,
            map_hash=peer_map_hash(),
            expected_tickers=attempted,
            resolved_tickers=resolved,
            missing_tickers=missing,
        )
        if missing:
            logger.warning(
                "Peer universe v%s (%s): %d of %d expected peers failed enrichment: %s",
                PEER_MAP_VERSION,
                provenance.map_hash,
                len(resolved),
                len(attempted),
                ", ".join(missing),
            )
        return peers, provenance

    # ------------------------------------------------------------------
    # Macro snapshot
    # ------------------------------------------------------------------

    async def _populate_fred(self, snapshot: MacroSnapshot) -> bool:
        """Populate the macro snapshot from FRED (official data).

        Returns True if at least one field was set. Graceful no-op when the
        key is missing. Series:
          - CPIAUCSL        -> cpi_yoy (YoY from 13 monthly points)
          - A191RL1Q225SBEA -> gdp_growth_latest (real GDP, annualized %)
          - BAMLH0A0HYM2    -> credit_spread_hy (HY OAS %) — RIGHTS-GATED:
            ICE Data Indices series, not cleared for commercial display,
            so the registry gate currently excludes it (debug-logged)
          - T10Y2Y          -> yield_curve_spread / signal
        Every fetch passes the source-registry rights gate
        (fred_series_displayable; unclassified series fail closed).
        cycle_phase is derived from growth + curve.
        """
        api_key = settings.market.fred_api_key
        if not api_key:
            return False
        base = settings.market.fred_base_url
        got = False

        async def _gated(series_id: str, limit: int) -> list[tuple[str, float]]:
            """Fetch one FRED series through the registry rights gate.

            A series with no rights classification — or one flagged
            not-for-commercial-display (e.g. the ICE BofA series) — is
            excluded with a debug log, never silently swapped.
            """
            if not fred_series_displayable(series_id):
                logger.debug(
                    "FRED %s excluded by source-registry rights classification",
                    series_id,
                )
                return []
            return await asyncio.to_thread(_fred_observations, series_id, api_key, base, limit)

        try:
            cpi = await _gated("CPIAUCSL", 14)
            if len(cpi) >= 13 and cpi[12][1]:
                snapshot.cpi_yoy = (cpi[0][1] / cpi[12][1]) - 1.0
                got = True
        except Exception as e:  # pragma: no cover - network
            logger.debug("FRED CPIAUCSL failed: %s", e)

        try:
            gdp = await _gated("A191RL1Q225SBEA", 2)
            if gdp:
                snapshot.gdp_growth_latest = gdp[0][1] / 100.0
                got = True
        except Exception as e:  # pragma: no cover - network
            logger.debug("FRED GDP failed: %s", e)

        try:
            hy = await _gated("BAMLH0A0HYM2", 5)
            if hy:
                snapshot.credit_spread_hy = hy[0][1] / 100.0
                got = True
        except Exception as e:  # pragma: no cover - network
            logger.debug("FRED HY OAS failed: %s", e)

        try:
            curve = await _gated("T10Y2Y", 5)
            if curve:
                spread = curve[0][1] / 100.0
                snapshot.yield_curve_spread = spread
                snapshot.yield_curve_signal = (
                    "inverted" if spread < 0 else ("flat" if spread < 0.002 else "normal")
                )
                got = True
        except Exception as e:  # pragma: no cover - network
            logger.debug("FRED T10Y2Y failed: %s", e)

        if snapshot.gdp_growth_latest is not None:
            g = snapshot.gdp_growth_latest
            inverted = snapshot.yield_curve_spread is not None and snapshot.yield_curve_spread < 0
            if g <= 0:
                snapshot.cycle_phase = "contraction"
            elif inverted:
                snapshot.cycle_phase = "peak"
            else:
                snapshot.cycle_phase = "expansion"
            got = True

        return got

    async def _populate_first_sources(self, snapshot: MacroSnapshot) -> bool:
        """Populate first-source supplements (source registry steps 1-7).

        US Treasury Fiscal Data (average interest rates) and Bank of
        Canada Valet (policy rate, USD/CAD) were wired in step 1; step 2
        adds the ECB Data Portal, Deutsche Bundesbank, Eurostat, and the
        Bank of Japan. All are wired as ADDITIONAL named sources only:
        they fill the snapshot's supplemental fields and append their
        labels to ``supplemental_sources`` (which the orchestrator
        surfaces in the report's source list). They never overwrite the
        FRED/yfinance fields above. Each source degrades independently;
        a failure leaves the fields empty, never zeroed.
        Returns True if at least one source contributed.
        """
        got = False

        try:
            treasury = await TreasuryProvider().get_avg_interest_rates()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("Treasury population failed: %s", e)
            treasury = None
        if treasury is not None and treasury.rates:
            snapshot.treasury_avg_rates = {
                p.security_desc: p.avg_interest_rate_pct / 100.0 for p in treasury.rates
            }
            snapshot.treasury_as_of = treasury.as_of
            snapshot.supplemental_sources.append(
                "US Treasury Fiscal Data (average interest rates)"
            )
            got = True

        try:
            boc = await BankOfCanadaProvider().get_latest_rates()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("Bank of Canada population failed: %s", e)
            boc = None
        if boc is not None:
            if boc.policy_rate_pct is not None:
                snapshot.boc_policy_rate = boc.policy_rate_pct / 100.0
            if boc.usd_cad is not None:
                snapshot.boc_usd_cad = boc.usd_cad
            boc_dates = [d for d in (boc.policy_rate_as_of, boc.usd_cad_as_of) if d is not None]
            if boc_dates:
                snapshot.boc_as_of = max(boc_dates)
            if boc.policy_rate_pct is not None or boc.usd_cad is not None:
                snapshot.supplemental_sources.append(
                    "Bank of Canada Valet (policy rate, USD/CAD)"
                )
                got = True

        # --- Step 2: ECB / Bundesbank / Eurostat / Bank of Japan --------
        try:
            ecb = await EcbProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("ECB population failed: %s", e)
            ecb = None
        if ecb is not None:
            contributed = False
            if ecb.eur_usd is not None:
                snapshot.ecb_eur_usd = ecb.eur_usd
                snapshot.ecb_eur_usd_as_of = ecb.eur_usd_as_of
                contributed = True
            if ecb.deposit_facility_rate_pct is not None:
                snapshot.ecb_deposit_facility_rate = ecb.deposit_facility_rate_pct / 100.0
                snapshot.ecb_deposit_facility_as_of = ecb.deposit_facility_as_of
                contributed = True
            if ecb.hicp_yoy_pct is not None:
                snapshot.ecb_hicp_yoy = ecb.hicp_yoy_pct / 100.0
                snapshot.ecb_hicp_as_of = ecb.hicp_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "ECB Data Portal (EUR/USD reference, deposit facility rate, HICP)"
                )
                got = True

        try:
            bundesbank = await BundesbankProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("Bundesbank population failed: %s", e)
            bundesbank = None
        if bundesbank is not None and bundesbank.bund_10y_yield_pct is not None:
            snapshot.bundesbank_bund_10y_yield = bundesbank.bund_10y_yield_pct / 100.0
            snapshot.bundesbank_bund_10y_as_of = bundesbank.bund_10y_as_of
            snapshot.supplemental_sources.append(
                "Deutsche Bundesbank SDMX (10-year Bund yield)"
            )
            got = True

        try:
            eurostat = await EurostatProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("Eurostat population failed: %s", e)
            eurostat = None
        if eurostat is not None:
            contributed = False
            if eurostat.hicp_yoy_pct is not None:
                snapshot.eurostat_hicp_yoy = eurostat.hicp_yoy_pct / 100.0
                snapshot.eurostat_hicp_as_of = eurostat.hicp_as_of
                contributed = True
            if eurostat.gdp_growth_pct is not None:
                snapshot.eurostat_gdp_growth = eurostat.gdp_growth_pct / 100.0
                snapshot.eurostat_gdp_as_of = eurostat.gdp_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "Eurostat Statistics API (EU HICP, real GDP growth)"
                )
                got = True

        try:
            boj = await BankOfJapanProvider().get_latest_rates()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("Bank of Japan population failed: %s", e)
            boj = None
        if boj is not None:
            contributed = False
            if boj.usd_jpy is not None:
                snapshot.boj_usd_jpy = boj.usd_jpy
                snapshot.boj_usd_jpy_as_of = boj.usd_jpy_as_of
                contributed = True
            if boj.policy_rate_pct is not None:
                snapshot.boj_policy_rate = boj.policy_rate_pct / 100.0
                snapshot.boj_policy_rate_as_of = boj.policy_rate_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "Bank of Japan Time-Series API (USD/JPY, basic discount/loan rate)"
                )
                got = True

        # --- Step 3: EIA spot energy prices (key-gated) ------------------
        try:
            eia = await EiaProvider().get_latest_energy_prices()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("EIA population failed: %s", e)
            eia = None
        if eia is not None:
            contributed = False
            if eia.wti_spot_usd is not None:
                snapshot.eia_wti_spot = eia.wti_spot_usd
                snapshot.eia_wti_as_of = eia.wti_as_of
                contributed = True
            if eia.brent_spot_usd is not None:
                snapshot.eia_brent_spot = eia.brent_spot_usd
                snapshot.eia_brent_as_of = eia.brent_as_of
                contributed = True
            if eia.henry_hub_spot_usd is not None:
                snapshot.eia_henry_hub_spot = eia.henry_hub_spot_usd
                snapshot.eia_henry_hub_as_of = eia.henry_hub_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "EIA Open Data API (WTI, Brent, Henry Hub spot prices)"
                )
                got = True

        # --- Step 4: Banco Central do Brasil (keyless) -------------------
        try:
            bcb = await BcbProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("BCB population failed: %s", e)
            bcb = None
        if bcb is not None:
            contributed = False
            if bcb.selic_target_pct is not None:
                snapshot.bcb_selic_rate = bcb.selic_target_pct / 100.0
                snapshot.bcb_selic_as_of = bcb.selic_as_of
                contributed = True
            if bcb.ipca_12m_pct is not None:
                snapshot.bcb_ipca_yoy = bcb.ipca_12m_pct / 100.0
                snapshot.bcb_ipca_as_of = bcb.ipca_as_of
                contributed = True
            if bcb.usd_brl_ptax is not None:
                snapshot.bcb_usd_brl = bcb.usd_brl_ptax
                snapshot.bcb_usd_brl_as_of = bcb.usd_brl_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "Banco Central do Brasil SGS (Selic target, IPCA, USD/BRL PTAX)"
                )
                got = True

        # --- Step 5: Australian Bureau of Statistics (keyless) -----------
        try:
            abs_macro = await AbsProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("ABS population failed: %s", e)
            abs_macro = None
        if abs_macro is not None:
            contributed = False
            if abs_macro.cpi_yoy_pct is not None:
                snapshot.abs_cpi_yoy = abs_macro.cpi_yoy_pct / 100.0
                snapshot.abs_cpi_as_of = abs_macro.cpi_as_of
                contributed = True
            if abs_macro.unemployment_pct is not None:
                snapshot.abs_unemployment_rate = abs_macro.unemployment_pct / 100.0
                snapshot.abs_unemployment_as_of = abs_macro.unemployment_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "Australian Bureau of Statistics Data API (CPI, unemployment rate)"
                )
                got = True

        # --- Step 6: Philippine Statistics Authority (keyless) -----------
        try:
            psa_macro = await PsaProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("PSA population failed: %s", e)
            psa_macro = None
        if psa_macro is not None:
            contributed = False
            if psa_macro.cpi_yoy_pct is not None:
                snapshot.psa_cpi_yoy = psa_macro.cpi_yoy_pct / 100.0
                snapshot.psa_cpi_as_of = psa_macro.cpi_as_of
                contributed = True
            if psa_macro.unemployment_pct is not None:
                snapshot.psa_unemployment_rate = psa_macro.unemployment_pct / 100.0
                snapshot.psa_unemployment_as_of = psa_macro.unemployment_as_of
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "Philippine Statistics Authority OpenSTAT (CPI, unemployment rate)"
                )
                got = True

        # --- Step 7: Statistics Canada WDS (keyless) ---------------------
        try:
            statcan_macro = await StatCanProvider().get_latest_macro()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("StatCan population failed: %s", e)
            statcan_macro = None
        if statcan_macro is not None:
            contributed = False
            if statcan_macro.cpi_yoy_pct is not None:
                snapshot.statcan_cpi_yoy = statcan_macro.cpi_yoy_pct / 100.0
                snapshot.statcan_cpi_as_of = statcan_macro.cpi_as_of
                contributed = True
            if statcan_macro.unemployment_pct is not None:
                snapshot.statcan_unemployment_rate = (
                    statcan_macro.unemployment_pct / 100.0
                )
                snapshot.statcan_unemployment_as_of = (
                    statcan_macro.unemployment_as_of
                )
                contributed = True
            if contributed:
                snapshot.supplemental_sources.append(
                    "Statistics Canada WDS (CPI, unemployment rate)"
                )
                got = True

        return got

    async def get_macro_snapshot(self) -> MacroSnapshot:
        """Fetch the current macro environment.

        Layered sources:
          - yfinance proxies: ^TNX (10Y yield), ^VIX (volatility)
          - FRED (official): CPI YoY, real GDP, HY credit spread, 10Y-2Y curve
            + derived cycle phase (see _populate_fred; no-op without a key).
        """
        cache_key = "macro_snapshot"
        cached = self._cache.get(cache_key)
        if cached:
            return MacroSnapshot.model_validate(cached)

        snapshot = MacroSnapshot(as_of_date=date.today())

        macro_tickers = {
            "^TNX": "us_10y_yield",
            "^VIX": "vix",
        }

        try:
            import yfinance as yf

            def _make_ticker(symbol: str) -> Any:
                return yf.Ticker(symbol)

            def _history_5d(ticker: Any) -> Any:
                return ticker.history(period="5d")

            for symbol, field in macro_tickers.items():
                try:
                    tk = await asyncio.to_thread(_make_ticker, symbol)
                    hist = await asyncio.to_thread(_history_5d, tk)
                    if hist is not None and not hist.empty:
                        val = _safe_float(hist["Close"].iloc[-1])
                        if field == "us_10y_yield" and val is not None:
                            snapshot.us_10y_yield = val / 100.0 if val > 1 else val
                        elif field == "vix":
                            snapshot.vix = val
                except Exception as e:
                    logger.debug("Macro ticker %s failed: %s", symbol, e)

        except ImportError:
            logger.warning("yfinance not available for macro data")

        # Official macro data from FRED. No-op when RA_MARKET_FRED_API_KEY is
        # unset; the ^TNX/^VIX proxies above still apply. Never raises.
        try:
            await self._populate_fred(snapshot)
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("FRED population failed: %s", e)

        # First-source supplements (registry step 1): US Treasury Fiscal
        # Data + Bank of Canada Valet, as additional named sources only.
        # Never raises; existing fields are never overwritten.
        try:
            await self._populate_first_sources(snapshot)
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("First-source population failed: %s", e)

        self._cache.put(cache_key, snapshot.model_dump(mode="json"))
        return snapshot


def _extract_etf_metadata(
    ticker: str,
    info: dict[str, Any],
    holdings: list[dict[str, Any]] | None = None,
    sector_weights: dict[str, Any] | None = None,
) -> ETFMetadata:
    """Map a yfinance .info dict (plus normalised holdings/sector weights) to
    ETFMetadata. Pure and deterministic — no network, no pandas — so it is
    fully unit-testable. Records an explicit data gap for every absent field.
    """
    info = info or {}
    gaps: list[str] = []

    # Expense ratio: yfinance's two expense fields use DIFFERENT units.
    #   annualReportExpenseRatio -> a fraction (e.g. 0.000945 == 0.0945%)
    #   netExpenseRatio          -> percent-scaled (e.g. 0.0945 == 0.0945%)
    # Normalise both to a fraction so the renderer's ".2%" formatting is correct
    # (treating netExpenseRatio as a fraction overstated fees by 100x).
    expense_ratio = _safe_decimal(info.get("annualReportExpenseRatio"))
    if expense_ratio is None:
        _net = _safe_decimal(info.get("netExpenseRatio"))
        if _net is not None:
            expense_ratio = _net / Decimal("100")
    # Defensive backstop: no real ETF expense ratio exceeds ~5% as a fraction,
    # so a larger value means a percent-scaled number slipped through -> /100.
    if expense_ratio is not None and expense_ratio >= Decimal("0.05"):
        expense_ratio = expense_ratio / Decimal("100")
    if expense_ratio is None:
        gaps.append("Expense ratio unavailable from source.")

    _dy_raw = info.get("yield")
    if _dy_raw is None:
        _dy_raw = info.get("trailingAnnualDividendYield")
    distribution_yield = _safe_decimal(_dy_raw)
    if distribution_yield is None:
        gaps.append("Distribution yield unavailable from source.")

    _aum_raw = info.get("totalAssets")
    if _aum_raw is None:
        _aum_raw = info.get("netAssets")
    aum = _safe_decimal(_aum_raw)
    if aum is None:
        gaps.append("Assets under management unavailable from source.")

    tracking_index = str(info.get("category") or "").strip()
    if not tracking_index:
        gaps.append("Tracking index / category unavailable from source.")

    fund_family = str(info.get("fundFamily") or "").strip()

    top_holdings: list[ETFTopHolding] = []
    for h in holdings or []:
        top_holdings.append(
            ETFTopHolding(
                symbol=str(h.get("symbol") or "").strip(),
                name=str(h.get("name") or "").strip(),
                weight=_safe_decimal(h.get("weight")),
            )
        )
    if not top_holdings:
        gaps.append("Top holdings unavailable from source.")

    normalized_sectors: dict[str, Decimal] = {}
    for sector, weight in (sector_weights or {}).items():
        w = _safe_decimal(weight)
        if w is not None:
            normalized_sectors[str(sector)] = w

    return ETFMetadata(
        ticker=ticker,
        expense_ratio=expense_ratio,
        distribution_yield=distribution_yield,
        aum=aum,
        tracking_index=tracking_index,
        fund_family=fund_family,
        top_holdings=top_holdings,
        sector_weights=normalized_sectors,
        data_gaps=gaps,
    )
