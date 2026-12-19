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

"""FastAPI web server - REST API + static file serving for the browser UI.

Security:
  - CORS restricted to configured origins
  - Input validation via Pydantic (automatic)
  - Rate limiting on research endpoints (simple token bucket)
  - Request size limits enforced by uvicorn
  - No file uploads, no arbitrary code execution
  - All error responses are structured JSON (no stack traces in production)
  - CSP headers to prevent XSS

Endpoints:
  POST /api/research         - Run research pipeline, return structured response
  POST /mcp                  - MCP tools surface (streamable HTTP, JSON-RPC 2.0)
  GET  /api/health           - Health check
  GET  /                     - Serve browser UI (static files)
"""
# Module: research_analyst/server.py | Version: 0.1.1 | Updated: 2026-06-03

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import subprocess
import time
import uuid
from collections import OrderedDict, deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from . import __version__
from .api_models import (
    CompareAPIRequest,
    CompareAPIResponse,
    QuantAPIResponse,
    QuantDupontPayload,
    QuantExpectedValuePayload,
    ResearchAPIRequest,
    ResearchAPIResponse,
    ResolveAPIRequest,
    ResolveAPIResponse,
)
from .comparative import MAX_TICKERS, MIN_TICKERS, ComparativeOrchestrator
from .config import settings
from .diagnostics import (
    BUNDLE_SECTIONS,
    DEVELOPER_EMAIL,
    CrashRecorder,
    build_bundle,
    configured_secret_values,
    scrub_secrets,
    send_mailto,
    send_subject,
)
from .disclaimer import DISCLAIMER_FULL, DISCLAIMER_SHORT, DISCLAIMER_VERSION
from .entitlements import (
    API_ACCESS,
    KEY_KIND_CUSTOMER,
    KEY_KIND_INTERNAL,
    RA_PRO,
    APIKeyRecord,
    KeyStore,
    MeteringRecorder,
    WhiteLabelProfile,
    has_entitlement,
    is_internal,
)
from .enums import ReportType
from .exporters import ts_definitions, xml_from_dict
from .models import ResearchRequest
from .orchestrator import ResearchOrchestrator
from .providers.market_data import MarketDataProvider
from .providers.sec_edgar import SECEdgarProvider
from .quant_export import quant_csv, quant_pdf
from .quant_scenarios import (
    MAX_QUANT_SCENARIOS_PER_KEY,
    QuantScenarioStore,
    quant_scenario_public,
)
from .report_export import embed_card_html, research_csv, research_pdf
from .reports.comparative_renderer import render_html, render_markdown
from .scenarios import MAX_SCENARIOS_PER_KEY, ScenarioStore, scenario_public
from .stripe_billing import (
    PLANS,
    GrantStore,
    claim_grant,
    create_checkout_session,
    handle_event,
    verify_signature,
)
from .telemetry import TelemetryRecorder
from .watchlists import MAX_WATCHLIST_TICKERS_PER_KEY, WatchlistStore, watch_entry_public

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Deploy marker (commit identity)
# ---------------------------------------------------------------------------

_BUILD_COMMIT_CACHE: str | None = None


def _build_commit() -> str:
    """Short commit SHA of the running code, for the deploy marker.

    Resolution order: ``RA_BUILD_COMMIT`` env var (deterministic builds),
    then ``git rev-parse --short HEAD`` from the repository root, then
    ``unknown``. Best-effort and cached once per process — never raises.
    """
    global _BUILD_COMMIT_CACHE
    if _BUILD_COMMIT_CACHE is not None:
        return _BUILD_COMMIT_CACHE
    commit = os.environ.get("RA_BUILD_COMMIT")
    if not commit:
        try:
            repo_root = Path(__file__).resolve().parents[1]
            out = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if out.returncode == 0:
                commit = out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            commit = None
    _BUILD_COMMIT_CACHE = commit or "unknown"
    return _BUILD_COMMIT_CACHE


# ---------------------------------------------------------------------------
# Content negotiation (typed-export layer)
# ---------------------------------------------------------------------------

SUPPORTED_FORMATS = {"json", "xml", "markdown", "html", "ts", "csv", "pdf"}

_ACCEPT_MAP: dict[str, str] = {
    "application/json": "json",
    "application/xml": "xml",
    "text/xml": "xml",
    "text/markdown": "markdown",
    "text/html": "html",
    "text/typescript": "ts",
    "application/typescript": "ts",
    "text/csv": "csv",
    "application/pdf": "pdf",
    "*/*": "json",
}


def negotiate_format(fmt: str | None, accept_header: str) -> str:
    """Resolve the output format from ?format= or the Accept header."""
    if fmt:
        f = fmt.lower()
        if f not in SUPPORTED_FORMATS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported format {fmt!r}. Allowed: {', '.join(sorted(SUPPORTED_FORMATS))}."
                ),
            )
        return f
    if accept_header:
        for part in accept_header.split(","):
            media = part.split(";")[0].strip().lower()
            if media in _ACCEPT_MAP:
                return _ACCEPT_MAP[media]
    return "json"


def _render_payload(
    data: dict[str, Any],
    fmt: str,
    root: str,
    *,
    markdown: str | None = None,
    html: str | None = None,
    csv_text: str | None = None,
    pdf_bytes: bytes | None = None,
    download_name: str | None = None,
) -> Response:
    """Render a typed payload dict in the negotiated format."""
    if fmt == "json":
        return JSONResponse(data)
    if fmt == "xml":
        return Response(content=xml_from_dict(data, root), media_type="application/xml")
    if fmt == "markdown":
        if markdown is None:
            raise HTTPException(
                status_code=400, detail="markdown is not available for this endpoint."
            )
        return Response(content=markdown, media_type="text/markdown")
    if fmt == "html":
        if html is None:
            raise HTTPException(status_code=400, detail="html is not available for this endpoint.")
        return Response(content=html, media_type="text/html")
    if fmt == "ts":
        return Response(content=ts_definitions(), media_type="text/typescript")
    if fmt == "csv":
        # F1.6: export of our analysis tables — never source data.
        if csv_text is None:
            raise HTTPException(status_code=400, detail="csv is not available for this endpoint.")
        headers = {}
        if download_name:
            headers["Content-Disposition"] = f'attachment; filename="{download_name}.csv"'
        return Response(content=csv_text, media_type="text/csv", headers=headers)
    if fmt == "pdf":
        if pdf_bytes is None:
            raise HTTPException(status_code=400, detail="pdf is not available for this endpoint.")
        headers = {}
        if download_name:
            headers["Content-Disposition"] = f'attachment; filename="{download_name}.pdf"'
        return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)
    raise HTTPException(status_code=400, detail=f"Unsupported format {fmt!r}.")


# ---------------------------------------------------------------------------
# Rate limiter (per-IP, simple token bucket)
# ---------------------------------------------------------------------------


class _IPRateLimiter:
    """Per-IP rate limiter using token bucket. O(1) per check."""

    def __init__(self, rate: float = 2.0, burst: int = 5) -> None:
        """Create a per-IP token-bucket rate limiter refilling at rate tokens per second with the
        given burst size, tracking at most 10,000 IPs."""
        self._rate = rate
        self._burst = burst
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._max_ips = 10_000

    def allow(self, ip: str) -> bool:
        """Decide whether one request from an IP may proceed: refill its token bucket by elapsed
        time and spend one token when available; the least-recently used IP bucket is evicted at
        capacity."""
        now = time.monotonic()
        if ip in self._buckets:
            tokens, last = self._buckets[ip]
            elapsed = now - last
            tokens = min(self._burst, tokens + elapsed * self._rate)
            self._buckets.move_to_end(ip)
        else:
            tokens = float(self._burst)
            if len(self._buckets) >= self._max_ips:
                self._buckets.popitem(last=False)
        if tokens >= 1.0:
            self._buckets[ip] = (tokens - 1.0, now)
            return True
        self._buckets[ip] = (tokens, now)
        return False


# Per-key rate caps for the keyed analysis-API lane (Stream B / F1.2),
# from the adopted flavors: same tools every tier, volume is the
# difference. Keys with api.access but no plan get the Pro cap. The
# "unlimited" plan (Director-issued keys, 2026-12-14) maps to None:
# no per-minute cap — the same None-means-no-limit convention as
# monthly_call_allowance on the key record.
_PLAN_RATE_CAPS_PER_MIN: dict[str, int | None] = {
    "api_pro": 60,
    "api_team": 300,
    "unlimited": None,
}
_DEFAULT_KEY_RATE_CAP_PER_MIN = 60


class _KeyRateLimiter:
    """Per-API-key request-rate cap (sliding 60-second window).

    In-memory by design: the cap is a burst guard, not a billing
    counter — billing truth lives in MeteringRecorder.
    """

    def __init__(self) -> None:
        """Create a per-key sliding-window rate limiter with no hits recorded yet."""
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key_id: str, cap_per_minute: int) -> bool:
        """Decide whether one request under a key may proceed: drop hits older than 60 seconds, then
        allow while the key's hits in the window stay below its per-minute cap."""
        now = time.monotonic()
        window = self._hits.setdefault(key_id, deque())
        while window and now - window[0] > 60.0:
            window.popleft()
        if len(window) >= cap_per_minute:
            return False
        window.append(now)
        return True


# ---------------------------------------------------------------------------
# Response models (defined in api_models.py — the typed-export source of truth)
# ---------------------------------------------------------------------------

__all__ = [
    "ResearchAPIRequest",
    "ResearchAPIResponse",
    "CompareAPIRequest",
    "CompareAPIResponse",
    "ResolveAPIRequest",
    "ResolveAPIResponse",
]


# Lazily-built singleton so the endpoint stays cheap to import and tests can
# override it via FastAPI dependency_overrides.
_comparative_orchestrator: ComparativeOrchestrator | None = None


def get_comparative_orchestrator() -> ComparativeOrchestrator:
    """FastAPI dependency returning a shared ComparativeOrchestrator."""
    global _comparative_orchestrator
    if _comparative_orchestrator is None:
        _comparative_orchestrator = ComparativeOrchestrator()
    return _comparative_orchestrator


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def _eod_cache_expiry(cached_at: datetime, ttl_seconds: int) -> datetime:
    """When a cached report stops being servable (#66 EOD cadence).

    The owner's freshness design: reports refresh on the end-of-day
    cadence — a cached entry is served only until the next US market
    close (16:00 America/New_York) after it was generated, so the first
    reader after each close gets data as of that close. The configured
    TTL remains as an outer cap, whichever boundary comes first.
    Weekends are skipped; exchange holidays are not modelled (the TTL
    cap and the report's own SLA staleness warning bound that case).
    """
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    local = cached_at.astimezone(et)
    close = local.replace(hour=16, minute=0, second=0, microsecond=0)
    if local >= close:
        close += timedelta(days=1)
    while close.weekday() >= 5:  # Saturday/Sunday -> next weekday close
        close += timedelta(days=1)
    return min(close.astimezone(UTC), cached_at + timedelta(seconds=ttl_seconds))


def stamp_cache_hit(cached: ResearchAPIResponse, cached_at: datetime) -> ResearchAPIResponse:
    """Stamp a cache hit with freshness metadata and re-render markdown (#66).

    The markdown is re-rendered so the reader-visible freshness header
    reflects the actual cache age — never the generation-time copy.
    """
    resp = cached.model_copy(deep=True)
    meta = resp.metadata
    meta.cache_hit = True
    meta.cached_at_utc = cached_at
    age_days = (datetime.now(UTC) - cached_at).total_seconds() / 86400
    # EOD data goes stale after ~2 days (weekends/holidays excepted by the
    # TTL refresh); surface it loudly instead of silently.
    if age_days > 2:
        meta.sla_state = "stale"
        meta.stale_warning = (
            f"This report was generated from data as of {meta.data_as_of or 'an unknown date'} "
            f"({age_days:.0f} days ago). Quotes may not reflect the latest trading session."
        )
    else:
        meta.sla_state = "fresh"
    resp.reports_markdown = [r.to_markdown(metadata=meta) for r in resp.reports]
    return resp


