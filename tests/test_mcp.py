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

"""MCP surface — POST /mcp (streamable HTTP, JSON-RPC 2.0).

Semantics under test:
- The endpoint exists for POST (GET stays 405: no server stream).
- Auth rides the REST components: the same KeyStore.verify, reached
  via X-RA-Key (REST's header) or Authorization: Bearer (the MCP
  client convention). With a key store configured a valid key is
  required; app-only keys get 403; the keyed lane's rate cap and
  monthly allowance apply to tools/call with REST's wording.
- The protocol subset Sail's raclient speaks: initialize ->
  notifications/initialized -> tools/call {name, arguments:{ticker}},
  plus ping and tools/list. Stateless: no session id is issued.
- The research tool returns the REST /api/research payload verbatim
  (structuredContent + a JSON text block + the markdown), and the
  quant tool returns the /api/research/quant payload verbatim —
  both are the shared _serve_* pipelines, not MCP-only computation.
- Successful tools/call invocations meter under the "mcp" label in
  the same MeteringRecorder (visible via /api/usage); failures —
  auth, limits, tool errors — are never metered.
- Tool descriptions carry the constitution: research and education
  only, no advice, no recommendation language.
- The filing_picture composite answers in three named buckets —
  filings_found, periods_covered, not_covered_named — assembled from
  the SEC EDGAR provider the pipeline reads. Every gap is named;
  absent data is reported as missing, never fabricated, and an
  unresolvable ticker is an isError result, not an empty picture.
"""
# Module: tests/test_mcp.py

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from research_analyst import server as server_mod
from research_analyst.entitlements import API_ACCESS, RA_PRO, KeyStore, MeteringRecorder
from research_analyst.enums import ReportType, SecurityType
from research_analyst.models import (
    CompanyProfile,
    FinancialStatement,
    ReportOutput,
    ResearchMetadata,
    ResearchResponse,
)
from research_analyst.server import _IPRateLimiter, create_app


class _StubOrchestrator:
    """A research pipeline that answers with a minimal real report."""

    async def run(self, request):  # noqa: ANN001, ANN202
        """Stub orchestrator run: return a canned comprehensive response for Stub Corp without
        touching any provider."""
        report = ReportOutput(
            report_type=ReportType.COMPREHENSIVE,
            ticker=request.ticker,
            title=f"{request.ticker} — Comprehensive",
            generated_at=datetime(2026, 1, 1, 12, 0, 0),
            sections=[],
        )
        return ResearchResponse(
            ticker=request.ticker,
            security_type=SecurityType.EQUITY,
            company_name="Stub Corp",
            currency="USD",
            generated_at=datetime(2026, 1, 1, 12, 0, 0),
            reports=[report],
            metadata=ResearchMetadata(data_sources=["stub"]),
        )


class _BoomOrchestrator:
    async def run(self, request):  # noqa: ARG002
        """Boom orchestrator run: always raise, so tests can verify pipeline failures surface as
        error results."""
        raise RuntimeError("STOP — pipeline must not run in gate tests")


def _client(store=None, metering=None, orchestrator=None):  # noqa: ANN001, ANN202
    """Build a test client for the app with a stub orchestrator, a wide-open rate limiter, and the
    given key store and metering recorder."""
    app = create_app(
        orchestrator=orchestrator or _StubOrchestrator(),
        rate_limiter=_IPRateLimiter(rate=1000, burst=1000),
        key_store=store,
        metering=metering,
    )
    return TestClient(app, raise_server_exceptions=False)


def _issue(store, entitlements=None, **kwargs):  # noqa: ANN001, ANN202
    """Issue a test API key in the store with the given entitlements (API access by default)."""
    return store.create("mcp-test", entitlements or {API_ACCESS}, **kwargs)


def _rpc(client, payload, raw=None, via="bearer", path="/mcp"):  # noqa: ANN001, ANN202
    """POST a JSON-RPC payload to the MCP endpoint with the key carried as a bearer token or the
    x-ra-key header."""
    headers = {}
    if raw:
        if via == "bearer":
            headers["Authorization"] = f"Bearer {raw}"
        else:
            headers["x-ra-key"] = raw
    return client.post(path, json=payload, headers=headers)


