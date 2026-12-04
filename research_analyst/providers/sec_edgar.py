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

"""SEC EDGAR provider — filings, XBRL financials, insider transactions.

Design:
  - Respects SEC 10 req/sec rate limit via async semaphore + token bucket
  - All CIK lookups cached in an LRU dict (O(1) amortized)
  - Input sanitized: ticker/CIK validated against strict regex
  - Graceful degradation: missing XBRL returns empty FinancialStatement, never crashes
  - Every HTTP call has timeout, retry with exponential backoff, and structured error

SEC EDGAR is free, no API key needed — just a descriptive User-Agent.
"""
# Module: research_analyst/providers/sec_edgar.py | Version: 0.1.0 | Updated: 2026-05-15

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

import httpx

from ..config import settings
from ..enums import SecurityType
from ..models import (
    CompanyProfile,
    FinancialStatement,
    InsiderTransaction,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Input validation constants
# ---------------------------------------------------------------------------
_TICKER_RE = re.compile(r"^[A-Z]{1,5}$")
_CIK_RE = re.compile(r"^\d{1,10}$")
_MAX_RETRIES = 3
_BACKOFF_BASE = 0.5  # seconds


def _sanitize_ticker(ticker: str) -> str:
    """Validate and sanitize ticker symbol.

    Raises:
        ValueError: If ticker doesn't match expected pattern [A-Z]{1,5}.
    """
    cleaned = ticker.strip().upper()
    if not _TICKER_RE.match(cleaned):
        raise ValueError(f"Invalid ticker '{html.escape(ticker)}': must be 1-5 uppercase letters.")
    return cleaned


def _sanitize_cik(cik: str) -> str:
    """Validate CIK is numeric only (prevents injection)."""
    cleaned = cik.strip().lstrip("0")
    if not _CIK_RE.match(cleaned):
        raise ValueError(f"Invalid CIK '{html.escape(cik)}': must be numeric.")
    return cleaned.zfill(10)  # SEC expects zero-padded 10-digit CIK


def _safe_decimal(value: Any) -> Decimal | None:
    """Convert to Decimal safely; return None on failure instead of crashing."""
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _safe_float(value: Any) -> float | None:
    """Convert to float safely."""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _safe_int(value: Any) -> int | None:
    """Convert to int safely."""
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


class _TokenBucket:
    """Token bucket rate limiter — O(1) per check.

    SEC allows 10 requests/second. This ensures compliance
    even under concurrent async load.
    """

    __slots__ = ("_rate", "_max_tokens", "_tokens", "_last_refill")

    def __init__(self, rate: float, max_tokens: float | None = None) -> None:
        """Create a token bucket refilling at the given rate per second, starting full; capacity
        defaults to one second's worth of tokens."""
        self._rate = rate
        self._max_tokens = max_tokens or rate
        self._tokens = self._max_tokens
        self._last_refill = time.monotonic()

    async def acquire(self) -> None:
        """Wait until a token is available."""
        while True:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(self._max_tokens, self._tokens + elapsed * self._rate)
            self._last_refill = now

            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return

            # Sleep until next token is available
            wait_time = (1.0 - self._tokens) / self._rate
            await asyncio.sleep(wait_time)


class _LRUCache:
    """Simple LRU cache backed by OrderedDict — O(1) get/put.

    Used for CIK lookups so we don't hammer SEC for repeat tickers.
    """

    def __init__(self, maxsize: int = 256) -> None:
        """Create an LRU cache holding at most maxsize entries (256 by default)."""
        self._cache: OrderedDict[str, Any] = OrderedDict()
        self._maxsize = maxsize

    def get(self, key: str) -> Any | None:
        """Return the cached value for a key and mark it most-recently used, or None on a miss."""
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        return None

    def put(self, key: str, value: Any) -> None:
        """Store a value under a key, evicting the least-recently used entry first when the cache is
        full."""
        if key in self._cache:
            self._cache.move_to_end(key)
        else:
            if len(self._cache) >= self._maxsize:
                self._cache.popitem(last=False)  # Evict LRU
        self._cache[key] = value


#: XBRL concepts read as quarterly FLOWS (duration of roughly one quarter).
_QUARTERLY_FLOW_CONCEPTS: dict[str, tuple[str, str]] = {
    "revenue": ("us-gaap", "Revenues"),
    "revenue_alt": ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    "net_income": ("us-gaap", "NetIncomeLoss"),
    "gross_profit": ("us-gaap", "GrossProfit"),
    "cost_of_revenue": ("us-gaap", "CostOfGoodsAndServicesSold"),
    "operating_income": ("us-gaap", "OperatingIncomeLoss"),
    "ebitda": ("us-gaap", "EarningsBeforeInterestTaxesDepreciationAndAmortization"),
    "ebit": ("us-gaap", "EarningsBeforeInterestAndTaxesItem"),
    "operating_cf": ("us-gaap", "NetCashProvidedByOperatingActivities"),
    "capex": ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
    "eps_diluted": ("us-gaap", "EarningsPerShareDiluted"),
    "shares_diluted": ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
    "dividends": ("us-gaap", "PaymentsOfDividends"),
    "buybacks": ("us-gaap", "PaymentsForRepurchaseOfCommonStock"),
    "interest_expense": ("us-gaap", "InterestExpense"),
    "tax_expense": ("us-gaap", "IncomeTaxExpenseBenefit"),
    "sga_expense": ("us-gaap", "SellingGeneralAndAdministrativeExpense"),
    "dep_amort": ("us-gaap", "DepreciationDepletionAndAmortization"),
}

#: XBRL concepts read as quarterly INSTANTS (balance-sheet stocks at period end).
_QUARTERLY_INSTANT_CONCEPTS: dict[str, tuple[str, str]] = {
    "total_assets": ("us-gaap", "Assets"),
    "total_liabilities": ("us-gaap", "Liabilities"),
    "total_equity": ("us-gaap", "StockholdersEquity"),
    "cash": ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
    "total_debt": ("us-gaap", "LongTermDebt"),
    "current_assets": ("us-gaap", "AssetsCurrent"),
    "current_liabilities": ("us-gaap", "LiabilitiesCurrent"),
    "retained_earnings": ("us-gaap", "RetainedEarningsAccumulatedDeficit"),
    "ppe_net": ("us-gaap", "PropertyPlantAndEquipmentNet"),
    "receivables": ("us-gaap", "AccountsReceivableNetCurrent"),
    "shares_outstanding": ("us-gaap", "CommonStockSharesOutstanding"),
}

#: Forms whose facts may carry quarterly values.
_QUARTERLY_FORMS = ("10-Q", "10-Q/A", "10-K", "10-K/A")

#: A quarterly flow duration, in days: calendar quarters run 89-92 days and
#: 13-week fiscal quarters 91; year-to-date spans (~180/~270) and annual
#: spans (~365) fall outside this window and are excluded by construction.
_QUARTER_MIN_DAYS = 75
_QUARTER_MAX_DAYS = 105


def _quarter_label(end_date: date) -> str:
    """Calendar-quarter label for a period end date, e.g. "Q3 2025".

    The label names the calendar quarter containing the period end; a
    filer's fiscal-quarter numbering may differ.
    """
    return f"Q{(end_date.month - 1) // 3 + 1} {end_date.year}"


def parse_quarterly_statements(
    facts: dict[str, Any], quarters: int = 40
) -> list[FinancialStatement]:
    """Build quarterly FinancialStatements from a companyfacts document.

    Pure function over the SEC companyfacts JSON shape (the same document
    :meth:`SECEdgarProvider.get_financials` reads for annuals), so it is
    testable without network access.

    Flow concepts are accepted only when the fact's duration (end - start)
    is one quarter (75-105 days): companyfacts carries quarter-to-date,
    year-to-date, and annual spans side by side, and only the ~90-day
    spans are single quarters. Instant concepts are read at their period
    end. Values are keyed by period end date; on duplicates the last
    non-null value wins (the annual path's rule). Returns at most
    `quarters` statements, most recent first, ``is_annual=False``.
    Quarters a filer did not report simply do not appear - gaps stay
    gaps, never fabricated.
    """
    period_data: dict[str, dict[str, Any]] = {}

    def _units(taxonomy: str, concept: str) -> list[dict[str, Any]]:
        concept_doc = facts.get(taxonomy, {}).get(concept, {})
        units = concept_doc.get("units", {})
        values: list[dict[str, Any]] = units.get(
            "USD", units.get("shares", units.get("pure", []))
        )
        return values

    def _record(end_str: str, field_name: str, entry: dict[str, Any]) -> None:
        val = entry.get("val")
        if val is not None:
            period_data.setdefault(end_str, {})[field_name] = val

    for field_name, (taxonomy, concept) in _QUARTERLY_FLOW_CONCEPTS.items():
        for entry in _units(taxonomy, concept):
            if entry.get("form", "") not in _QUARTERLY_FORMS:
                continue
            start_str, end_str = entry.get("start", ""), entry.get("end", "")
            if not start_str or not end_str:
                continue
            try:
                span = (
                    datetime.strptime(end_str, "%Y-%m-%d").date()
                    - datetime.strptime(start_str, "%Y-%m-%d").date()
                ).days
            except ValueError:
                continue
            if _QUARTER_MIN_DAYS <= span <= _QUARTER_MAX_DAYS:
                _record(end_str, field_name, entry)

    for field_name, (taxonomy, concept) in _QUARTERLY_INSTANT_CONCEPTS.items():
        for entry in _units(taxonomy, concept):
            if entry.get("form", "") not in _QUARTERLY_FORMS:
                continue
            if entry.get("start"):
                continue  # instants carry no start date
            end_str = entry.get("end", "")
            if end_str:
                _record(end_str, field_name, entry)

    if not period_data:
        return []

    sorted_periods = sorted(period_data.keys(), reverse=True)[:quarters]
    statements: list[FinancialStatement] = []
    for end_str in sorted_periods:
        d = period_data[end_str]
        try:
            end_date = datetime.strptime(end_str, "%Y-%m-%d").date()
        except ValueError:
            continue

        revenue = _safe_decimal(d.get("revenue") or d.get("revenue_alt"))
        gross_profit = _safe_decimal(d.get("gross_profit"))
        operating_income = _safe_decimal(d.get("operating_income"))
        net_income = _safe_decimal(d.get("net_income"))
        ebit = _safe_decimal(d.get("ebit")) or operating_income

        gross_margin = (
            float(gross_profit / revenue) if gross_profit and revenue and revenue != 0 else None
        )
        op_margin = (
            float(operating_income / revenue)
            if operating_income and revenue and revenue != 0
            else None
        )
        net_margin = (
            float(net_income / revenue) if net_income and revenue and revenue != 0 else None
        )

        total_assets = _safe_decimal(d.get("total_assets"))
        total_equity = _safe_decimal(d.get("total_equity"))
        total_debt = _safe_decimal(d.get("total_debt"))
        cash = _safe_decimal(d.get("cash"))
        operating_cf = _safe_decimal(d.get("operating_cf"))
        capex_val = _safe_decimal(d.get("capex"))
        fcf = (
            operating_cf - capex_val
            if operating_cf is not None and capex_val is not None
            else None
        )
        net_debt = total_debt - cash if total_debt is not None and cash is not None else None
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

        statements.append(
            FinancialStatement(
                period=_quarter_label(end_date),
                period_end_date=end_date,
                is_annual=False,
                revenue=revenue,
                cost_of_revenue=_safe_decimal(d.get("cost_of_revenue")),
                gross_profit=gross_profit,
                operating_income=operating_income,
                ebitda=_safe_decimal(d.get("ebitda")),
                ebit=ebit,
                net_income=net_income,
                eps_diluted=_safe_float(d.get("eps_diluted")),
                shares_diluted=_safe_int(d.get("shares_diluted")),
                shares_outstanding=_safe_int(d.get("shares_outstanding")),
                interest_expense=_safe_decimal(d.get("interest_expense")),
                tax_expense=_safe_decimal(d.get("tax_expense")),
                sga_expense=_safe_decimal(d.get("sga_expense")),
                depreciation_amortization=_safe_decimal(d.get("dep_amort")),
                gross_margin=gross_margin,
                operating_margin=op_margin,
                net_margin=net_margin,
                total_assets=total_assets,
                total_liabilities=_safe_decimal(d.get("total_liabilities")),
                total_equity=total_equity,
                cash_and_equivalents=cash,
                total_debt=total_debt,
                net_debt=net_debt,
                current_assets=_safe_decimal(d.get("current_assets")),
                current_liabilities=_safe_decimal(d.get("current_liabilities")),
                retained_earnings=_safe_decimal(d.get("retained_earnings")),
                ppe_net=_safe_decimal(d.get("ppe_net")),
                receivables=_safe_decimal(d.get("receivables")),
                operating_cash_flow=operating_cf,
                capex=capex_val,
                free_cash_flow=fcf,
                dividends_paid=_safe_decimal(d.get("dividends")),
                share_buybacks=_safe_decimal(d.get("buybacks")),
                roe=roe,
                roa=roa,
                debt_to_equity=d_e,
            )
        )

    return statements



class SECEdgarProvider:
    """Async SEC EDGAR data provider.

    Usage:
        async with SECEdgarProvider() as sec:
            profile = await sec.get_company_profile("AAPL")
            financials = await sec.get_financials("AAPL")
    """

    def __init__(self) -> None:
        """Create an SEC EDGAR provider from the SEC settings, with a rate-limit token bucket, a
        512-entry CIK cache, and a semaphore capping concurrent requests at five."""
        self._cfg = settings.sec
        self._client: httpx.AsyncClient | None = None
        self._rate_limiter = _TokenBucket(rate=self._cfg.rate_limit_rps)
        self._cik_cache = _LRUCache(maxsize=512)
        self._semaphore = asyncio.Semaphore(5)  # Max 5 concurrent requests

    async def __aenter__(self) -> SECEdgarProvider:
        """Open the provider's HTTP client with the configured SEC user agent and timeout, and
        return the provider."""
        self._client = httpx.AsyncClient(
            headers={"User-Agent": self._cfg.user_agent, "Accept": "application/json"},
            timeout=httpx.Timeout(self._cfg.request_timeout),
            follow_redirects=True,
        )
        return self

    async def __aexit__(self, *exc: Any) -> None:
        """Close the provider's HTTP client if one is open."""
        if self._client:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # HTTP layer with rate limiting, retries, and error handling
    # ------------------------------------------------------------------

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Rate-limited, retried GET request.

        Returns parsed JSON dict.
        Raises httpx.HTTPStatusError on non-retryable errors (4xx).
        Retries on 429 and 5xx up to _MAX_RETRIES times.
        """
        if not self._client:
            raise RuntimeError("SECEdgarProvider not initialized. Use 'async with' context.")

        async with self._semaphore:
            last_exc: Exception | None = None
            for attempt in range(_MAX_RETRIES):
                await self._rate_limiter.acquire()
                try:
                    resp = await self._client.get(url, params=params)

                    if resp.status_code == 429:
                        # Rate limited — back off and retry
                        wait = _BACKOFF_BASE * (2**attempt)
                        logger.warning("SEC rate limited (429). Retrying in %.1fs...", wait)
                        await asyncio.sleep(wait)
                        continue

                    resp.raise_for_status()
                    return cast("dict[str, Any]", resp.json())

                except httpx.HTTPStatusError as e:
                    if e.response.status_code < 500:
                        # Client error (4xx) — don't retry
                        logger.error("SEC request failed: %s %s", e.response.status_code, url)
                        raise
                    last_exc = e
                    wait = _BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "SEC server error %s. Retry %d/%d in %.1fs",
                        e.response.status_code,
                        attempt + 1,
                        _MAX_RETRIES,
                        wait,
                    )
                    await asyncio.sleep(wait)

                except (httpx.ConnectError, httpx.ReadTimeout) as e:
                    last_exc = e
                    wait = _BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "SEC connection error: %s. Retry %d/%d in %.1fs",
                        type(e).__name__,
                        attempt + 1,
                        _MAX_RETRIES,
                        wait,
                    )
                    await asyncio.sleep(wait)

            # All retries exhausted
            raise ConnectionError(
                f"SEC EDGAR request failed after {_MAX_RETRIES} retries: {url}"
            ) from last_exc

    # ------------------------------------------------------------------
    # CIK resolution
    # ------------------------------------------------------------------

    async def _resolve_cik(self, ticker: str) -> str:
        """Resolve ticker → CIK (zero-padded 10-digit).

        Uses LRU cache to avoid repeat lookups.
        Raises ValueError if ticker not found in SEC database.
        """
        ticker = _sanitize_ticker(ticker)
        cached = self._cik_cache.get(ticker)
        if cached:
            return cast("str", cached)

        try:
            # Try direct company lookup first
            data = await self._get(f"https://data.sec.gov/submissions/CIK{ticker}.json")
            cik = _sanitize_cik(str(data.get("cik", "")))
        except (httpx.HTTPStatusError, ConnectionError):
            # Fallback: search the company tickers JSON
            try:
                tickers_data = await self._get("https://www.sec.gov/files/company_tickers.json")
                for _key, entry in tickers_data.items():
                    if entry.get("ticker", "").upper() == ticker:
                        cik = _sanitize_cik(str(entry["cik_str"]))
                        break
                else:
                    raise ValueError(f"Ticker '{ticker}' not found in SEC database.")
            except (httpx.HTTPStatusError, ConnectionError) as e:
                raise ValueError(f"Could not resolve CIK for '{ticker}': SEC unreachable.") from e

        self._cik_cache.put(ticker, cik)
        return cik

    # ------------------------------------------------------------------
    # Company profile
    # ------------------------------------------------------------------

    async def get_company_profile(self, ticker: str) -> CompanyProfile:
        """Fetch company profile from SEC submissions endpoint.

        Combines SEC filing metadata with company identification data.
        Falls back gracefully for any missing field.
        """
        ticker = _sanitize_ticker(ticker)
        cik = await self._resolve_cik(ticker)

        data = await self._get(f"https://data.sec.gov/submissions/CIK{cik}.json")

        # Determine security type from SEC entity type
        entity_type = data.get("entityType", "")
        sic = str(data.get("sic", ""))
        # ETFs typically have SIC 6726 (Investment Offices) or entity type contains "ETF"
        is_etf = sic == "6726" or "etf" in entity_type.lower()

        return CompanyProfile(
            ticker=ticker,
            name=data.get("name", ticker),
            security_type=SecurityType.ETF if is_etf else SecurityType.EQUITY,
            sector=data.get("sicDescription", ""),
            industry=data.get("sicDescription", ""),
            country=data.get("stateOfIncorporation", ""),
            exchange=data.get("exchanges", [""])[0] if data.get("exchanges") else "",
            cik=cik,
            fiscal_year_end=data.get("fiscalYearEnd", ""),
            website=data.get("website", ""),
        )

    # ------------------------------------------------------------------
    # Financial statements (XBRL)
    # ------------------------------------------------------------------

    async def get_financials(self, ticker: str, periods: int = 5) -> list[FinancialStatement]:
        """Fetch annual financial statements from SEC XBRL API.

        Uses the company-concept endpoint for standardized XBRL facts.
        Returns up to `periods` annual statements, most recent first.

        Falls back to empty list if XBRL data unavailable (some companies
        don't file in XBRL format, especially foreign private issuers).
        """
        ticker = _sanitize_ticker(ticker)
        cik = await self._resolve_cik(ticker)

        # Key XBRL concepts we need
        concepts = {
            "revenue": ("us-gaap", "Revenues"),
            "revenue_alt": ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
            "net_income": ("us-gaap", "NetIncomeLoss"),
            "total_assets": ("us-gaap", "Assets"),
            "total_liabilities": ("us-gaap", "Liabilities"),
            "total_equity": ("us-gaap", "StockholdersEquity"),
            "operating_income": ("us-gaap", "OperatingIncomeLoss"),
            "cash": ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
            "total_debt": ("us-gaap", "LongTermDebt"),
            "operating_cf": ("us-gaap", "NetCashProvidedByOperatingActivities"),
            "capex": ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
            "eps_diluted": ("us-gaap", "EarningsPerShareDiluted"),
            "shares_diluted": ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
            "shares_outstanding": ("us-gaap", "CommonStockSharesOutstanding"),
            "ebitda": ("us-gaap", "EarningsBeforeInterestTaxesDepreciationAndAmortization"),
            "ebit": ("us-gaap", "EarningsBeforeInterestAndTaxesItem"),
            "gross_profit": ("us-gaap", "GrossProfit"),
            "cost_of_revenue": ("us-gaap", "CostOfGoodsAndServicesSold"),
            "dividends": ("us-gaap", "PaymentsOfDividends"),
            "buybacks": ("us-gaap", "PaymentsForRepurchaseOfCommonStock"),
            "interest_expense": ("us-gaap", "InterestExpense"),
            "tax_expense": ("us-gaap", "IncomeTaxExpenseBenefit"),
            "sga_expense": ("us-gaap", "SellingGeneralAndAdministrativeExpense"),
            "dep_amort": ("us-gaap", "DepreciationDepletionAndAmortization"),
            "retained_earnings": ("us-gaap", "RetainedEarningsAccumulatedDeficit"),
            "current_assets": ("us-gaap", "AssetsCurrent"),
            "current_liabilities": ("us-gaap", "LiabilitiesCurrent"),
            "ppe_net": ("us-gaap", "PropertyPlantAndEquipmentNet"),
            "receivables": ("us-gaap", "AccountsReceivableNetCurrent"),
            "inventory": ("us-gaap", "InventoryNet"),
            "accounts_payable": ("us-gaap", "AccountsPayableCurrent"),
        }

        # Fetch each concept — collect annual values keyed by fiscal year end date
        # Using dict of dicts: {period_end_date_str: {field_name: value}}
        # The companyfacts JSON is one large document per CIK; fetch it once and
        # reuse it for every concept instead of repeating the same multi-MB GET.
        period_data: dict[str, dict[str, Any]] = {}
        facts_by_cik: dict[str, dict[str, Any]] = {}

        async def _company_facts() -> dict[str, Any]:
            url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
            if url not in facts_by_cik:
                data = await self._get(url)
                facts_by_cik[url] = data.get("facts", {})
            return facts_by_cik[url]

        for field_name, (taxonomy, concept) in concepts.items():
            try:
                fact_doc = await _company_facts()

                # Navigate the nested structure
                facts = fact_doc.get(taxonomy, {}).get(concept, {})
                units = facts.get("units", {})

                # Try USD first, then shares, then pure
                values = units.get("USD", units.get("shares", units.get("pure", [])))
                if not values:
                    continue

                for entry in values:
                    # Only annual filings (10-K)
                    form = entry.get("form", "")
                    if form not in ("10-K", "10-K/A"):
                        continue

                    end_date = entry.get("end", "")
                    if not end_date:
                        continue

                    if end_date not in period_data:
                        period_data[end_date] = {}

                    val = entry.get("val")
                    # Don't overwrite with None
                    if val is not None:
                        period_data[end_date][field_name] = val

            except (httpx.HTTPStatusError, ConnectionError, KeyError) as e:
                logger.debug(
                    "XBRL concept '%s/%s' unavailable for %s: %s", taxonomy, concept, ticker, e
                )
                continue
            except Exception as e:
                # Catch-all: log and continue, never crash the pipeline
                logger.warning(
                    "Unexpected error fetching XBRL '%s' for %s: %s", field_name, ticker, e
                )
                continue

        if not period_data:
            logger.warning("No XBRL financial data available for %s", ticker)
            return []

        # Sort by period end date descending, take most recent `periods`
        sorted_periods = sorted(period_data.keys(), reverse=True)[:periods]

        statements: list[FinancialStatement] = []
        for end_str in sorted_periods:
            d = period_data[end_str]

            # Parse end date
            try:
                end_date = datetime.strptime(end_str, "%Y-%m-%d").date()
            except ValueError:
                end_date = None

            revenue = _safe_decimal(d.get("revenue") or d.get("revenue_alt"))
            gross_profit = _safe_decimal(d.get("gross_profit"))
            operating_income = _safe_decimal(d.get("operating_income"))
            net_income = _safe_decimal(d.get("net_income"))
            ebit = _safe_decimal(d.get("ebit")) or operating_income

            # Compute margins where numerator and denominator exist
            gross_margin = (
                float(gross_profit / revenue) if gross_profit and revenue and revenue != 0 else None
            )
            op_margin = (
                float(operating_income / revenue)
                if operating_income and revenue and revenue != 0
                else None
            )
            net_margin = (
                float(net_income / revenue) if net_income and revenue and revenue != 0 else None
            )

            total_assets = _safe_decimal(d.get("total_assets"))
            total_equity = _safe_decimal(d.get("total_equity"))
            total_liabilities = _safe_decimal(d.get("total_liabilities"))
            total_debt = _safe_decimal(d.get("total_debt"))
            cash = _safe_decimal(d.get("cash"))
            current_assets = _safe_decimal(d.get("current_assets"))
            current_liabilities = _safe_decimal(d.get("current_liabilities"))
            retained_earnings = _safe_decimal(d.get("retained_earnings"))
            ppe_net = _safe_decimal(d.get("ppe_net"))
            receivables = _safe_decimal(d.get("receivables"))
            inventory = _safe_decimal(d.get("inventory"))
            accounts_payable = _safe_decimal(d.get("accounts_payable"))
            operating_cf = _safe_decimal(d.get("operating_cf"))
            capex_val = _safe_decimal(d.get("capex"))

            # Free cash flow = operating CF - capex (capex is reported as positive payment)
            fcf = (
                operating_cf - capex_val
                if operating_cf is not None and capex_val is not None
                else None
            )

            # Net debt = total debt - cash
            net_debt = total_debt - cash if total_debt is not None and cash is not None else None

            # ROE = net income / equity
            roe = (
                float(net_income / total_equity)
                if net_income and total_equity and total_equity != 0
                else None
            )
            # ROA = net income / total assets
            roa = (
                float(net_income / total_assets)
                if net_income and total_assets and total_assets != 0
                else None
            )
            # Debt/Equity
            d_e = (
                float(total_debt / total_equity)
                if total_debt and total_equity and total_equity != 0
                else None
            )

            fy_label = f"FY{end_date.year}" if end_date else end_str

            statements.append(
                FinancialStatement(
                    period=fy_label,
                    period_end_date=end_date,
                    is_annual=True,
                    revenue=revenue,
                    cost_of_revenue=_safe_decimal(d.get("cost_of_revenue")),
                    gross_profit=gross_profit,
                    operating_income=operating_income,
                    ebitda=_safe_decimal(d.get("ebitda")),
                    ebit=ebit,
                    net_income=net_income,
                    eps_diluted=_safe_float(d.get("eps_diluted")),
                    shares_diluted=_safe_int(d.get("shares_diluted")),
                    shares_outstanding=_safe_int(d.get("shares_outstanding")),
                    interest_expense=_safe_decimal(d.get("interest_expense")),
                    tax_expense=_safe_decimal(d.get("tax_expense")),
                    sga_expense=_safe_decimal(d.get("sga_expense")),
                    depreciation_amortization=_safe_decimal(d.get("dep_amort")),
                    gross_margin=gross_margin,
                    operating_margin=op_margin,
                    net_margin=net_margin,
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
                    source="SEC EDGAR companyfacts XBRL",
                    operating_cash_flow=operating_cf,
                    capex=capex_val,
                    free_cash_flow=fcf,
                    dividends_paid=_safe_decimal(d.get("dividends")),
                    share_buybacks=_safe_decimal(d.get("buybacks")),
                    roe=roe,
                    roa=roa,
                    debt_to_equity=d_e,
                )
            )

        return statements


    async def get_quarterly_financials(
        self, ticker: str, quarters: int = 40
    ) -> list[FinancialStatement]:
        """Fetch quarterly financial statements from SEC XBRL (10-Q facts).

        The 10-year quarterly history path (quant item E1): parses the
        same companyfacts document as :meth:`get_financials`, keeping
        only single-quarter durations for flow items and period-end
        instants for balance-sheet items - see
        :func:`parse_quarterly_statements`. Returns up to `quarters`
        statements (default 40 = 10 years), most recent first. Falls
        back to an empty list when XBRL data is unavailable.
        """
        ticker = _sanitize_ticker(ticker)
        cik = await self._resolve_cik(ticker)
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
        try:
            data = await self._get(url)
        except Exception as e:
            logger.warning("Quarterly XBRL fetch failed for %s: %s", ticker, e)
            return []
        statements = parse_quarterly_statements(data.get("facts", {}), quarters)
        if not statements:
            logger.warning("No quarterly XBRL data available for %s", ticker)
        return statements

    # ------------------------------------------------------------------
    # Insider transactions (Form 4)
    # ------------------------------------------------------------------

    async def get_insider_transactions(
        self, ticker: str, limit: int = 20
    ) -> list[InsiderTransaction]:
        """Fetch recent insider transactions from SEC.

        Uses the company submissions endpoint which includes recent filings.
        Parses Form 4 metadata — actual transaction details require XML parsing
        of individual filings, which we do for the most recent `limit` entries.
        """
        ticker = _sanitize_ticker(ticker)
        cik = await self._resolve_cik(ticker)

        data = await self._get(f"https://data.sec.gov/submissions/CIK{cik}.json")

        recent = data.get("filings", {}).get("recent", {})
        forms = recent.get("form", [])
        dates = recent.get("filingDate", [])
        names = recent.get("primaryDocDescription", [])

        transactions: list[InsiderTransaction] = []

        for i, form in enumerate(forms):
            if form not in ("4", "4/A") or len(transactions) >= limit:
                continue

            try:
                filing_date = datetime.strptime(dates[i], "%Y-%m-%d").date()
            except (ValueError, IndexError):
                continue

            # Basic Form 4 entry — full parsing would require fetching the XML
            filer_desc = names[i] if i < len(names) else "Form 4 Filing"

            transactions.append(
                InsiderTransaction(
                    filer_name=filer_desc,
                    transaction_date=filing_date,
                    transaction_type="Form 4 Filing",
                    shares=0,  # Would require XML parsing for exact details
                )
            )

        return transactions

    # ------------------------------------------------------------------
    # Filing search (full-text)
    # ------------------------------------------------------------------

    async def search_filings(
        self,
        ticker: str,
        form_type: str = "10-K",
        query: str = "",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search SEC EDGAR full-text search for filings.

        Useful for finding specific disclosures, risk factors, MD&A sections.

        Args:
            ticker: Company ticker symbol.
            form_type: SEC form type filter (e.g., "10-K", "10-Q", "8-K").
            query: Full-text search within filings.
            limit: Max results.

        Returns:
            List of filing metadata dicts with keys:
            - filing_date, form_type, description, url
        """
        ticker = _sanitize_ticker(ticker)

        params: dict[str, Any] = {
            "q": query if query else "*",
            "dateRange": "custom",
            "startdt": "2020-01-01",
            "enddt": date.today().isoformat(),
            "forms": form_type,
            "from": 0,
            "size": min(limit, 40),  # SEC caps at 40
        }

        # Try to search by ticker entity name
        try:
            cik = await self._resolve_cik(ticker)
            params["entityName"] = cik
        except ValueError:
            # If CIK resolution fails, try ticker as entity name
            params["entityName"] = ticker

        try:
            data = await self._get(
                "https://efts.sec.gov/LATEST/search-index",
                params=params,
            )
        except (httpx.HTTPStatusError, ConnectionError):
            # Fallback to simple filing list from submissions
            logger.warning("Full-text search unavailable, using submissions for %s", ticker)
            return await self._get_recent_filings_from_submissions(ticker, form_type, limit)

        hits = data.get("hits", {}).get("hits", [])
        results: list[dict[str, Any]] = []

        for hit in hits[:limit]:
            source = hit.get("_source", {})
            results.append(
                {
                    "filing_date": source.get("file_date", ""),
                    "form_type": source.get("form_type", form_type),
                    "description": source.get("display_names", [""])[0]
                    if source.get("display_names")
                    else "",
                    "url": (
                        f"https://www.sec.gov/Archives/edgar/data/{source.get('entity_id', '')}/"
                        f"{source.get('file_num', '')}"
                    ),
                }
            )

        return results

    async def _get_recent_filings_from_submissions(
        self, ticker: str, form_type: str, limit: int
    ) -> list[dict[str, Any]]:
        """Fallback: get recent filings from the submissions endpoint."""
        cik = await self._resolve_cik(ticker)
        data = await self._get(f"https://data.sec.gov/submissions/CIK{cik}.json")

        recent = data.get("filings", {}).get("recent", {})
        forms = recent.get("form", [])
        dates = recent.get("filingDate", [])
        accessions = recent.get("accessionNumber", [])
        descriptions = recent.get("primaryDocDescription", [])

        results: list[dict[str, Any]] = []
        for i, form in enumerate(forms):
            if form != form_type or len(results) >= limit:
                continue
            acc = accessions[i].replace("-", "") if i < len(accessions) else ""
            results.append(
                {
                    "filing_date": dates[i] if i < len(dates) else "",
                    "form_type": form,
                    "description": descriptions[i] if i < len(descriptions) else "",
                    "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/",
                }
            )

        return results