def create_app(
    orchestrator: ResearchOrchestrator | None = None,
    rate_limiter: _IPRateLimiter | None = None,
    key_store: KeyStore | None = None,
    metering: MeteringRecorder | None = None,
    grant_store: GrantStore | None = None,
    telemetry: TelemetryRecorder | None = None,
    scenario_store: ScenarioStore | None = None,
    watchlist_store: WatchlistStore | None = None,
    crash_recorder: CrashRecorder | None = None,
    quant_scenario_store: QuantScenarioStore | None = None,
) -> FastAPI:
    """Build the Research Analyst FastAPI application: CORS and gzip middleware, security headers,
    and all API routes wired to the given (or default) orchestrator, rate limiter, key store,
    metering, grant, telemetry, scenario, watchlist, and crash-recorder and quant-scenario
    stores."""
    app = FastAPI(
        title="Research Analyst",
        description="Institutional-grade equity and ETF research agent.",
        version=__version__,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
    )

    # --- Middleware ---
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.server.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-RA-Key", "X-RA-Admin-Key"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=500)

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        # The F1.6 embed card opts into framing via a marker header;
        # it is consumed here and never leaves the service. Every
        # other response keeps the full deny-by-default posture.
        embed = response.headers.get("x-ra-frame-policy") == "embed"
        if embed:
            del response.headers["x-ra-frame-policy"]
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not embed:
            response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.plot.ly https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline'; "
            "font-src 'self'; "
            "img-src 'self' data:; "
            "connect-src 'self' https://ra.devinfo.dev https://ra.aimlds.org"
        )
        if embed:
            csp += "; frame-ancestors *"
        response.headers["Content-Security-Policy"] = csp
        return response

    # --- Rate limiter (injectable so tests can widen the window) ---
    rate_limiter = rate_limiter or _IPRateLimiter(rate=0.5, burst=3)

    # --- Orchestrator (injectable so tests can stub the pipeline) ---
    orchestrator = orchestrator or ResearchOrchestrator()

    # --- API keys, metering, white-label (injectable for tests) ---
    if key_store is None and settings.billing.api_keys_file:
        key_store = KeyStore(settings.billing.api_keys_file)
    if grant_store is None and (
        settings.billing.stripe_secret_key or settings.billing.stripe_webhook_secret
    ):
        grants_path = settings.billing.stripe_grants_file
        if not grants_path and settings.billing.api_keys_file:
            grants_path = str(Path(settings.billing.api_keys_file).parent / "stripe_grants.json")
        grant_store = GrantStore(grants_path or None)
    if metering is None:
        metering_path = settings.billing.metering_file
        if not metering_path and settings.billing.api_keys_file:
            metering_path = str(
                Path(settings.billing.api_keys_file).parent / "metering.json"
            )
        metering = MeteringRecorder(path=metering_path or None)
    if telemetry is None:
        telemetry_dir = settings.telemetry.directory
        if not telemetry_dir and settings.billing.api_keys_file:
            telemetry_dir = str(Path(settings.billing.api_keys_file).parent)
        telemetry = TelemetryRecorder(
            directory=telemetry_dir or None,
            retention_days=settings.telemetry.retention_days,
        )
    if scenario_store is None and key_store is not None:
        # Saved scenarios need key identity; without a key store the
        # feature stays dormant (503), like the billing endpoints.
        scenarios_path = settings.billing.scenarios_file
        if not scenarios_path and settings.billing.api_keys_file:
            scenarios_path = str(
                Path(settings.billing.api_keys_file).parent / "scenarios.json"
            )
        scenario_store = ScenarioStore(path=scenarios_path or None)
    if watchlist_store is None and key_store is not None:
        # Watchlists need key identity, exactly like scenarios;
        # without a key store the feature stays dormant (503).
        watchlists_path = settings.billing.watchlists_file
        if not watchlists_path and settings.billing.api_keys_file:
            watchlists_path = str(
                Path(settings.billing.api_keys_file).parent / "watchlists.json"
            )
        watchlist_store = WatchlistStore(path=watchlists_path or None)
    # --- Crash capture (ship-evidence standard, 2026-11-30) ---
    # The app writes its own failure record before it dies: unhandled
    # route exceptions land via the exception handler below, and the
    # process hooks catch interpreter/thread failures. Records persist
    # beside the other state files; configured secret values are
    # scrubbed from record text before it is written.
    if crash_recorder is None:
        crash_dir = settings.diagnostics.directory
        if not crash_dir and telemetry.directory is not None:
            crash_dir = str(telemetry.directory)
        if not crash_dir and settings.billing.api_keys_file:
            crash_dir = str(Path(settings.billing.api_keys_file).parent)
        crash_recorder = CrashRecorder(
            directory=crash_dir or None,
            retention_days=settings.diagnostics.retention_days,
            version=__version__,
            commit=_build_commit(),
            secret_values=configured_secret_values(settings),
        )
    crash_recorder.install_hooks()
    app.state.crash_recorder = crash_recorder
    app.state.started_at = datetime.now(UTC)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Record an unhandled route exception as a crash record, then answer 500 — the failure is
        on the record before the response leaves."""
        request.app.state.crash_recorder.record_exception(
            type(exc),
            exc,
            exc.__traceback__,
            route=_route_template(request),
            method=request.method,
            origin="request",
        )
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})

    if quant_scenario_store is None and key_store is not None:
        # Saved quant scenarios need key identity, exactly like
        # scenarios; without a key store the feature stays dormant (503).
        quant_scenarios_path = settings.billing.quant_scenarios_file
        if not quant_scenarios_path and settings.billing.api_keys_file:
            quant_scenarios_path = str(
                Path(settings.billing.api_keys_file).parent / "quant_scenarios.json"
            )
        quant_scenario_store = QuantScenarioStore(path=quant_scenarios_path or None)
    app.state.quant_scenario_store = quant_scenario_store
    app.state.watchlist_store = watchlist_store
    app.state.key_store = key_store
    app.state.grant_store = grant_store
    app.state.metering = metering
    app.state.telemetry = telemetry
    app.state.scenario_store = scenario_store
    app.state.key_rate_limiter = _KeyRateLimiter()
    app.state.white_label = WhiteLabelProfile(
        org_name=settings.billing.white_label_org_name,
        prepared_on_url=settings.billing.white_label_prepared_on_url,
        footer_note=settings.billing.white_label_footer_note,
        show_support_link=settings.billing.white_label_show_support_link,
        accent_color=settings.billing.white_label_accent_color,
    )

    def _key_record(request: Request) -> APIKeyRecord | None:
        """Verify X-RA-Key against the key store. Returns record or None.

        The raw key is never logged or persisted.
        """
        store = request.app.state.key_store
        if store is None:
            return None
        return cast("APIKeyRecord | None", store.verify(request.headers.get("x-ra-key", "")))

    def _meter(request: Request, endpoint: str) -> None:
        record = _key_record(request)
        key_id = record.key_id if record else "anonymous"
        # The stamp (§6): an internal key's usage is recorded in the
        # internal metering bucket — never the customer bucket, so it
        # can never debit an allowance or enter a customer aggregation.
        kind = record.kind if record else KEY_KIND_CUSTOMER
        request.app.state.metering.record(key_id, endpoint, kind=kind)

    # --- Telemetry (Stream C): first-party, on-box, aggregates only ---
    # Content rules live in telemetry.py: route template only (never a
    # raw path with ids, never the query string), key RECORD id only
    # (never the raw key), no IP addresses in any form.

    def _route_template(request: Request) -> str:
        route = request.scope.get("route")
        path = getattr(route, "path", None)
        return str(path) if path else "unmatched"

    def _telemetry_key_id(request: Request) -> str:
        if not request.headers.get("x-ra-key"):
            return "anonymous"
        record = _key_record(request)
        return record.key_id if record else "invalid"

    @app.middleware("http")
    async def telemetry_middleware(request: Request, call_next: Any) -> Any:
        recorder = request.app.state.telemetry
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as e:
            recorder.record_error(_route_template(request), type(e).__name__)
            raise
        recorder.record_request(
            route=_route_template(request),
            method=request.method,
            status=response.status_code,
            duration_ms=(time.perf_counter() - start) * 1000,
            key_id=_telemetry_key_id(request),
        )
        return response

    def _key_system_configured() -> bool:
        """True when this deployment is configured with a key system:
        legacy paid keys (RA_BILLING_PAID_KEYS) or a KeyStore file
        (RA_BILLING_API_KEYS_FILE). The hosted deployment always is; a
        bare local run is not, and keeps the local posture."""
        return bool(settings.billing.paid_keys or settings.billing.api_keys_file)

    def _require_api_key(request: Request) -> None:
        """Legacy paid-keys overlay for the metered endpoints.

        Arms ONLY in legacy paid-keys mode (RA_BILLING_PAID_KEYS set):
        a valid X-RA-Key is then required — a legacy paid key, or a
        KeyStore key carrying the `ra.pro` entitlement (`twf.pro`
        unlocks it via the bundle map). Raises 401 otherwise.

        The keyless closure itself (Director's ruling, 2026-12-14:
        keys everywhere) lives in _api_access_gate, which rejects a
        keyless call whenever a key system is configured. This overlay
        keeps its legacy arming semantics unchanged.
        """
        paid_keys = settings.billing.paid_keys
        if not paid_keys:
            return
        provided = request.headers.get("x-ra-key", "")
        if provided in paid_keys:
            return
        record = _key_record(request)
        if record is not None and has_entitlement(record, RA_PRO):
            return
        raise HTTPException(
            status_code=401,
            detail="Provide a valid X-RA-Key header to use this endpoint.",
        )

    def _api_access_gate(request: Request) -> None:
        """Keyed lane for the analysis API (Stream B / F1.2).

        No X-RA-Key header -> 401 whenever a key system is configured
        (Director's ruling, 2026-12-14: keys everywhere — a trial is a
        key with an allowance, never a keyless tier). A keyless call is
        admitted only when no key system is configured at all: a bare
        local run has nothing to verify a key against, and the ruling
        binds the hosted surfaces. A legacy paid key passes as before.
        A presented KeyStore key governs by its own entitlements:

        - invalid or revoked key -> 401
        - valid key without `api.access` -> 403 (app tiers are app-only)
        - valid key with `api.access` -> per-key rate cap (429) and,
          when the key carries a monthly allowance, the month's served
          calls must be under it (429). Allowance counts SERVED calls:
          a call our pipeline fails is never billed to the customer.
        """
        provided = request.headers.get("x-ra-key", "")
        if not provided:
            if _key_system_configured():
                raise HTTPException(
                    status_code=401,
                    detail="Provide a valid X-RA-Key header to use this endpoint.",
                )
            return
        if provided in settings.billing.paid_keys:
            return
        record = _key_record(request)
        if record is None:
            raise HTTPException(
                status_code=401, detail="The API key provided is not valid."
            )
        if not has_entitlement(record, API_ACCESS):
            raise HTTPException(
                status_code=403,
                detail="This API key does not include API access.",
            )
        cap = _PLAN_RATE_CAPS_PER_MIN.get(
            record.plan or "", _DEFAULT_KEY_RATE_CAP_PER_MIN
        )
        if cap is not None and not request.app.state.key_rate_limiter.allow(
            record.key_id, cap
        ):
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded for this API key. Slow down and retry.",
            )
        # Internal keys (§6) skip the toll entirely: no allowance is
        # consulted and nothing is debited. Every other check — auth,
        # entitlement, rate cap — applies to them unchanged.
        if not is_internal(record) and record.monthly_call_allowance is not None:
            used = request.app.state.metering.month_total(record.key_id)
            if used >= record.monthly_call_allowance:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Monthly API call allowance reached for this key. "
                        "It resets on the 1st of next month (UTC)."
                    ),
                )

    # --- Market data (symbol/name resolution) ---
    market_provider = MarketDataProvider()

    # --- Report cache (Issue #66: TTL-bound, staleness-visible) ---
    # Entries are (response, cached_at_utc). A hit past the TTL is treated
    # as a miss and regenerated — a stale report is never silently re-served.
    report_cache: OrderedDict[str, tuple[ResearchAPIResponse, datetime]] = OrderedDict()
    cache_max = settings.server.report_cache_max
    cache_ttl = settings.server.report_cache_ttl_seconds

    def _cache_key(req: ResearchAPIRequest) -> str:
        raw = f"{req.ticker}:{req.report_type}:{req.timeframe}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def _cache_store(ck: str, api_response: ResearchAPIResponse) -> None:
        if len(report_cache) >= cache_max:
            report_cache.popitem(last=False)
        report_cache[ck] = (api_response, datetime.now(UTC))

    # ================================================================
    # API Endpoints
    # ================================================================

    @app.get("/api/disclaimer")
    async def get_disclaimer() -> dict[str, str]:
        return {
            "version": DISCLAIMER_VERSION,
            "full": DISCLAIMER_FULL,
            "short": DISCLAIMER_SHORT,
        }

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        """Health check: service is up + version + commit served (per VERSIONING.md)."""
        return {
            "status": "ok",
            "version": __version__,
            "service": "research-analyst",
            "commit": _build_commit(),
        }

    @app.post("/api/resolve", response_model=ResolveAPIResponse)
    async def resolve_subject_endpoint(
        body: ResolveAPIRequest,
        request: Request,
        format: str | None = Query(default=None),
    ) -> Response:
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        _require_api_key(request)
        _api_access_gate(request)
        from .resolver import resolve_subject

        matches = await market_provider.search_symbols(body.query)
        res = resolve_subject(body.query, matches)
        api_response = ResolveAPIResponse(
            query=res.query,
            status=res.status,
            resolved=res.resolved,
            candidates=res.candidates,
            note=res.note,
        )
        fmt = negotiate_format(format, request.headers.get("accept", ""))
        if fmt in ("markdown", "html"):
            raise HTTPException(status_code=400, detail=f"{fmt} is not available for /api/resolve.")
        _meter(request, "resolve")
        return _render_payload(api_response.model_dump(mode="json"), fmt, "resolution")

    @app.post("/api/research", response_model=ResearchAPIResponse)
    async def run_research(
        body: ResearchAPIRequest,
        request: Request,
        format: str | None = Query(default=None),
    ) -> Response:
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        _require_api_key(request)
        _api_access_gate(request)

        request_id = str(uuid.uuid4())[:8]
        api_response = await _serve_research(body, request_id)

        fmt = negotiate_format(format, request.headers.get("accept", ""))
        if fmt == "html":
            raise HTTPException(
                status_code=400,
                detail="html is not available for /api/research (use markdown).",
            )
        markdown = (
            "\n\n---\n\n".join(api_response.reports_markdown)
            if fmt in ("markdown", "pdf")
            else None
        )
        _meter(request, "research")
        return _render_payload(
            api_response.model_dump(mode="json"),
            fmt,
            "research",
            markdown=markdown,
            csv_text=research_csv(api_response) if fmt == "csv" else None,
            pdf_bytes=research_pdf(api_response) if fmt == "pdf" else None,
            download_name=f"research-{api_response.ticker}" if fmt in ("csv", "pdf") else None,
        )

    async def _serve_research(
        body: ResearchAPIRequest, request_id: str
    ) -> ResearchAPIResponse:
        """Cache-or-run for a research request (shared by /api/research
        and the F1.6 embed card, so both serve the identical report)."""
        ck = _cache_key(body)
        now = datetime.now(UTC)
        cached_entry = report_cache.get(ck)
        if cached_entry is not None:
            cached, cached_at = cached_entry
            age = (now - cached_at).total_seconds()
            if now <= _eod_cache_expiry(cached_at, cache_ttl):
                logger.info("Cache hit for %s (age %.0fs)", body.ticker, age)
                report_cache.move_to_end(ck)
                telemetry.record_cache(True)
                return stamp_cache_hit(cached, cached_at)
            logger.info(
                "Cache entry for %s expired (age %.0fs; EOD boundary or TTL %ds); regenerating",
                body.ticker,
                age,
                cache_ttl,
            )
            del report_cache[ck]
        telemetry.record_cache(False)
        api_response = await _run_research_uncached(body, request_id)
        _cache_store(ck, api_response)
        return api_response

    @app.get("/api/research/embed")
    async def research_embed(
        request: Request,
        ticker: str = Query(..., min_length=1, max_length=20),
    ) -> Response:
        """F1.6 embed card: a compact HTML summary for third-party pages.

        Same gates, same cache, same report as /api/research — the
        card is a view of the analysis, never a separate product.
        Framing is permitted for THIS route only, via the
        X-RA-Frame-Policy marker the security-headers middleware
        honors; every other route keeps X-Frame-Options: DENY.
        """
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        _require_api_key(request)
        _api_access_gate(request)

        body = ResearchAPIRequest(ticker=ticker)
        api_response = await _serve_research(body, str(uuid.uuid4())[:8])
        _meter(request, "embed")
        app_url = (
            settings.billing.white_label_prepared_on_url or "https://ra.aimlds.org"
        )
        return Response(
            content=embed_card_html(api_response, app_url=app_url),
            media_type="text/html",
            headers={"X-RA-Frame-Policy": "embed"},
        )

    # ================================================================
    # Saved scenarios + shareable links (Stream B / F1.5)
    # ================================================================

    def _require_scenario_store(request: Request) -> ScenarioStore:
        store = request.app.state.scenario_store
        if store is None:
            raise HTTPException(
                status_code=503,
                detail="Saved scenarios are not configured (no API key store).",
            )
        return cast("ScenarioStore", store)

    def _require_key_record(request: Request) -> APIKeyRecord:
        record = _key_record(request)
        if record is None:
            raise HTTPException(
                status_code=401,
                detail="Provide a valid X-RA-Key header.",
            )
        return record

    @app.post("/api/scenarios", status_code=201)
    async def create_scenario(body: dict[str, Any], request: Request) -> JSONResponse:
        """Save a named research setup under the caller's key."""
        store = _require_scenario_store(request)
        record = _require_key_record(request)
        name = str(body.get("name", "")).strip()
        if not (1 <= len(name) <= 80):
            raise HTTPException(status_code=400, detail="name must be 1-80 characters.")
        try:
            probe = ResearchAPIRequest(
                ticker=str(body.get("ticker", "")),
                report_type=body.get("report_type"),
                timeframe=str(body.get("timeframe", "1Y")),
                custom_assumptions=body.get("custom_assumptions") or {},
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid scenario: {e}") from e
        scenario = store.create(
            key_id=record.key_id,
            name=name,
            ticker=probe.ticker.upper().strip(),
            report_type=probe.report_type,
            timeframe=probe.timeframe,
            custom_assumptions=probe.custom_assumptions,
        )
        if scenario is None:
            raise HTTPException(
                status_code=400,
                detail=f"Scenario limit reached ({MAX_SCENARIOS_PER_KEY} per key).",
            )
        return JSONResponse(scenario_public(scenario), status_code=201)

    @app.get("/api/scenarios")
    async def list_scenarios(request: Request) -> JSONResponse:
        """The caller's saved scenarios — never anyone else's."""
        store = _require_scenario_store(request)
        record = _require_key_record(request)
        return JSONResponse(
            {"scenarios": [scenario_public(s) for s in store.list_for_key(record.key_id)]}
        )

    @app.delete("/api/scenarios/{scenario_id}")
    async def delete_scenario(scenario_id: str, request: Request) -> JSONResponse:
        """Delete the caller's own scenario; its share link dies with
        it. Foreign and missing ids are the same 404 (no existence
        leak across keys)."""
        store = _require_scenario_store(request)
        record = _require_key_record(request)
        if not store.delete(scenario_id, record.key_id):
            raise HTTPException(status_code=404, detail="Scenario not found.")
        return JSONResponse({"deleted": True, "scenario_id": scenario_id})

    # ================================================================
    # Watchlists (Stream B / F1.7)
    # ================================================================

    def _require_watchlist_store(request: Request) -> WatchlistStore:
        store = request.app.state.watchlist_store
        if store is None:
            raise HTTPException(
                status_code=503,
                detail="Watchlists are not configured (no API key store).",
            )
        return cast("WatchlistStore", store)

    @app.post("/api/watchlist")
    async def add_to_watchlist(body: dict[str, Any], request: Request) -> JSONResponse:
        """Add a ticker to the caller's watchlist (idempotent)."""
        store = _require_watchlist_store(request)
        record = _require_key_record(request)
        try:
            probe = ResearchAPIRequest(ticker=str(body.get("ticker", "")))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid ticker: {e}") from e
        ticker = probe.ticker.upper().strip()
        result = store.add(record.key_id, ticker)
        if result is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Watchlist limit reached "
                    f"({MAX_WATCHLIST_TICKERS_PER_KEY} per key)."
                ),
            )
        entry, created = result
        return JSONResponse(
            watch_entry_public(entry), status_code=201 if created else 200
        )

    @app.get("/api/watchlist")
    async def list_watchlist(request: Request) -> JSONResponse:
        """The caller's watched tickers — never anyone else's."""
        store = _require_watchlist_store(request)
        record = _require_key_record(request)
        return JSONResponse(
            {"tickers": [watch_entry_public(e) for e in store.list_for_key(record.key_id)]}
        )

    @app.delete("/api/watchlist/{ticker}")
    async def remove_from_watchlist(ticker: str, request: Request) -> JSONResponse:
        """Remove a ticker from the caller's watchlist."""
        store = _require_watchlist_store(request)
        record = _require_key_record(request)
        if not store.remove(record.key_id, ticker.upper().strip()):
            raise HTTPException(status_code=404, detail="Ticker not on your watchlist.")
        return JSONResponse({"deleted": True, "ticker": ticker.upper().strip()})

    @app.get("/api/watchlist/quotes")
    async def watchlist_quotes(request: Request) -> JSONResponse:
        """Current prices for the caller's watchlist, each labelled
        with the cascade source that served it. A ticker whose price
        cannot be served stays on the list with a null price — missing
        stays missing, never a fabricated figure."""
        store = _require_watchlist_store(request)
        record = _require_key_record(request)
        entries = store.list_for_key(record.key_id)

        async def _quote(ticker: str) -> dict[str, Any]:
            from .models import PRICE_SOURCE_LABELS

            try:
                series = await market_provider.get_price_series(ticker, period="1y")
            except Exception as e:
                logger.debug("Watchlist quote unavailable for %s: %s", ticker, e)
                return {"ticker": ticker, "price": None, "source": None, "as_of": None}
            return {
                "ticker": ticker,
                "price": series.current_price,
                # The plain source name from the canonical label map
                # (the same name the price lines print).
                "source": PRICE_SOURCE_LABELS.get(series.data_source),
                "as_of": series.period_end.isoformat() if series.period_end else None,
            }

        quotes = await asyncio.gather(*(_quote(e.ticker) for e in entries))
        _meter(request, "watchlist")
        return JSONResponse({"quotes": quotes})

    @app.get("/api/research/shared/{share_token}")
    async def shared_research(
        share_token: str,
        request: Request,
        format: str | None = Query(default=None),
    ) -> Response:
        """Replay a saved scenario via its share link. No key: the
        link is the credential. Runs land on the owner's report-cache
        key, so repeat views are cache-served; an uncached run meters
        to the owner as "shared". All F1.6 formats work here too."""
        store = request.app.state.scenario_store
        if store is None:
            raise HTTPException(status_code=503, detail="Share links are not configured.")
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        scenario = store.by_share_token(share_token)
        if scenario is None:
            raise HTTPException(
                status_code=404,
                detail="This share link does not exist or was deleted.",
            )
        body = ResearchAPIRequest(
            ticker=scenario.ticker,
            report_type=scenario.report_type,
            timeframe=scenario.timeframe,
            custom_assumptions=scenario.custom_assumptions,
        )
        api_response = await _serve_research(body, str(uuid.uuid4())[:8])
        # A shared run meters to the scenario's owner, in the owner's
        # class bucket (§6): an internal owner's share views are
        # internal usage, never customer usage.
        owner = None
        if request.app.state.key_store is not None:
            owner = request.app.state.key_store.get(scenario.key_id)
        request.app.state.metering.record(
            scenario.key_id,
            "shared",
            kind=owner.kind if owner else KEY_KIND_CUSTOMER,
        )
        fmt = negotiate_format(format, request.headers.get("accept", ""))
        if fmt == "html":
            raise HTTPException(
                status_code=400,
                detail="html is not available for shared links (use markdown).",
            )
        markdown = (
            "\n\n---\n\n".join(api_response.reports_markdown)
            if fmt in ("markdown", "pdf")
            else None
        )
        return _render_payload(
            api_response.model_dump(mode="json"),
            fmt,
            "research",
            markdown=markdown,
            csv_text=research_csv(api_response) if fmt == "csv" else None,
            pdf_bytes=research_pdf(api_response) if fmt == "pdf" else None,
            download_name=(
                f"research-{api_response.ticker}" if fmt in ("csv", "pdf") else None
            ),
        )

    async def _run_pipeline(body: ResearchAPIRequest) -> Any:
        """Build the ResearchRequest and run the orchestrator -> typed
        ResearchResponse (shared by the research endpoints)."""
        report_types = ReportType.from_user_input(body.report_type)

        from .enums import Timeframe

        timeframe_map = {
            "1M": Timeframe.ONE_MONTH,
            "3M": Timeframe.THREE_MONTHS,
            "6M": Timeframe.SIX_MONTHS,
            "1Y": Timeframe.ONE_YEAR,
            "3Y": Timeframe.THREE_YEARS,
            "5Y": Timeframe.FIVE_YEARS,
            "10Y": Timeframe.TEN_YEARS,
        }
        timeframe = timeframe_map.get(body.timeframe.upper(), Timeframe.ONE_YEAR)

        # Construction sits inside the try: a model ValidationError is
        # a ValueError, and invalid input must surface as a clean 400,
        # never a bare 500 (the ticker-cap drift did exactly that).
        wall0 = time.perf_counter()
        cpu0 = time.process_time()
        try:
            research_request = ResearchRequest(
                ticker=body.ticker.upper().strip(),
                report_types=report_types,
                compare_tickers=body.compare_tickers,
                timeframe=timeframe,
                custom_assumptions=body.custom_assumptions,
            )
            result = await orchestrator.run(research_request)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            telemetry.record_error("/api/research", type(e).__name__)
            logger.error("Pipeline error for %s: %s", body.ticker, e, exc_info=True)
            raise HTTPException(
                status_code=500,
                detail=f"Research pipeline failed: {type(e).__name__}",
            ) from e
        # CPU time is process-wide (async tasks share the process), so
        # avg_cpu_s is an upper-bound estimate under concurrency — the
        # pricing model re-run treats it as such (Stream C).
        telemetry.record_timing(
            "research_pipeline",
            wall_ms=(time.perf_counter() - wall0) * 1000,
            cpu_ms=(time.process_time() - cpu0) * 1000,
        )
        return result

    async def _run_research_uncached(
        body: ResearchAPIRequest, request_id: str
    ) -> ResearchAPIResponse:
        result = await _run_pipeline(body)
        api_response = ResearchAPIResponse(
            request_id=request_id,
            ticker=result.ticker,
            company_name=result.company_name,
            security_type=result.security_type.value,
            currency=result.currency,
            reports=result.reports,
            metadata=result.metadata,
            reports_markdown=[],
        )
        # Render with metadata so the freshness/sources/snapshot footer (#66/#69/#74) is included.
        api_response.reports_markdown = [
            report.to_markdown(metadata=result.metadata) for report in result.reports
        ]
        return api_response

    @app.post("/api/compare", response_model=CompareAPIResponse)
    async def run_compare(
        body: CompareAPIRequest,
        request: Request,
        format: str | None = Query(default=None),
        comparative: ComparativeOrchestrator = Depends(get_comparative_orchestrator),
    ) -> Response:
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        _require_api_key(request)
        _api_access_gate(request)

        request_id = str(uuid.uuid4())[:8]

        # Validate the ticker count up front with a clear message (2-5 distinct).
        distinct = ComparativeOrchestrator.normalize_tickers(body.tickers)
        if not (MIN_TICKERS <= len(distinct) <= MAX_TICKERS):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Provide between {MIN_TICKERS} and {MAX_TICKERS} distinct tickers "
                    f"(received {len(distinct)})."
                ),
            )

        wall0 = time.perf_counter()
        cpu0 = time.process_time()
        try:
            report = await comparative.run(distinct, timeframe=body.timeframe)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            telemetry.record_error("/api/compare", type(e).__name__)
            logger.error("Comparative pipeline error for %s: %s", distinct, e, exc_info=True)
            raise HTTPException(
                status_code=500,
                detail=f"Comparative pipeline failed: {type(e).__name__}",
            ) from e
        telemetry.record_timing(
            "compare_pipeline",
            wall_ms=(time.perf_counter() - wall0) * 1000,
            cpu_ms=(time.process_time() - cpu0) * 1000,
        )

        api_response = CompareAPIResponse(
            request_id=request_id,
            tickers=report.tickers,
            report=report,
            report_markdown=render_markdown(report),
            report_html=render_html(report, white_label=request.app.state.white_label),
        )
        _meter(request, "compare")

        fmt = negotiate_format(format, request.headers.get("accept", ""))
        return _render_payload(
            api_response.model_dump(mode="json"),
            fmt,
            "comparison",
            markdown=api_response.report_markdown if fmt == "markdown" else None,
            html=api_response.report_html if fmt == "html" else None,
        )

    async def _serve_quant(
        ticker: str,
        discount_rate: float | None,
        scenarios: str | None,
        wacc_inputs: dict[str, float] | None = None,
    ) -> QuantAPIResponse:
        """Compute for a quant request (shared by /api/research/quant
        and the MCP quant tool, so both serve the identical study).
        Raises HTTPException for the no-data and bad-input cases,
        exactly as the route raised them when this ran inline."""
        from .quant_engine.adapter import from_financial_statements
        from .quant_engine.expected import ScenarioInput, expected_value
        from .reports.quant_section import compute_quant_results

        clean = ticker.upper().strip()

        # Profile first: the merged statements path (F1.8) resolves
        # CVM filings by company name, like the research pipeline.
        profile = None
        try:
            profile = await market_provider.get_company_profile(clean)
        except Exception as e:
            logger.debug("Quant endpoint: profile unavailable for %s: %s", clean, e)

        # One statements path for report and quant (F1.8): the merged,
        # first-source-led set from the orchestrator — never a
        # quant-only yfinance/SEC shortcut that could disagree with
        # the report for the same ticker.
        from .orchestrator import statement_lead_label

        bundle = await orchestrator.fetch_merged_financials(
            clean, profile.name if profile else "", []
        )
        financials = bundle.financials
        if not financials:
            raise HTTPException(
                status_code=404,
                detail=f"No financial statements available for '{clean}'.",
            )

        try:
            series = from_financial_statements(financials, clean)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        if not series.periods:
            raise HTTPException(
                status_code=404,
                detail=f"No usable fiscal periods for '{clean}'.",
            )

        price_now: float | None = None
        try:
            prices = await market_provider.get_price_series(clean, period="1y")
            price_now = float(prices.current_price) if prices.current_price else None
        except Exception as e:
            logger.debug("Quant endpoint: price unavailable for %s: %s", clean, e)

        def _f(v: object) -> float | None:
            try:
                return float(v) if v is not None else None  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return None

        latest_stmt = financials[-1] if financials else None
        market: dict[str, object] = {
            "price": price_now,
            "market_cap": _f(getattr(profile, "market_cap", None)),
            "enterprise_value": _f(getattr(profile, "enterprise_value", None)),
            "net_debt": _f(getattr(latest_stmt, "net_debt", None)),
            "currency": getattr(profile, "currency", None),
            "discount_rate": discount_rate,
        }
        # A1 WACC build-up inputs (analyst-supplied market observables:
        # beta, risk-free rate, equity risk premium, optional target
        # weights). Absent keys stay absent — the payload names them
        # missing rather than the server inventing values.
        if wacc_inputs:
            market.update(wacc_inputs)
        if market["currency"]:
            series.currency = market["currency"]  # type: ignore[assignment]

        # Latest observed price → the most recent period's price series entry,
        # so Altman X4 (market leverage) and market-cap screens can compute.
        # Older periods keep None: their period-end prices are not recreated.
        if price_now is not None and series.periods:
            series.price[-1] = price_now

        results = compute_quant_results(series, market)

        # Optional expected value over caller-supplied scenarios.
        ev_expected: float | None = None
        ev_contribs: list[dict[str, float | str]] | None = None
        ev_reason: str | None = None
        if scenarios:
            try:
                import json as _json

                raw_scenarios = _json.loads(scenarios)
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid scenarios JSON: {e}") from e
            if not isinstance(raw_scenarios, list):
                raise HTTPException(status_code=400, detail="scenarios must be a JSON array.")
            try:
                parsed = [
                    ScenarioInput(
                        label=str(s.get("label", f"scenario_{i}")),
                        value=s.get("value"),
                        probability=s.get("probability"),
                    )
                    for i, s in enumerate(raw_scenarios)
                ]
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid scenario entry: {e}") from e
            ev_result = expected_value(parsed)
            if isinstance(ev_result, dict):
                ev_reason = ev_result.get("error", "expected value failed validation")
            else:
                ev_expected = ev_result.expected
                # Engine annotates list[dict[str, float]] but emits str labels
                # at runtime ({"label": ..., "contribution": ...}); cast to the
                # API model's wider type. Engine file itself stays untouched.
                ev_contribs = ev_result.contributions
        else:
            ev_reason = "no scenarios provided"

        return QuantAPIResponse(
            ticker=clean,
            statements_source=statement_lead_label(bundle.lead),
            periods=[p.period for p in series.periods],
            currency=series.currency,
            generated_at=datetime.now(UTC),
            trends=results["trends"],
            dupont=QuantDupontPayload(
                rows=results["dupont"]["rows"],
                latest=results["dupont"]["latest"] or None,
                attribution=results["dupont"]["attribution"] or None,
            ),
            forensics=results["forensics"],
            valuation=results["valuation"],
            allocation=results["allocation"],
            mean_reversion=results["mean_reversion"],
            lineage=results["lineage"],
            expected_value=QuantExpectedValuePayload(
                expected=ev_expected,
                contributions=ev_contribs,
                reason=ev_reason,
            ),
            backtest=results["backtest"],
            history=results["history"],
            masters=results["masters"],
            damodaran=results["damodaran"],
            trend_technical=results["trend_technical"],
            fintech=results["fintech"],
            curriculum=results["curriculum"],
            missing_inputs=results["missing_inputs"],
            assumptions=results["assumptions"],
        )


    @app.get("/api/research/quant", response_model=QuantAPIResponse)
    async def get_quant(
        request: Request,
        ticker: str = Query(..., min_length=1, max_length=20),
        discount_rate: float | None = Query(default=None),
        scenarios: str | None = Query(default=None),
        beta: float | None = Query(default=None),
        risk_free_rate: float | None = Query(default=None),
        equity_risk_premium: float | None = Query(default=None),
        target_equity_weight: float | None = Query(default=None),
        target_debt_weight: float | None = Query(default=None),
    ) -> QuantAPIResponse:
        """Quant engine results for a ticker (metered; X-RA-Key gate applies
        under the same activation semantics as the other data endpoints).

        Runs the ported quant engine (trends, DuPont, forensics, valuation,
        allocation) over the same merged, first-source-led financial
        statements the research report uses (F1.8); the response declares
        that set in ``statements_source``. Optional
        ``discount_rate`` query param is an analyst assumption (not observed
        data) enabling the implied-growth inversions. Optional ``scenarios``
        is a URL-encoded JSON array of {label, value, probability} for the
        expected-value computation; when absent, expected_value is null with
        a reason. The optional ``beta`` / ``risk_free_rate`` /
        ``equity_risk_premium`` (and optional target capital-structure
        weights) drive the A1 WACC build-up; when they are absent the
        payload names them missing instead of assuming values.
        """

        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        _require_api_key(request)
        _api_access_gate(request)

        wacc_inputs = {
            k: v
            for k, v in {
                "beta": beta,
                "risk_free_rate": risk_free_rate,
                "equity_risk_premium": equity_risk_premium,
                "target_equity_weight": target_equity_weight,
                "target_debt_weight": target_debt_weight,
            }.items()
            if v is not None
        }
        api_response = await _serve_quant(ticker, discount_rate, scenarios, wacc_inputs)
        _meter(request, "quant")
        return api_response

    # ================================================================
    # Quant Lab (Wave 4: F1 presets + saved scenarios, F2 export +
    # shareable assumption link, F3 per-input citations)
    # ================================================================
    # The lab surfaces ride the SAME compute path as /api/research/quant
    # (_serve_quant) and the same gates. api_models.py is not extended
    # here: the chart-layer PR owns that file this cycle, so the lab's
    # non-payload surfaces (presets, citations, saved scenarios) answer
    # as JSONResponse dicts — the scenarios/watchlist precedent — and a
    # regression test asserts no key the lab emits is dropped on the wire.

    def _quant_lab_gate(request: Request) -> None:
        """Rate-limit + API-key gate shared by the Wave 4 quant-lab routes.

        Identical semantics to /api/research/quant.
        """
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        _require_api_key(request)
        _api_access_gate(request)

    def _require_quant_scenario_store(request: Request) -> QuantScenarioStore:
        store = request.app.state.quant_scenario_store
        if store is None:
            raise HTTPException(
                status_code=503,
                detail="Saved quant scenarios are not configured (no API key store).",
            )
        return cast("QuantScenarioStore", store)

    def _citations_for(
        assumption_set: Any, payload: QuantAPIResponse
    ) -> list[dict[str, Any]]:
        """Build the F3 citation rows for an assumption set.

        Rows are built against a served payload's declared statement
        source and latest period.
        """
        from .quant_engine.lab import assumption_citations

        return assumption_citations(
            assumption_set,
            statements_source=payload.statements_source,
            latest_period=payload.periods[-1] if payload.periods else None,
            generated_at=payload.generated_at.isoformat(),
        )

    @app.get("/api/research/quant/presets")
    async def get_quant_presets(request: Request) -> JSONResponse:
        """The bull/base/bear assumption templates (F1): documented
        conventions — discount-rate deltas vs the caller's anchor,
        terminal growth, and expected-value scenario probabilities."""
        _quant_lab_gate(request)
        from .quant_engine.lab import list_presets

        return JSONResponse({"presets": list_presets()})

    @app.post("/api/quant/scenarios", status_code=201)
    async def create_quant_scenario(body: dict[str, Any], request: Request) -> JSONResponse:
        """Save a named Quant Lab assumption set under the caller's key (F1).

        Body is either {"name", "preset", "ticker", "anchor_discount_rate",
        "scenario_values": [{"label", "value"}]} — built from a preset
        template — or {"name", "assumption_set": {...}} with an explicit
        assumption set. The response carries the saved scenario, its
        shareable assumption link, and any inputs the build had to name
        missing (an unanchored discount rate, an unmatched scenario label).
        """
        from .quant_engine.lab import AssumptionSet, build_assumption_set

        store = _require_quant_scenario_store(request)
        record = _require_key_record(request)
        name = str(body.get("name", "")).strip()
        if not (1 <= len(name) <= 80):
            raise HTTPException(status_code=400, detail="name must be 1-80 characters.")
        missing: list[str] = []
        try:
            if body.get("preset"):
                raw_values = body.get("scenario_values") or []
                pairs = [
                    (str(v.get("label", "")), v.get("value")) for v in raw_values
                ]
                assumption_set, missing = build_assumption_set(
                    str(body["preset"]),
                    ticker=str(body.get("ticker", "")),
                    anchor_discount_rate=body.get("anchor_discount_rate"),
                    scenario_values=pairs,
                )
            else:
                assumption_set = AssumptionSet.from_dict(body.get("assumption_set") or {})
        except (ValueError, TypeError, AttributeError) as e:
            raise HTTPException(status_code=400, detail=f"Invalid assumption set: {e}") from e
        if not assumption_set.ticker:
            raise HTTPException(status_code=400, detail="ticker is required.")
        scenario = store.create(
            key_id=record.key_id, name=name, assumption_set=assumption_set
        )
        if scenario is None:
            raise HTTPException(
                status_code=400,
                detail=f"Quant scenario limit reached ({MAX_QUANT_SCENARIOS_PER_KEY} per key).",
            )
        public = quant_scenario_public(scenario)
        public["missing_inputs"] = missing
        return JSONResponse(public, status_code=201)

    @app.get("/api/quant/scenarios")
    async def list_quant_scenarios(request: Request) -> JSONResponse:
        """The caller's saved quant scenarios — never anyone else's."""
        store = _require_quant_scenario_store(request)
        record = _require_key_record(request)
        return JSONResponse(
            {"scenarios": [quant_scenario_public(s) for s in store.list_for_key(record.key_id)]}
        )

    @app.delete("/api/quant/scenarios/{scenario_id}")
    async def delete_quant_scenario(scenario_id: str, request: Request) -> JSONResponse:
        """Delete the caller's own quant scenario. Foreign and missing
        ids are the same 404 (no existence leak across keys)."""
        store = _require_quant_scenario_store(request)
        record = _require_key_record(request)
        if not store.delete(scenario_id, record.key_id):
            raise HTTPException(status_code=404, detail="Quant scenario not found.")
        return JSONResponse({"deleted": True, "scenario_id": scenario_id})

    @app.get("/api/research/quant/share", response_model=QuantAPIResponse)
    async def get_quant_share(
        request: Request,
        a: str = Query(..., min_length=1, max_length=8192),
    ) -> QuantAPIResponse:
        """Replay a shareable assumption link (F2). The token encodes the
        assumption set ONLY — no statement or market data — and the study
        is recomputed from live statements, so opening the link
        reproduces the same computed outputs for the same statements."""
        _quant_lab_gate(request)
        from .quant_engine.lab import assumption_set_to_params, decode_assumption_link

        try:
            assumption_set = decode_assumption_link(a)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid assumption link: {e}") from e
        params = assumption_set_to_params(assumption_set)
        api_response = await _serve_quant(
            assumption_set.ticker, params["discount_rate"], params["scenarios"]
        )
        _meter(request, "quant")
        return api_response

    @app.get("/api/research/quant/citations")
    async def get_quant_citations(
        request: Request,
        ticker: str = Query(..., min_length=1, max_length=20),
        discount_rate: float | None = Query(default=None),
        preset: str | None = Query(default=None),
        a: str | None = Query(default=None),
    ) -> JSONResponse:
        """Per-input source citations for the assumption panel (F3):
        every assumption input with its source and as-of. The set comes
        from the share token when given, else from the preset template
        (anchored on discount_rate), else the caller's raw inputs."""
        _quant_lab_gate(request)
        from .quant_engine.lab import (
            AssumptionSet,
            build_assumption_set,
            decode_assumption_link,
        )

        missing: list[str] = []
        try:
            if a:
                assumption_set = decode_assumption_link(a)
                ticker = assumption_set.ticker
            elif preset:
                assumption_set, missing = build_assumption_set(
                    preset,
                    ticker=ticker,
                    anchor_discount_rate=discount_rate,
                    scenario_values=[],
                )
            else:
                assumption_set = AssumptionSet(
                    ticker=ticker.upper().strip(),
                    preset=None,
                    discount_rate=discount_rate,
                    terminal_growth=None,
                    scenarios=[],
                )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid assumption input: {e}") from e
        payload = await _serve_quant(ticker, discount_rate, None)
        _meter(request, "quant")
        return JSONResponse(
            {
                "ticker": payload.ticker,
                "citations": _citations_for(assumption_set, payload),
                "missing_inputs": missing,
            }
        )

    @app.get("/api/research/quant/export")
    async def get_quant_export(
        request: Request,
        ticker: str = Query(..., min_length=1, max_length=20),
        format: str = Query(default="csv"),
        discount_rate: float | None = Query(default=None),
        scenarios: str | None = Query(default=None),
        a: str | None = Query(default=None),
    ) -> Response:
        """Export the quant analysis (F2): format=csv gives the computed
        series (per-period DuPont rows and every computed scalar, with
        citations); format=pdf gives the printable quant report. The
        share token, when given, supplies the assumptions. Exports carry
        the computed analysis only — never underlying source data."""
        _quant_lab_gate(request)
        from .quant_engine.lab import (
            AssumptionSet,
            ScenarioValue,
            assumption_set_to_params,
            decode_assumption_link,
        )

        if a:
            try:
                assumption_set = decode_assumption_link(a)
            except ValueError as e:
                raise HTTPException(
                    status_code=400, detail=f"Invalid assumption link: {e}"
                ) from e
            params = assumption_set_to_params(assumption_set)
            ticker = assumption_set.ticker
            discount_rate = params["discount_rate"]
            scenarios = params["scenarios"]
        else:
            parsed_scenarios: list[ScenarioValue] = []
            if scenarios:
                try:
                    import json as _json

                    for entry in _json.loads(scenarios):
                        parsed_scenarios.append(
                            ScenarioValue(
                                label=str(entry.get("label", "")),
                                value=entry.get("value"),
                                probability=entry.get("probability"),
                            )
                        )
                except Exception as e:
                    raise HTTPException(
                        status_code=400, detail=f"Invalid scenarios JSON: {e}"
                    ) from e
            assumption_set = AssumptionSet(
                ticker=ticker.upper().strip(),
                preset=None,
                discount_rate=discount_rate,
                terminal_growth=None,
                scenarios=parsed_scenarios,
            )
        payload = await _serve_quant(ticker, discount_rate, scenarios)
        _meter(request, "quant")
        citations = _citations_for(assumption_set, payload)
        clean = payload.ticker
        if format == "csv":
            return Response(
                content=quant_csv(payload, citations),
                media_type="text/csv",
                headers={
                    "Content-Disposition": f'attachment; filename="quant-{clean}.csv"'
                },
            )
        if format == "pdf":
            return Response(
                content=quant_pdf(payload, citations),
                media_type="application/pdf",
                headers={
                    "Content-Disposition": f'attachment; filename="quant-{clean}.pdf"'
                },
            )
        raise HTTPException(
            status_code=400, detail="format must be 'csv' or 'pdf'."
        )

    # ================================================================
    # MCP surface — streamable HTTP (JSON-RPC 2.0) at POST /mcp
    # ================================================================
    # The tools surface for agent clients (first consumer: Sail's
    # raclient). A thin protocol shell over the SAME pipeline and
    # gates as the REST API — no MCP-only computation exists:
    # - Auth resolves through the same KeyStore.verify as REST:
    #   X-RA-Key (REST's header) or Authorization: Bearer (the MCP
    #   client convention; Sail sends Bearer). One key store, one
    #   verification path.
    # - A KeyStore key governs by the keyed-lane rules of
    #   _api_access_gate: `api.access` required, the same per-key
    #   rate cap, the same monthly allowance.
    # - Successful tools/call invocations meter through the same
    #   MeteringRecorder under the "mcp" endpoint label, so
    #   /api/usage reports them beside the REST labels. The key's class
    #   (§6) rides along: an internal key's calls land in the internal
    #   metering bucket and consult no allowance; every other gate —
    #   auth, `api.access`, the per-key rate cap — is identical.
    # - The research tool serves _serve_research's payload and the
    #   quant tool serves _serve_quant's, verbatim.
    # Stateless per request: no session id is issued or required.

    _mcp_protocol_versions = ("2025-03-26", "2025-06-18", "2024-11-05")
    _mcp_tools: list[dict[str, Any]] = [
        {
            "name": "research",
            "description": (
                "Run Research Analyst's research pipeline for one ticker and "
                "return the structured report: fundamentals, technicals, macro "
                "context, competitor dynamics, and valuation, each with named "
                "sources and stated assumptions. Research and education only — "
                "decision intelligence with provenance for the reader's own "
                "decision; not investment advice and not a recommendation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Ticker symbol, e.g. AAPL or RELIANCE.NS.",
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
        {
            "name": "quant",
            "description": (
                "Quantitative study for one ticker, computed from the same "
                "merged financial statements as the research report: growth "
                "trends, DuPont decomposition, forensic screens, valuation "
                "models, and capital allocation, with the statement source "
                "declared. Missing inputs are reported as missing, never "
                "filled in. Research and education only — not investment "
                "advice and not a recommendation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Ticker symbol, e.g. AAPL.",
                    },
                    "discount_rate": {
                        "type": "number",
                        "description": (
                            "Optional analyst assumption (not observed data) "
                            "enabling the implied-growth inversions."
                        ),
                    },
                    "beta": {
                        "type": "number",
                        "description": (
                            "Optional levered beta for the WACC build-up (A1)."
                        ),
                    },
                    "risk_free_rate": {
                        "type": "number",
                        "description": (
                            "Optional risk-free rate for the WACC build-up (A1)."
                        ),
                    },
                    "equity_risk_premium": {
                        "type": "number",
                        "description": (
                            "Optional equity risk premium for the WACC build-up (A1)."
                        ),
                    },
                    "target_equity_weight": {
                        "type": "number",
                        "description": (
                            "Optional target equity weight for the WACC build-up (A1)."
                        ),
                    },
                    "target_debt_weight": {
                        "type": "number",
                        "description": (
                            "Optional target debt weight for the WACC build-up (A1)."
                        ),
                    },
                    "scenarios": {
                        "type": "array",
                        "description": (
                            "Optional scenarios for the expected-value computation."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string"},
                                "value": {"type": "number"},
                                "probability": {"type": "number"},
                            },
                            "required": ["label"],
                        },
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
        {
            "name": "filing_picture",
            "description": (
                "The filing picture for one ticker from SEC EDGAR, in one "
                "call: what filings exist, which statement periods they "
                "cover, and what is NOT covered — named, never silently "
                "dropped. Answers in three buckets: filings_found (counts "
                "by core form — 10-K, 10-Q, 8-K — with filing dates), "
                "periods_covered (the standardized financial statements "
                "EDGAR data supports), and not_covered_named (every gap: "
                "a core form with no filings, a core line item absent "
                "from every returned statement, and the declared scope "
                "limits of the search). Call this before `research` or "
                "`quant` to learn what the underlying record can and "
                "cannot support. Research and education only — not "
                "investment advice and not a recommendation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Ticker symbol, e.g. AAPL or RELIANCE.NS.",
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
    ]
    _mcp_tool_names = {tool["name"] for tool in _mcp_tools}

    def _mcp_error(
        req_id: Any, code: int, message: str, *, status: int = 200
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content={
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": code, "message": message},
            },
        )

    def _mcp_result(req_id: Any, result: dict[str, Any]) -> JSONResponse:
        return JSONResponse(content={"jsonrpc": "2.0", "id": req_id, "result": result})

    def _mcp_authenticate(request: Request) -> APIKeyRecord | None:
        """Authenticate an /mcp request against the REST key store.

        Returns the KeyStore record, or None for a legacy paid key
        (settings.billing.paid_keys — no record exists for those).
        Raises HTTPException with the keyed lane's statuses.

        Posture: /mcp is an API-only surface, so when a key store is
        configured a valid key is REQUIRED. Since the Director's
        2026-12-14 ruling (keys everywhere), the gated REST endpoints
        close keyless too whenever a key system is configured; with
        nothing configured anywhere, both surfaces keep the local
        posture, so local development matches REST.
        """
        raw = request.headers.get("x-ra-key", "")
        if not raw:
            authorization = request.headers.get("authorization", "")
            if authorization.lower().startswith("bearer "):
                raw = authorization[7:].strip()
        store = request.app.state.key_store
        if store is None:
            if raw:
                if raw in settings.billing.paid_keys:
                    return None
                raise HTTPException(
                    status_code=401, detail="The API key provided is not valid."
                )
            if _key_system_configured():
                raise HTTPException(
                    status_code=401,
                    detail="Provide a valid API key to use the MCP endpoint.",
                )
            return None
        if not raw:
            raise HTTPException(
                status_code=401,
                detail=(
                    "Provide a valid API key (X-RA-Key or Authorization: "
                    "Bearer) to use the MCP endpoint."
                ),
            )
        if raw in settings.billing.paid_keys:
            return None
        record = cast("APIKeyRecord | None", store.verify(raw))
        if record is None:
            raise HTTPException(
                status_code=401, detail="The API key provided is not valid."
            )
        if not has_entitlement(record, API_ACCESS):
            raise HTTPException(
                status_code=403,
                detail="This API key does not include API access.",
            )
        return record

    def _mcp_call_limits(request: Request, record: APIKeyRecord | None) -> None:
        """Per-key rate cap + monthly allowance for tools/call — the
        tail of _api_access_gate, with its wording unchanged."""
        if record is None:
            return
        cap = _PLAN_RATE_CAPS_PER_MIN.get(
            record.plan or "", _DEFAULT_KEY_RATE_CAP_PER_MIN
        )
        if cap is not None and not request.app.state.key_rate_limiter.allow(
            record.key_id, cap
        ):
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded for this API key. Slow down and retry.",
            )
        # Internal keys (§6): no allowance consulted, nothing debited —
        # the rate cap above still applies to them unchanged.
        if not is_internal(record) and record.monthly_call_allowance is not None:
            used = request.app.state.metering.month_total(record.key_id)
            if used >= record.monthly_call_allowance:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Monthly API call allowance reached for this key. "
                        "It resets on the 1st of next month (UTC)."
                    ),
                )

    async def _mcp_tool_research(ticker: str) -> dict[str, Any]:
        """The research tool: _serve_research's payload, verbatim.

        structuredContent carries the REST payload (agent clients —
        Sail included — accept RA's REST shape); the text blocks carry
        the rendered markdown and the same payload as JSON.
        """
        body = ResearchAPIRequest(ticker=ticker)
        api_response = await _serve_research(body, str(uuid.uuid4())[:8])
        payload = api_response.model_dump(mode="json")
        content: list[dict[str, Any]] = []
        markdown = "\n\n---\n\n".join(api_response.reports_markdown)
        if markdown:
            content.append({"type": "text", "text": markdown})
        content.append({"type": "text", "text": json.dumps(payload)})
        return {"content": content, "structuredContent": payload, "isError": False}

    async def _mcp_tool_quant(
        ticker: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """The quant tool: _serve_quant's payload, verbatim."""
        discount = arguments.get("discount_rate")
        scenarios = arguments.get("scenarios")
        wacc_inputs = {
            k: float(arguments[k])
            for k in (
                "beta",
                "risk_free_rate",
                "equity_risk_premium",
                "target_equity_weight",
                "target_debt_weight",
            )
            if isinstance(arguments.get(k), (int, float))
            and not isinstance(arguments.get(k), bool)
        }
        api_response = await _serve_quant(
            ticker,
            float(discount) if isinstance(discount, (int, float)) else None,
            json.dumps(scenarios) if scenarios is not None else None,
            wacc_inputs,
        )
        payload = api_response.model_dump(mode="json")
        return {
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "structuredContent": payload,
            "isError": False,
        }

    # Core EDGAR forms the filing picture reports on, and the core
    # statement line items whose absence is a named gap, never a
    # silently zero-filled value.
    _filing_picture_forms = ("10-K", "10-Q", "8-K")
    _filing_picture_core_fields = (
        ("revenue", "Revenue"),
        ("net_income", "Net income"),
        ("total_assets", "Total assets"),
        ("total_equity", "Total equity"),
        ("operating_cash_flow", "Operating cash flow"),
        ("free_cash_flow", "Free cash flow"),
    )

    async def _mcp_tool_filing_picture(ticker: str) -> dict[str, Any]:
        """The composite tool: the filing picture for one ticker, in
        one call, assembled from the same SEC EDGAR provider the
        research pipeline reads — no second fetch path.

        The answer is three named buckets (the house bucketed-display
        pattern): filings_found, periods_covered, and
        not_covered_named. Every gap is named in the third bucket —
        a core form with no filings, a core line item absent from
        every returned statement, the declared limits of the search
        itself. Nothing absent is presented as zero or smoothed over.
        """
        try:
            async with SECEdgarProvider() as sec:
                profile = await sec.get_company_profile(ticker)
                filings_by_form: dict[str, list[dict[str, Any]]] = {}
                for form in _filing_picture_forms:
                    filings_by_form[form] = await sec.search_filings(
                        ticker, form_type=form, limit=10
                    )
                statements = await sec.get_financials(ticker, periods=5)
        except ValueError as e:
            # CIK resolution failed: the ticker has no SEC EDGAR record
            # this provider can reach. A tool-level failure per MCP
            # convention (the dispatch turns HTTPException into an
            # isError result) — never a fabricated empty picture.
            raise HTTPException(
                status_code=404,
                detail=f"No SEC EDGAR record could be resolved for {ticker}: {e}",
            ) from e

        by_form: dict[str, Any] = {}
        total_filings = 0
        for form in _filing_picture_forms:
            filings = filings_by_form[form]
            total_filings += len(filings)
            dates = sorted(
                (f.get("filing_date", "") for f in filings if f.get("filing_date")),
                reverse=True,
            )
            by_form[form] = {
                "count": len(filings),
                "latest_filing_date": dates[0] if dates else None,
                "filings": [
                    {
                        "filing_date": f.get("filing_date", ""),
                        "form_type": f.get("form_type", form),
                        "description": f.get("description", ""),
                        "url": f.get("url", ""),
                    }
                    for f in filings
                ],
            }
        filings_found = {"total": total_filings, "by_form": by_form}

        periods = [
            {
                "period": s.period,
                "period_end_date": s.period_end_date.isoformat()
                if s.period_end_date
                else None,
                "is_annual": s.is_annual,
            }
            for s in statements
        ]
        period_ends = sorted(
            (p["period_end_date"] for p in periods if p["period_end_date"]),
        )
        periods_covered = {
            "statement_count": len(periods),
            "annual_count": sum(1 for p in periods if p["is_annual"]),
            "quarterly_count": sum(1 for p in periods if not p["is_annual"]),
            "earliest_period_end": period_ends[0] if period_ends else None,
            "latest_period_end": period_ends[-1] if period_ends else None,
            "periods": periods,
        }

        not_covered: list[str] = []
        for form in _filing_picture_forms:
            if by_form[form]["count"] == 0:
                not_covered.append(
                    f"{form}: no filings found in the searched window "
                    "(SEC EDGAR full-text index, 2020-01-01 to today)."
                )
        if not statements:
            not_covered.append(
                "Standardized financial statements: SEC EDGAR company-facts "
                "data returned none for this ticker, so no statement periods "
                "are covered."
            )
        else:
            for attr, label in _filing_picture_core_fields:
                if all(getattr(s, attr) is None for s in statements):
                    not_covered.append(
                        f"{label}: absent from all {len(statements)} returned "
                        "statements — reported as missing, not estimated."
                    )
        not_covered.append(
            "Filings before 2020-01-01: outside the searched window."
        )
        not_covered.append(
            "Form 4 (insider transactions), DEF 14A (proxy), and foreign "
            "private-issuer forms (20-F, 40-F, 6-K): outside this tool's "
            "core form set."
        )

        payload: dict[str, Any] = {
            "ticker": ticker,
            "company_name": profile.name,
            "cik": profile.cik,
            "source": "SEC EDGAR",
            "filings_found": filings_found,
            "periods_covered": periods_covered,
            "not_covered_named": not_covered,
            "boundary": (
                "Research and education only — decision intelligence with "
                "provenance for the reader's own decision; not investment "
                "advice and not a recommendation."
            ),
        }

        lines = [
            f"# Filing picture — {ticker} ({profile.name})",
            "",
            "Source: SEC EDGAR. Research and education only — not "
            "investment advice.",
            "",
            "## Filings found",
            f"Total: {total_filings} across the core forms.",
        ]
        for form in _filing_picture_forms:
            bucket = by_form[form]
            latest = bucket["latest_filing_date"] or "none"
            lines.append(f"- {form}: {bucket['count']} (latest {latest})")
        lines += [
            "",
            "## Periods covered",
            f"{periods_covered['statement_count']} standardized statements "
            f"({periods_covered['annual_count']} annual, "
            f"{periods_covered['quarterly_count']} quarterly); period ends "
            f"{periods_covered['earliest_period_end'] or 'none'} to "
            f"{periods_covered['latest_period_end'] or 'none'}.",
            "",
            "## Not covered — named",
        ]
        lines += [f"- {gap}" for gap in not_covered]
        markdown = "\n".join(lines)

        return {
            "content": [
                {"type": "text", "text": markdown},
                {"type": "text", "text": json.dumps(payload)},
            ],
            "structuredContent": payload,
            "isError": False,
        }

    async def _mcp_tools_call(
        request: Request,
        record: APIKeyRecord | None,
        req_id: Any,
        params: dict[str, Any],
    ) -> JSONResponse:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _mcp_error(
                req_id, -32602, "Invalid params: tools/call requires a tool name."
            )
        if name not in _mcp_tool_names:
            return _mcp_error(req_id, -32601, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _mcp_error(
                req_id, -32602, "Invalid params: arguments must be an object."
            )
        ticker = arguments.get("ticker")
        if not isinstance(ticker, str) or not (1 <= len(ticker.strip()) <= 20):
            return _mcp_error(
                req_id,
                -32602,
                "Invalid params: 'ticker' must be a string of 1-20 characters.",
            )
        if name == "quant":
            discount = arguments.get("discount_rate")
            if discount is not None and (
                isinstance(discount, bool) or not isinstance(discount, (int, float))
            ):
                return _mcp_error(
                    req_id, -32602, "Invalid params: 'discount_rate' must be a number."
                )
            for _wk in (
                "beta",
                "risk_free_rate",
                "equity_risk_premium",
                "target_equity_weight",
                "target_debt_weight",
            ):
                _wv = arguments.get(_wk)
                if _wv is not None and (
                    isinstance(_wv, bool) or not isinstance(_wv, (int, float))
                ):
                    return _mcp_error(
                        req_id, -32602, f"Invalid params: '{_wk}' must be a number."
                    )
            scenarios = arguments.get("scenarios")
            if scenarios is not None and not isinstance(scenarios, list):
                return _mcp_error(
                    req_id, -32602, "Invalid params: 'scenarios' must be an array."
                )
        try:
            _mcp_call_limits(request, record)
        except HTTPException as e:
            return _mcp_error(req_id, -32002, str(e.detail), status=e.status_code)
        try:
            if name == "research":
                result = await _mcp_tool_research(ticker)
            elif name == "filing_picture":
                result = await _mcp_tool_filing_picture(ticker)
            else:
                result = await _mcp_tool_quant(ticker, arguments)
        except HTTPException as e:
            # Tool-level failure (unknown ticker, no statements, a
            # pipeline failure): an isError result per MCP convention —
            # the REST detail text, never a stack trace, never
            # fabricated data. Failed calls are not metered.
            return _mcp_result(
                req_id,
                {
                    "content": [{"type": "text", "text": str(e.detail)}],
                    "isError": True,
                },
            )
        request.app.state.metering.record(
            record.key_id if record else "anonymous",
            "mcp",
            kind=record.kind if record else KEY_KIND_CUSTOMER,
        )
        return _mcp_result(req_id, result)

    @app.post("/mcp")
    @app.post("/api/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        """Streamable-HTTP MCP endpoint (JSON-RPC 2.0, stateless).

        Methods: initialize, ping, tools/list, tools/call.
        Notifications are tolerated (202, no body). GET is not
        offered (no server-initiated stream), so it answers 405.
        """
        client_ip = request.client.host if request.client else "unknown"
        if not rate_limiter.allow(client_ip):
            return _mcp_error(None, -32002, "Rate limit exceeded.", status=429)
        try:
            record = _mcp_authenticate(request)
        except HTTPException as e:
            return _mcp_error(None, -32001, str(e.detail), status=e.status_code)
        try:
            msg = json.loads(await request.body())
        except ValueError:
            return _mcp_error(
                None, -32700, "Parse error: the body is not valid JSON.", status=400
            )
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("method"), str)
        ):
            return _mcp_error(
                None,
                -32600,
                "Invalid Request: expected a JSON-RPC 2.0 object with a method.",
                status=400,
            )
        if "id" not in msg:
            # A notification (e.g. notifications/initialized): the
            # protocol sends no response; accept and move on.
            return Response(status_code=202)
        req_id = msg.get("id")
        method = msg["method"]
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _mcp_error(req_id, -32602, "Invalid params: expected an object.")
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = (
                requested
                if isinstance(requested, str) and requested in _mcp_protocol_versions
                else _mcp_protocol_versions[0]
            )
            return _mcp_result(
                req_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "research-analyst", "version": __version__},
                    "instructions": (
                        "Research Analyst is research and education only: "
                        "decision intelligence with provenance for the "
                        "reader's own decision, never investment advice."
                    ),
                },
            )
        if method == "ping":
            return _mcp_result(req_id, {})
        if method == "tools/list":
            return _mcp_result(req_id, {"tools": _mcp_tools})
        if method == "tools/call":
            return await _mcp_tools_call(request, record, req_id, params)
        return _mcp_error(req_id, -32601, f"Method not found: {method}")

    @app.get("/api/usage")
    async def usage_summary(request: Request) -> JSONResponse:
        """Per-key metering summary for today (UTC).

        Requires a valid X-RA-Key header. Returns the key id, its effective
        entitlements (bundle-aware) and per-endpoint request counts. The raw
        key is never logged or returned.
        """
        record = _key_record(request)
        if record is None:
            raise HTTPException(
                status_code=401,
                detail="Provide a valid X-RA-Key header to view usage.",
            )
        from .entitlements import effective_entitlements

        metering = request.app.state.metering
        # A key reads its own class bucket (§6): a customer key sees the
        # customer counts exactly as before; an internal key sees its
        # internal counts, stamped with its class.
        monthly = metering.month_usage(record.key_id, kind=record.kind)
        monthly_total = sum(monthly.values())
        allowance = record.monthly_call_allowance
        return JSONResponse(
            {
                "key_id": record.key_id,
                "label": record.label,
                "kind": record.kind,
                "entitlements": sorted(effective_entitlements(record)),
                "plan": record.plan,
                "day_utc": metering._today_utc(),
                "usage": metering.usage(record.key_id, kind=record.kind),
                "total_requests": metering.total_requests(
                    record.key_id, kind=record.kind
                ),
                "month_utc": metering.current_month_utc(),
                "monthly_usage": monthly,
                "monthly_total_requests": monthly_total,
                "monthly_call_allowance": allowance,
                "monthly_remaining": (
                    allowance - monthly_total if allowance is not None else None
                ),
            }
        )

    @app.get("/api/telemetry/summary")
    async def telemetry_summary(request: Request) -> JSONResponse:
        """Operator telemetry summary for one UTC day (Stream C).

        Dormant (503) until RA_TELEMETRY_ADMIN_KEY is set; then requires
        the X-RA-Admin-Key header. Serves the on-box aggregates only —
        request counts/durations by route template, pipeline timings
        (avg CPU-s per report), cache hit rate, error counts. No user
        data exists in telemetry to serve (see telemetry.py).
        """
        admin_key = settings.telemetry.admin_key
        if not admin_key:
            raise HTTPException(
                status_code=503,
                detail="Telemetry summary is not configured (RA_TELEMETRY_ADMIN_KEY unset).",
            )
        provided = request.headers.get("x-ra-admin-key", "")
        if not hmac.compare_digest(provided, admin_key):
            raise HTTPException(
                status_code=401,
                detail="Provide a valid X-RA-Admin-Key header.",
            )
        day = request.query_params.get("day")
        if day is not None:
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(
                    status_code=400, detail="day must be YYYY-MM-DD."
                ) from None
        data = request.app.state.telemetry.summary(day)
        # The operator split (§6): metered API usage for the summary day,
        # customer and internal reported side by side, never merged —
        # the customer block is the revenue-facing truth and excludes
        # internal usage by construction.
        metering = request.app.state.metering
        data["api_usage"] = {
            "customer": metering.day_totals(data["day_utc"]),
            "internal": metering.day_totals(
                data["day_utc"], kind=KEY_KIND_INTERNAL
            ),
        }
        return JSONResponse(data)

    # ================================================================
    # Diagnostics (ship-evidence standard) — operator surfaces
    # ================================================================
    # The bundle holds logs and capability state, so these endpoints
    # follow the telemetry pattern exactly: dormant (503) until the
    # operator key (RA_TELEMETRY_ADMIN_KEY) is set, then gated by the
    # X-RA-Admin-Key header. The public diagnostics view is /api/health
    # — it shows nothing beyond what health already shows. The app
    # itself sends nothing, ever: the bundle is a download, and the
    # send step is a mailto the operator's own mail app executes.

    def _require_operator_key(request: Request) -> None:
        """Gate for the diagnostics surfaces — the telemetry operator pattern: 503 while
        RA_TELEMETRY_ADMIN_KEY is unset, 401 on a missing or wrong X-RA-Admin-Key header."""
        admin_key = settings.telemetry.admin_key
        if not admin_key:
            raise HTTPException(
                status_code=503,
                detail="Diagnostics are not configured (RA_TELEMETRY_ADMIN_KEY unset).",
            )
        provided = request.headers.get("x-ra-admin-key", "")
        if not hmac.compare_digest(provided, admin_key):
            raise HTTPException(
                status_code=401,
                detail="Provide a valid X-RA-Admin-Key header.",
            )

    def _capability_state() -> list[dict[str, Any]]:
        """Provider capability table for the bundle: each provider's kind and whether it is armed —
        presence booleans only, never a key value or a full URL."""
        from urllib.parse import urlparse

        market = settings.market

        def entry(name: str, kind: str, armed: bool, base_url: str) -> dict[str, Any]:
            """Build one capability row: provider name, kind (keyed/keyless), armed flag, and the
            base host only."""
            return {
                "provider": name,
                "kind": kind,
                "armed": armed,
                "host": urlparse(base_url).netloc,
            }

        return [
            entry("sec_edgar", "keyless", True, settings.sec.company_url),
            entry("stooq", "keyless", True, market.stooq_base_url),
            entry("edinet", "keyed", bool(market.edinet_api_key), market.edinet_base_url),
            entry("eia", "keyed", bool(market.eia_api_key), market.eia_base_url),
            entry("fred", "keyed", bool(market.fred_api_key), market.fred_base_url),
            entry("tiingo", "keyed", bool(market.tiingo_api_key), market.tiingo_base_url),
            entry(
                "alpha_vantage",
                "keyed",
                bool(market.alpha_vantage_key),
                market.alpha_vantage_base_url,
            ),
            entry("treasury", "keyless", True, market.treasury_base_url),
            entry("bank_of_canada", "keyless", True, market.boc_base_url),
            entry("bcb", "keyless", True, market.bcb_base_url),
            entry("abs", "keyless", True, market.abs_base_url),
            entry("psa", "keyless", True, market.psa_base_url),
            entry("statcan", "keyless", True, market.statcan_base_url),
            entry("ecb", "keyless", True, market.ecb_base_url),
            entry("bundesbank", "keyless", True, market.bundesbank_base_url),
            entry("eurostat", "keyless", True, market.eurostat_base_url),
            entry("boj", "keyless", True, market.boj_base_url),
        ]

    def _app_state(request: Request) -> dict[str, Any]:
        """App state for the bundle: version, commit, uptime, and configuration presence as
        booleans — never a configured value."""
        started_at: datetime = request.app.state.started_at
        recorder: CrashRecorder = request.app.state.crash_recorder
        telemetry_recorder: TelemetryRecorder = request.app.state.telemetry
        return {
            "product": "Research Analyst",
            "version": __version__,
            "commit": _build_commit(),
            "started_at_utc": started_at.isoformat(),
            "uptime_seconds": round((datetime.now(UTC) - started_at).total_seconds(), 1),
            "configuration_present": {
                "stripe_secret_key": bool(settings.billing.stripe_secret_key),
                "stripe_webhook_secret": bool(settings.billing.stripe_webhook_secret),
                "api_key_store": bool(settings.billing.api_keys_file),
                "telemetry_admin_key": bool(settings.telemetry.admin_key),
                "edinet_api_key": bool(settings.market.edinet_api_key),
                "eia_api_key": bool(settings.market.eia_api_key),
                "fred_api_key": bool(settings.market.fred_api_key),
            },
            "telemetry": {
                "persistent": telemetry_recorder.directory is not None,
                "retention_days": settings.telemetry.retention_days,
            },
            "crash_capture": {
                "persistent": recorder.persistent,
                "records_total": recorder.total_count(),
                "last_crash_at_utc": recorder.last_crash_at(),
                "retention_days": settings.diagnostics.retention_days,
            },
        }

    def _bundle_bytes(request: Request) -> bytes:
        """Assemble the diagnostics bundle for this process: app state, capabilities, the recent
        log extract (secret-scrubbed), and the crash records."""
        recorder: CrashRecorder = request.app.state.crash_recorder
        telemetry_recorder: TelemetryRecorder = request.app.state.telemetry
        secrets = configured_secret_values(settings)
        log_lines = [
            scrub_secrets(line, secrets) for line in telemetry_recorder.recent_log_lines(200)
        ]
        return build_bundle(
            version=__version__,
            commit=_build_commit(),
            generated_at=datetime.now(UTC).isoformat(),
            app_state=_app_state(request),
            capabilities=_capability_state(),
            log_lines=log_lines,
            crash_records=recorder.recent(50),
            secret_values=secrets,
        )

    @app.get("/api/diagnostics")
    async def diagnostics_index(request: Request) -> JSONResponse:
        """The diagnostics surface: what the bundle holds, the crash-record count, and the
        send-to-developer affordance (a mailto the operator's own mail app runs — this app sends
        nothing). Operator-key gated, like the telemetry summary."""
        _require_operator_key(request)
        recorder: CrashRecorder = request.app.state.crash_recorder
        return JSONResponse(
            {
                "product": "Research Analyst",
                "version": __version__,
                "commit": _build_commit(),
                "bundle": {
                    "endpoint": "/api/diagnostics/bundle",
                    "sections": BUNDLE_SECTIONS,
                    "contents": "Operational facts only — no user data, no secret values.",
                },
                "crash_records": {
                    "total": recorder.total_count(),
                    "last_crash_at_utc": recorder.last_crash_at(),
                },
                "send": {
                    "to": DEVELOPER_EMAIL,
                    "subject": send_subject(__version__, _build_commit()),
                    "mailto": send_mailto(__version__, _build_commit()),
                    "instructions": (
                        "Download the bundle, attach it to an email in your own "
                        "mail app, and send it. Research Analyst never sends "
                        "anything itself."
                    ),
                },
            }
        )

    @app.get("/api/diagnostics/bundle")
    async def diagnostics_bundle(request: Request) -> Response:
        """Download the full troubleshooting set as ONE .zip in a single action. Operator-key
        gated; fails closed (500) rather than serve a bundle that would contain a configured
        secret value."""
        _require_operator_key(request)
        try:
            payload = _bundle_bytes(request)
        except ValueError:
            logger.error("diagnostics: bundle refused — secret-scan failure")
            raise HTTPException(
                status_code=500,
                detail="Bundle assembly refused: it would contain a configured secret value.",
            ) from None
        filename = f"research-analyst-diagnostics-{datetime.now(UTC).date().isoformat()}.zip"
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ================================================================
    # Stripe billing (Stream A) — dormant until configured
    # ================================================================

    @app.post("/api/billing/checkout")
    async def billing_checkout(body: dict[str, Any], request: Request) -> JSONResponse:
        """Create a Stripe Checkout Session for a paid plan.

        Dormant (503) until Stripe is configured. Card data goes to
        Stripe's hosted page only; this service receives just the plan.
        """
        billing = settings.billing
        if not billing.stripe_secret_key:
            raise HTTPException(status_code=503, detail="Billing is not configured.")
        plan = PLANS.get(str(body.get("plan", "")))
        if plan is None:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown plan. Choose one of: {', '.join(sorted(PLANS))}.",
            )
        price_id = str(getattr(billing, plan.price_config_attr, "") or "")
        if not price_id:
            raise HTTPException(status_code=503, detail=f"Plan {plan.name} is not priced yet.")
        try:
            session = create_checkout_session(
                plan=plan,
                price_id=price_id,
                secret_key=billing.stripe_secret_key,
                success_url=billing.stripe_success_url,
                cancel_url=billing.stripe_cancel_url,
            )
        except Exception:
            logger.exception("Stripe checkout session creation failed")
            raise HTTPException(status_code=502, detail="Payment provider unreachable.") from None
        return JSONResponse({"checkout_url": session.get("url"), "session_id": session.get("id")})

    @app.post("/api/billing/webhook")
    async def billing_webhook(request: Request) -> JSONResponse:
        """Stripe webhook: grant on payment, revoke on cancellation.

        The signature is verified before anything is acted on; key
        issuance itself happens at claim time, never here.
        """
        billing = settings.billing
        if not billing.stripe_webhook_secret:
            raise HTTPException(status_code=503, detail="Billing is not configured.")
        key_store_state = request.app.state.key_store
        grant_store_state = request.app.state.grant_store
        if key_store_state is None or grant_store_state is None:
            raise HTTPException(status_code=503, detail="Billing storage is not configured.")
        payload = await request.body()
        signature = request.headers.get("stripe-signature", "")
        if not verify_signature(payload, signature, billing.stripe_webhook_secret):
            raise HTTPException(status_code=400, detail="Invalid signature.")
        try:
            event = json.loads(payload)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid payload.") from None
        price_to_plan = {
            name: str(getattr(billing, p.price_config_attr, "") or "") for name, p in PLANS.items()
        }
        outcome = handle_event(
            event,
            key_store=key_store_state,
            grant_store=grant_store_state,
            price_to_plan=price_to_plan,
        )
        return JSONResponse({"received": True, "outcome": outcome})

    @app.get("/api/billing/claim")
    async def billing_claim(request: Request, session_id: str = Query(...)) -> JSONResponse:
        """One-time key reveal for a paid checkout session.

        The raw key is returned exactly once, here; only its hash is
        ever stored. A second claim is refused (support re-issues).
        """
        key_store_state = request.app.state.key_store
        grant_store_state = request.app.state.grant_store
        if key_store_state is None or grant_store_state is None:
            raise HTTPException(status_code=503, detail="Billing is not configured.")
        try:
            claimed = claim_grant(
                session_id, key_store=key_store_state, grant_store=grant_store_state
            )
        except ValueError:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This purchase was already claimed. If you lost your key, "
                    "contact support and we will re-issue it."
                ),
            ) from None
        if claimed is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "No paid checkout found for this session yet. If you just "
                    "paid, wait a few seconds and retry."
                ),
            )
        raw_key, plan_name = claimed
        return JSONResponse(
            {
                "api_key": raw_key,
                "plan": plan_name,
                "note": "Save this key now — it is shown only once and cannot be recovered.",
            }
        )

    # ================================================================
    # Static file serving - ALL UI files served from root /
    #
    # This makes the same paths work on:
    #   - Fly.io (FastAPI serves everything)
    #   - Cloudflare Pages (static hosting, root-relative paths)
    #   - Local dev (python -m uvicorn)
    #
    # The UI references /app.js, /style.css, /sw.js, /manifest.json,
    # /icons/*, /worker.js — all at root, no /static/ prefix.
    # ================================================================

    ui_dir = settings.server.static_dir

    # Explicit routes for known UI files (registered BEFORE the catch-all mount)
    # This ensures they take priority over the StaticFiles mount

    @app.get("/manifest.json")
    async def serve_manifest() -> FileResponse:
        p = ui_dir / "manifest.json"
        if p.exists():
            return FileResponse(str(p), media_type="application/json")
        raise HTTPException(status_code=404)

    @app.get("/sw.js")
    async def serve_sw() -> FileResponse:
        p = ui_dir / "sw.js"
        if p.exists():
            return FileResponse(str(p), media_type="application/javascript")
        raise HTTPException(status_code=404)

    @app.get("/worker.js")
    async def serve_worker() -> FileResponse:
        p = ui_dir / "worker.js"
        if p.exists():
            return FileResponse(str(p), media_type="application/javascript")
        raise HTTPException(status_code=404)

    @app.get("/app.js")
    async def serve_app_js() -> FileResponse:
        p = ui_dir / "app.js"
        if p.exists():
            return FileResponse(str(p), media_type="application/javascript")
        raise HTTPException(status_code=404)

    @app.get("/style.css")
    async def serve_style_css() -> FileResponse:
        p = ui_dir / "style.css"
        if p.exists():
            return FileResponse(str(p), media_type="text/css")
        raise HTTPException(status_code=404)

    # The remaining UI files the pages reference (Stream D): help and
    # privacy pages, the theme script, the social image, and the
    # crawler files. Each existed in ui/ without a route — the Help
    # link in the app header 404'd — so they are served explicitly,
    # in the same idiom as the files above.
    @app.get("/help.html")
    async def serve_help() -> FileResponse:
        p = ui_dir / "help.html"
        if p.exists():
            return FileResponse(str(p), media_type="text/html")
        raise HTTPException(status_code=404)

    @app.get("/privacy.html")
    async def serve_privacy() -> FileResponse:
        p = ui_dir / "privacy.html"
        if p.exists():
            return FileResponse(str(p), media_type="text/html")
        raise HTTPException(status_code=404)

    @app.get("/pricing.html")
    async def serve_pricing() -> FileResponse:
        p = ui_dir / "pricing.html"
        if p.exists():
            return FileResponse(str(p), media_type="text/html")
        raise HTTPException(status_code=404)

    @app.get("/terms.html")
    async def serve_terms() -> FileResponse:
        p = ui_dir / "terms.html"
        if p.exists():
            return FileResponse(str(p), media_type="text/html")
        raise HTTPException(status_code=404)

    # Quant screen — the paid step-up inside Research Analyst (one product,
    # one key): its own page, many tickers at once. Contract for the engine
    # request it calls: docs/QUANT-BATCH-CONTRACT.md.
    @app.get("/quant")
    @app.get("/quant.html")
    async def serve_quant() -> FileResponse:
        p = ui_dir / "quant.html"
        if p.exists():
            return FileResponse(str(p), media_type="text/html")
        raise HTTPException(status_code=404)

    @app.get("/quant.js")
    async def serve_quant_js() -> FileResponse:
        p = ui_dir / "quant.js"
        if p.exists():
            return FileResponse(str(p), media_type="application/javascript")
        raise HTTPException(status_code=404)

    @app.get("/theme.js")
    async def serve_theme_js() -> FileResponse:
        p = ui_dir / "theme.js"
        if p.exists():
            return FileResponse(str(p), media_type="application/javascript")
        raise HTTPException(status_code=404)

    @app.get("/og-image.png")
    async def serve_og_image() -> FileResponse:
        p = ui_dir / "og-image.png"
        if p.exists():
            return FileResponse(str(p), media_type="image/png")
        raise HTTPException(status_code=404)

    @app.get("/robots.txt")
    async def serve_robots() -> FileResponse:
        p = ui_dir / "robots.txt"
        if p.exists():
            return FileResponse(str(p), media_type="text/plain")
        raise HTTPException(status_code=404)

    @app.get("/sitemap.xml")
    async def serve_sitemap() -> FileResponse:
        p = ui_dir / "sitemap.xml"
        if p.exists():
            return FileResponse(str(p), media_type="application/xml")
        raise HTTPException(status_code=404)

    @app.get("/llms.txt")
    async def serve_llms() -> FileResponse:
        p = ui_dir / "llms.txt"
        if p.exists():
            return FileResponse(str(p), media_type="text/plain")
        raise HTTPException(status_code=404)

    # Serve /icons/* for PWA icons
    icons_dir = ui_dir / "icons"
    if icons_dir.exists():
        app.mount("/icons", StaticFiles(directory=str(icons_dir)), name="icons")

    # Serve index.html for root /
    @app.get("/", response_class=HTMLResponse)
    async def serve_index() -> HTMLResponse:
        index_path = ui_dir / "index.html"
        if index_path.exists():
            return HTMLResponse(content=index_path.read_text())
        return HTMLResponse(
            content="<h1>Research Analyst</h1><p>UI not found.</p>",
            status_code=200,
        )

    return app


# Convenience: create app instance for uvicorn
app = create_app()