def _initialize(client, raw=None, version="2025-03-26", via="bearer", path="/mcp"):  # noqa: ANN001, ANN202
    """Send a JSON-RPC initialize request with the given protocol version, key, and auth style."""
    return _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "sail", "version": "0.14.0"},
            },
        },
        raw=raw,
        via=via,
        path=path,
    )


def _call(client, name, arguments, raw=None, req_id=2, path="/mcp"):  # noqa: ANN001, ANN202
    """Send a JSON-RPC tools/call request for a tool name and arguments to the MCP endpoint (or its
    alias)."""
    return _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        raw=raw,
        path=path,
    )


# ---------------------------------------------------------------------------
# Transport shape
# ---------------------------------------------------------------------------


def test_mcp_post_answers_and_get_is_405():
    """Verify POST initialize succeeds on /mcp and GET on the same path is 405."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    assert _initialize(client, raw).status_code == 200
    assert client.get("/mcp").status_code == 405


def test_mcp_notification_is_tolerated_with_202():
    """Verify a notifications/initialized notification is accepted with 202 and an empty body."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _rpc(client, {"jsonrpc": "2.0", "method": "notifications/initialized"}, raw=raw)
    assert r.status_code == 202
    assert r.content == b""


def test_mcp_ping():
    """Verify ping returns an empty result object with the request id echoed."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _rpc(client, {"jsonrpc": "2.0", "id": 7, "method": "ping"}, raw=raw)
    assert r.status_code == 200
    assert r.json() == {"jsonrpc": "2.0", "id": 7, "result": {}}


def test_mcp_parse_error_is_jsonrpc_32700():
    """Verify a non-JSON request body returns HTTP 400 with the -32700 parse error."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = client.post(
        "/mcp",
        content="not json",
        headers={"Authorization": f"Bearer {raw}", "Content-Type": "application/json"},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32700


def test_mcp_invalid_request_shape_is_32600():
    """Verify a non-object payload and a wrong jsonrpc version both return HTTP 400 with the -32600
    invalid-request error."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _rpc(client, [1, 2, 3], raw=raw)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32600
    r = _rpc(client, {"jsonrpc": "1.0", "id": 1, "method": "ping"}, raw=raw)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32600


def test_mcp_unknown_method_is_32601():
    """Verify an unsupported method returns the -32601 error with the request id preserved."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _rpc(client, {"jsonrpc": "2.0", "id": 9, "method": "resources/list"}, raw=raw)
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == 9
    assert body["error"]["code"] == -32601


# ---------------------------------------------------------------------------
# Auth — the REST key store, both headers, keyed-lane semantics
# ---------------------------------------------------------------------------


def test_mcp_missing_key_rejected_when_store_configured():
    """Verify initialize without a key gets 401 with the -32001 error when a key store is
    configured."""
    client = _client(store=KeyStore())
    r = _initialize(client)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == -32001


def test_mcp_invalid_key_rejected_and_never_metered():
    """Verify an unknown key gets 401 and the rejected call is never metered."""
    store = KeyStore()
    _issue(store)
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering)
    r = _call(client, "research", {"ticker": "AAA"}, raw="ra_live_not_a_real_key")
    assert r.status_code == 401
    assert metering.total_requests("anonymous") == 0
    assert metering._counts == {}


def test_mcp_revoked_key_rejected():
    """Verify a revoked key can no longer initialize (401)."""
    store = KeyStore()
    record, raw = _issue(store)
    store.revoke(record.key_id)
    client = _client(store=store)
    assert _initialize(client, raw).status_code == 401


def test_mcp_app_only_key_gets_403():
    """Verify a key holding only the app entitlement (no API access) gets 403 naming the missing API
    access."""
    store = KeyStore()
    _, raw = _issue(store, {RA_PRO})
    client = _client(store=store)
    r = _initialize(client, raw)
    assert r.status_code == 403
    assert "API access" in r.json()["error"]["message"]


def test_mcp_bearer_and_x_ra_key_both_verify():
    """Verify both auth styles (bearer and x-ra-key) initialize successfully, negotiate the protocol
    version, and receive no session id (stateless)."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    for via in ("bearer", "x-ra-key"):
        r = _initialize(client, raw, via=via)
        assert r.status_code == 200
        result = r.json()["result"]
        assert result["serverInfo"]["name"] == "research-analyst"
        assert result["protocolVersion"] == "2025-03-26"
        # Stateless: the server issues no session id for the client to echo.
        assert "mcp-session-id" not in r.headers


def test_mcp_initialize_negotiates_a_supported_version():
    """Verify initialize negotiates the protocol version: a supported client version (2025-06-18) is
    echoed back, while an unsupported one falls back to the server's 2025-03-26."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _initialize(client, raw, version="2025-06-18")
    assert r.json()["result"]["protocolVersion"] == "2025-06-18"
    r = _initialize(client, raw, version="1999-01-01")
    assert r.json()["result"]["protocolVersion"] == "2025-03-26"


def test_mcp_legacy_paid_key_accepted(monkeypatch):
    """Verify a configured legacy paid key initializes without a key store, while missing and
    unknown keys get 401."""
    monkeypatch.setattr(server_mod.settings.billing, "paid_keys", ["legacy-1"])
    client = _client(store=None)
    assert _initialize(client, "legacy-1").status_code == 200
    assert _initialize(client).status_code == 401
    assert _initialize(client, "legacy-2").status_code == 401


def test_mcp_open_when_nothing_configured_matches_rest_dev_posture():
    """Verify that with no key store and no legacy keys configured, initialize is open (the REST dev
    posture)."""
    client = _client(store=None)
    assert _initialize(client).status_code == 200


def test_mcp_allowance_exhausted_gets_429():
    """Verify a key whose monthly allowance is already used up gets HTTP 429 with the allowance
    error code and message."""
    store = KeyStore()
    record, raw = _issue(store, plan="api_pro", monthly_call_allowance=1)
    metering = MeteringRecorder()
    metering.record(record.key_id, "research")  # 1 served call this month
    client = _client(store=store, metering=metering)
    r = _call(client, "research", {"ticker": "AAA"}, raw=raw)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == -32002
    assert "allowance" in r.json()["error"]["message"]


def test_mcp_rate_cap_gets_429(monkeypatch):
    """Verify a second call inside a minute under a plan rate cap of 1 gets 429 with the rate-limit
    message."""
    monkeypatch.setitem(server_mod._PLAN_RATE_CAPS_PER_MIN, "api_pro", 1)
    store = KeyStore()
    _, raw = _issue(store, plan="api_pro")
    client = _client(store=store)
    assert _call(client, "research", {"ticker": "AAA"}, raw=raw).status_code == 200
    r = _call(client, "research", {"ticker": "AAA"}, raw=raw)
    assert r.status_code == 429
    assert "Rate limit" in r.json()["error"]["message"]


def test_mcp_unlimited_plan_has_no_rate_cap(monkeypatch):
    """Verify an unlimited-plan key is never rate-capped on MCP either:
    with the Pro cap monkeypatched to 1, an unlimited key's repeated
    calls keep succeeding."""
    monkeypatch.setitem(server_mod._PLAN_RATE_CAPS_PER_MIN, "api_pro", 1)
    store = KeyStore()
    _, raw = _issue(store, plan="unlimited")
    client = _client(store=store)
    for _ in range(3):
        assert _call(client, "research", {"ticker": "AAA"}, raw=raw).status_code == 200


# ---------------------------------------------------------------------------
# tools/list — the published contract, constitution included
# ---------------------------------------------------------------------------


def test_mcp_tools_list_publishes_all_three_tools():
    """Verify tools/list publishes exactly research, quant and filing_picture, each requiring
    a ticker and carrying the research-only, not-advice description with no advice verbs."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _rpc(client, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, raw=raw)
    tools = r.json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["research", "quant", "filing_picture"]
    for tool in tools:
        assert tool["inputSchema"]["required"] == ["ticker"]
        description = tool["description"]
        assert "Research and education only" in description
        assert "not investment advice" in description
        # The constitution binds tool descriptions too: no advice verbs.
        assert not re.search(r"\b(buy|sell|hold)\b", description, re.IGNORECASE)


def test_mcp_unknown_tool_is_32601():
    """Verify calling an unlisted tool name returns the -32601 error."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _call(client, "valuation", {"ticker": "AAA"}, raw=raw)
    assert r.status_code == 200
    assert r.json()["error"]["code"] == -32601


def test_mcp_bad_params_are_32602():
    """Verify malformed tool arguments (missing/empty/overlong/non-string ticker, bad discount rate
    or scenarios, absent arguments or tool name) all return the -32602 invalid-params error."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    cases = [
        ("research", {}),  # ticker missing
        ("research", {"ticker": ""}),  # empty
        ("research", {"ticker": "X" * 21}),  # too long (REST caps at 20)
        ("research", {"ticker": 42}),  # not a string
        ("quant", {"ticker": "AAA", "discount_rate": "high"}),
        ("quant", {"ticker": "AAA", "scenarios": {"label": "x"}}),
    ]
    for name, arguments in cases:
        r = _call(client, name, arguments, raw=raw)
        assert r.json()["error"]["code"] == -32602, (name, arguments, r.json())
    r = _rpc(
        client,
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "research"}},
        raw=raw,
    )
    assert r.json()["error"]["code"] == -32602  # arguments absent entirely
    r = _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"arguments": {"ticker": "AAA"}},
        },
        raw=raw,
    )
    assert r.json()["error"]["code"] == -32602  # tool name absent


# ---------------------------------------------------------------------------
# tools/call — research (the Sail sequence) and quant
# ---------------------------------------------------------------------------


def test_mcp_sail_sequence_research_success_and_metering():
    """Verify the exact Sail client sequence (initialize, notification, research call) succeeds,
    returns the REST payload in structuredContent plus a JSON text block, and meters once under
    the mcp label visible via /api/usage."""
    store = KeyStore()
    record, raw = _issue(store, plan="api_pro", monthly_call_allowance=100_000)
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering)

    # The exact sequence Sail's raclient performs.
    init = _initialize(client, raw)
    assert init.status_code == 200
    note = _rpc(client, {"jsonrpc": "2.0", "method": "notifications/initialized"}, raw=raw)
    assert note.status_code == 202
    r = _call(client, "research", {"ticker": "AAPL"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False

    # structuredContent is the REST payload verbatim.
    payload = result["structuredContent"]
    assert payload["ticker"] == "AAPL"
    assert payload["schema_version"] == "1.0"
    assert payload["company_name"] == "Stub Corp"
    # Sail's summary fallback: reports[0].title in the REST shape.
    assert payload["reports"][0]["title"] == "AAPL — Comprehensive"
    # A JSON text block carries the same payload for text-only clients.
    texts = [c["text"] for c in result["content"] if c["type"] == "text"]
    parsed = [json.loads(t) for t in texts if t.lstrip().startswith("{")]
    assert parsed and parsed[0]["ticker"] == "AAPL"

    # Metered once, under the distinct "mcp" label, visible via /api/usage.
    assert metering.usage(record.key_id) == {"mcp": 1}
    usage = client.get("/api/usage", headers={"x-ra-key": raw})
    assert usage.status_code == 200
    assert usage.json()["monthly_usage"] == {"mcp": 1}


def test_mcp_research_pipeline_failure_is_error_result_and_not_metered():
    """Verify a pipeline exception becomes an isError result with a traceback-free message and is
    not metered."""
    store = KeyStore()
    record, raw = _issue(store)
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering, orchestrator=_BoomOrchestrator())
    r = _call(client, "research", {"ticker": "AAA"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "Research pipeline failed" in text
    assert "Traceback" not in text  # no stack traces, ever
    assert metering.usage(record.key_id) == {}


def _stmt(year: int) -> FinancialStatement:
    """Build a FinancialStatement fixture for a fiscal year with fixed revenue, profit, asset,
    equity, cash-flow, EPS, and share values."""
    return FinancialStatement(
        period=f"FY{year}",
        period_end_date=date(year, 12, 31),
        revenue=Decimal("1000"),
        gross_profit=Decimal("400"),
        net_income=Decimal("100"),
        total_assets=Decimal("2000"),
        total_equity=Decimal("1200"),
        operating_cash_flow=Decimal("150"),
        eps_diluted=2.0,
        shares_outstanding=500,
    )


def _quant_client(store, metering, stmts):  # noqa: ANN001, ANN202
    """Build a test client whose orchestrator returns the given statements as the merged financials
    bundle and whose market provider serves a fixed TST profile."""
    from research_analyst.orchestrator import FinancialsBundle

    orch = AsyncMock()
    orch.fetch_merged_financials = AsyncMock(
        return_value=FinancialsBundle(
            financials=stmts, lead="yfinance", yf=stmts, sec=[], cvm=[], edinet=[]
        )
    )
    profile = CompanyProfile(
        ticker="TST",
        name="Test Inc",
        security_type=SecurityType.EQUITY,
        currency="USD",
        enterprise_value=5000.0,
    )
    mp = AsyncMock()
    mp.get_company_profile = AsyncMock(return_value=profile)
    mp.get_price_series = AsyncMock(side_effect=Exception("no prices"))
    with patch("research_analyst.server.MarketDataProvider", return_value=mp):
        app = create_app(
            orchestrator=orch,
            rate_limiter=_IPRateLimiter(rate=1000, burst=1000),
            key_store=store,
            metering=metering,
        )
    return TestClient(app, raise_server_exceptions=False)


def test_mcp_quant_tool_returns_rest_payload_and_meters():
    """Verify the quant tool returns the REST-shaped payload (ticker, periods, null expected value
    with its reason when no scenarios) and meters one mcp call."""
    store = KeyStore()
    record, raw = _issue(store)
    metering = MeteringRecorder()
    client = _quant_client(store, metering, [_stmt(2021 + i) for i in range(4)])
    r = _call(client, "quant", {"ticker": "TST"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    payload = result["structuredContent"]
    assert payload["ticker"] == "TST"
    assert payload["periods"] == ["FY2021", "FY2022", "FY2023", "FY2024"]
    # Same honesty as REST: absent scenarios -> null expected value + reason.
    assert payload["expected_value"]["expected"] is None
    assert payload["expected_value"]["reason"] == "no scenarios provided"
    assert metering.usage(record.key_id) == {"mcp": 1}


def test_mcp_quant_tool_with_scenarios_computes_expected_value():
    """Verify the quant tool computes the probability-weighted expected value (100) from two 50/50
    scenarios."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _quant_client(store, MeteringRecorder(), [_stmt(2021 + i) for i in range(4)])
    r = _call(
        client,
        "quant",
        {
            "ticker": "TST",
            "scenarios": [
                {"label": "up", "value": 120.0, "probability": 0.5},
                {"label": "down", "value": 80.0, "probability": 0.5},
            ],
        },
        raw=raw,
    )
    payload = r.json()["result"]["structuredContent"]
    assert payload["expected_value"]["expected"] == 100.0


def test_mcp_quant_no_statements_is_error_result():
    """Verify the quant tool with no statements returns an error result naming the ticker's missing
    statements."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _quant_client(store, MeteringRecorder(), [])
    r = _call(client, "quant", {"ticker": "ZZZ"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is True
    assert "No financial statements available for 'ZZZ'" in result["content"][0]["text"]


# ---------------------------------------------------------------------------
# tools/call — filing_picture (the composite: one call, three buckets)
# ---------------------------------------------------------------------------


class _StubEdgarProvider:
    """SEC EDGAR provider stub — fixed fixtures, no network.

    Mirrors the real provider's async context-manager shape and the
    three methods the composite reads. Class attributes are the
    fixture knobs; each test sets them before the call.
    """

    profile = None
    profile_error = None
    filings: dict = {}
    statements: list = []

    async def __aenter__(self):  # noqa: ANN202
        return self

    async def __aexit__(self, *exc):  # noqa: ANN001, ANN202
        return None

    async def get_company_profile(self, ticker):  # noqa: ANN001, ANN202
        if self.profile_error is not None:
            raise self.profile_error
        return self.profile

    async def search_filings(self, ticker, form_type="10-K", query="", limit=10):  # noqa: ANN001, ANN202
        return list(self.filings.get(form_type, []))[:limit]

    async def get_financials(self, ticker, periods=5):  # noqa: ANN001, ANN202
        return list(self.statements)[:periods]


def _filing(form: str, filed: str) -> dict:
    return {
        "filing_date": filed,
        "form_type": form,
        "description": f"Stub Corp — {form}",
        "url": "https://www.sec.gov/Archives/edgar/data/123/0000000000",
    }


def _full_stmt(year: int) -> FinancialStatement:
    return FinancialStatement(
        period=f"FY{year}",
        period_end_date=date(year, 12, 31),
        is_annual=True,
        revenue=Decimal("1000"),
        net_income=Decimal("100"),
        total_assets=Decimal("2000"),
        total_equity=Decimal("1200"),
        operating_cash_flow=Decimal("150"),
        free_cash_flow=Decimal("120"),
    )


def _stub_edgar(*, filings=None, statements=None, profile_error=None):  # noqa: ANN001, ANN202
    _StubEdgarProvider.profile = CompanyProfile(
        ticker="AAA",
        name="Stub Corp",
        security_type=SecurityType.EQUITY,
        cik="0000000123",
    )
    _StubEdgarProvider.profile_error = profile_error
    _StubEdgarProvider.filings = filings or {}
    _StubEdgarProvider.statements = statements or []
    return patch.object(server_mod, "SECEdgarProvider", _StubEdgarProvider)


def test_mcp_filing_picture_full_coverage_buckets():
    store = KeyStore()
    record, raw = _issue(store)
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering)
    filings = {
        "10-K": [_filing("10-K", "2026-01-30"), _filing("10-K", "2025-01-31")],
        "10-Q": [
            _filing("10-Q", "2026-05-02"),
            _filing("10-Q", "2025-11-01"),
            _filing("10-Q", "2025-08-02"),
        ],
        "8-K": [_filing("8-K", "2026-03-15")],
    }
    statements = [_full_stmt(2021 + i) for i in range(5)]
    with _stub_edgar(filings=filings, statements=statements):
        r = _call(client, "filing_picture", {"ticker": "AAA"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False

    payload = result["structuredContent"]
    assert payload["ticker"] == "AAA"
    assert payload["company_name"] == "Stub Corp"
    assert payload["cik"] == "0000000123"
    assert payload["source"] == "SEC EDGAR"

    found = payload["filings_found"]
    assert found["total"] == 6
    assert found["by_form"]["10-K"]["count"] == 2
    assert found["by_form"]["10-K"]["latest_filing_date"] == "2026-01-30"
    assert found["by_form"]["10-Q"]["count"] == 3
    assert found["by_form"]["8-K"]["count"] == 1

    covered = payload["periods_covered"]
    assert covered["statement_count"] == 5
    assert covered["annual_count"] == 5
    assert covered["quarterly_count"] == 0
    assert covered["earliest_period_end"] == "2021-12-31"
    assert covered["latest_period_end"] == "2025-12-31"
    assert [p["period"] for p in covered["periods"]] == [
        "FY2021",
        "FY2022",
        "FY2023",
        "FY2024",
        "FY2025",
    ]

    # Full coverage: the only named gaps are the two standing scope
    # limits — no form named missing, no line item named absent.
    gaps = payload["not_covered_named"]
    assert len(gaps) == 2
    assert any("before 2020-01-01" in g for g in gaps)
    assert any("Form 4" in g for g in gaps)
    assert not any(g.startswith(("10-K:", "10-Q:", "8-K:")) for g in gaps)
    assert not any("absent from all" in g for g in gaps)

    # The text rendering carries the same three named buckets.
    markdown = result["content"][0]["text"]
    assert "## Filings found" in markdown
    assert "## Periods covered" in markdown
    assert "## Not covered — named" in markdown

    # A JSON text block carries the same payload for text-only clients.
    texts = [c["text"] for c in result["content"] if c["type"] == "text"]
    parsed = [json.loads(t) for t in texts if t.lstrip().startswith("{")]
    assert parsed and parsed[0]["filings_found"]["total"] == 6

    # Metered once, under the "mcp" label, like the other tools.
    assert metering.usage(record.key_id) == {"mcp": 1}


def test_mcp_filing_picture_names_every_gap():
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store, metering=MeteringRecorder())
    filings = {
        "10-K": [_filing("10-K", "2026-01-30")],
        "10-Q": [_filing("10-Q", "2026-05-02"), _filing("10-Q", "2025-11-01")],
        "8-K": [],  # a core form with no filings — must be named
    }
    # Both statements lack the two cash-flow line items entirely.
    statements = [
        FinancialStatement(
            period=f"FY{year}",
            period_end_date=date(year, 12, 31),
            is_annual=True,
            revenue=Decimal("1000"),
            net_income=Decimal("100"),
            total_assets=Decimal("2000"),
            total_equity=Decimal("1200"),
        )
        for year in (2024, 2025)
    ]
    with _stub_edgar(filings=filings, statements=statements):
        r = _call(client, "filing_picture", {"ticker": "AAA"}, raw=raw)
    result = r.json()["result"]
    assert result["isError"] is False
    payload = result["structuredContent"]

    # Counts are exactly what the provider returned — nothing invented.
    assert payload["filings_found"]["total"] == 3
    assert payload["filings_found"]["by_form"]["8-K"]["count"] == 0
    assert payload["filings_found"]["by_form"]["8-K"]["latest_filing_date"] is None
    assert payload["periods_covered"]["statement_count"] == 2

    gaps = payload["not_covered_named"]
    assert any(g.startswith("8-K:") for g in gaps)
    assert any("Operating cash flow" in g and "absent from all 2" in g for g in gaps)
    assert any("Free cash flow" in g and "absent from all 2" in g for g in gaps)
    # Present line items are never named as gaps.
    assert not any("Revenue" in g and "absent" in g for g in gaps)
    assert not any("Total assets" in g and "absent" in g for g in gaps)


def test_mcp_filing_picture_no_statements_stays_missing():
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store, metering=MeteringRecorder())
    filings = {"10-K": [_filing("10-K", "2026-01-30")], "10-Q": [], "8-K": []}
    with _stub_edgar(filings=filings, statements=[]):
        r = _call(client, "filing_picture", {"ticker": "AAA"}, raw=raw)
    result = r.json()["result"]
    assert result["isError"] is False
    payload = result["structuredContent"]
    covered = payload["periods_covered"]
    assert covered["statement_count"] == 0
    assert covered["periods"] == []
    assert covered["earliest_period_end"] is None
    assert covered["latest_period_end"] is None
    gaps = payload["not_covered_named"]
    assert any("Standardized financial statements" in g for g in gaps)
    assert any(g.startswith("10-Q:") for g in gaps)
    assert any(g.startswith("8-K:") for g in gaps)


def test_mcp_filing_picture_unknown_ticker_is_error_not_fabrication():
    store = KeyStore()
    record, raw = _issue(store)
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering)
    with _stub_edgar(profile_error=ValueError("CIK not found for ticker 'ZZZZ'")):
        r = _call(client, "filing_picture", {"ticker": "ZZZZ"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "No SEC EDGAR record" in text
    assert "Traceback" not in text  # no stack traces, ever
    # A failed call is never metered.
    assert metering.usage(record.key_id) == {}


# ---------------------------------------------------------------------------
# /api/mcp alias — the same handler behind the /api/* Worker routes
# (the public hosts proxy only /api/* to the origin, so /mcp alone
# is unreachable there; the alias is the published endpoint)
# ---------------------------------------------------------------------------


def test_mcp_api_alias_initialize_and_tools_list():
    """Verify the /api/mcp alias answers initialize and lists the same research and quant tools."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _client(store=store)
    r = _initialize(client, raw, path="/api/mcp")
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "research-analyst"
    assert result["protocolVersion"] == "2025-03-26"
    r = _rpc(
        client,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        raw=raw,
        path="/api/mcp",
    )
    tools = r.json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["research", "quant", "filing_picture"]


def test_mcp_api_alias_tools_call_research():
    """Verify a research call through the alias returns the payload and meters under the mcp label,
    same handler as the primary endpoint."""
    store = KeyStore()
    record, raw = _issue(store)
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering)
    r = _call(client, "research", {"ticker": "AAPL"}, raw=raw, path="/api/mcp")
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["ticker"] == "AAPL"
    # The alias is the same handler: metering lands under "mcp" too.
    assert metering.usage(record.key_id) == {"mcp": 1}


def test_mcp_api_alias_missing_key_is_32001():
    """Verify the alias rejects a missing key with 401 and the -32001 error code, same as the
    primary endpoint."""
    client = _client(store=KeyStore())
    r = _initialize(client, path="/api/mcp")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == -32001


# ---------------------------------------------------------------------------
# Internal key class over MCP (§6, 2026-11-07): the identical pipeline,
# no allowance consulted, usage metered into the internal bucket.
# ---------------------------------------------------------------------------


def test_mcp_internal_key_end_to_end_and_metered_internally():
    """Verify an internal key runs research end to end, is metered only in the internal bucket under
    the mcp label, and sees its internal kind and usage via /api/usage."""
    store = KeyStore()
    record, raw = _issue(store, kind="internal")
    metering = MeteringRecorder()
    client = _client(store=store, metering=metering)

    init = _initialize(client, raw)
    assert init.status_code == 200
    r = _call(client, "research", {"ticker": "AAPL"}, raw=raw)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    payload = result["structuredContent"]
    assert payload["ticker"] == "AAPL"
    assert payload["company_name"] == "Stub Corp"

    # The customer bucket is untouched (no debit)…
    assert metering.usage(record.key_id) == {}
    assert metering.month_total(record.key_id) == 0
    # …and the call is recorded, stamped internal, under the "mcp" label.
    assert metering.usage(record.key_id, kind="internal") == {"mcp": 1}
    usage = client.get("/api/usage", headers={"x-ra-key": raw})
    assert usage.status_code == 200
    assert usage.json()["kind"] == "internal"
    assert usage.json()["monthly_usage"] == {"mcp": 1}


def test_mcp_internal_key_still_needs_api_access():
    """Verify an internal key without the API-access entitlement still gets 403 — entitlement checks
    are unchanged for internal keys."""
    store = KeyStore()
    _, raw = _issue(store, entitlements={RA_PRO}, kind="internal")
    client = _client(store=store, metering=MeteringRecorder())
    r = _call(client, "research", {"ticker": "AAPL"}, raw=raw)
    assert r.status_code == 403  # entitlement checks unchanged for internal


def test_mcp_quant_wacc_args_reach_the_buildup_block():
    """Verify the Wave 1 WACC arguments ride the MCP quant tool into the
    payload's wacc_buildup block, and that the inputs this sparse fixture
    cannot supply (tax rate, cost of debt, market equity) are named
    missing rather than assumed."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _quant_client(store, MeteringRecorder(), [_stmt(2021 + i) for i in range(4)])
    r = _call(
        client,
        "quant",
        {
            "ticker": "TST",
            "beta": 1.1,
            "risk_free_rate": 0.04,
            "equity_risk_premium": 0.05,
        },
        raw=raw,
    )
    assert r.status_code == 200
    payload = r.json()["result"]["structuredContent"]
    wb = payload["valuation"]["wacc_buildup"]
    assert wb["wacc"] is None  # cannot build on this fixture — honestly null
    assert "taxRate" in wb["missing"]
    assert "pretaxCostOfDebt" in wb["missing"]
    assert "currentMarketEquity" in wb["missing"]
    assert "leveredBeta" not in wb["missing"]  # it WAS supplied
    # E5 + E3 blocks ride the same payload.
    assert "net_margin" in payload["mean_reversion"]
    entries = {e["series"]: e for e in payload["lineage"]["entries"]}
    assert entries["revenue"]["periods_with_data"] == 4
    assert entries["revenue"]["as_of"] == "2024-12-31"


def test_mcp_quant_rejects_non_numeric_wacc_arg():
    """Verify a string beta is a -32602 invalid-params error, like discount_rate."""
    store = KeyStore()
    _, raw = _issue(store)
    client = _quant_client(store, MeteringRecorder(), [_stmt(2024)])
    r = _call(client, "quant", {"ticker": "TST", "beta": "high"}, raw=raw)
    body = r.json()
    assert body["error"]["code"] == -32602
    assert "beta" in body["error"]["message"]
