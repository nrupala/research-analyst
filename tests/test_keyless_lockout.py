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

"""Keyless lockout (Director's ruling, 2026-12-14): keys everywhere.

The hosted deployment configures its key system in settings
(RA_BILLING_API_KEYS_FILE, the KeyStore file). In that configuration
the free public lane is closed: every gated REST route and the MCP
endpoint reject a keyless call with 401, a presented key governs
exactly as before (invalid 401, no `api.access` 403, valid key served
and metered, allowance 429), and a trial is simply a key carrying a
small monthly allowance. /api/health stays open: it is the liveness
probe and serves no data. A deployment with NO key system configured
keeps the local/dev posture (nothing to verify a key against) — the
lockout binds the hosted surfaces, per the ruling's boundary.

These tests build the app the way production does: the key file is
created on disk first, settings point at it, and create_app loads
the store from settings — no store is injected.
"""
# Module: tests/test_keyless_lockout.py

from datetime import datetime

from fastapi.testclient import TestClient

from research_analyst import server as server_mod
from research_analyst.entitlements import (
    API_ACCESS,
    RA_PRO,
    KeyStore,
    MeteringRecorder,
)
from research_analyst.enums import ReportType, SecurityType
from research_analyst.models import (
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
        """Boom orchestrator run: always raise, so gate tests can tell admitted calls (500) from
        rejected ones."""
        raise RuntimeError("STOP — pipeline must not run in gate tests")


def _armed_client(tmp_path, monkeypatch, orchestrator=None, metering=None):
    """Build the app as the hosted deployment does: key file on disk,
    settings pointing at it, create_app loading the store itself.

    Returns (client, raws) where raws maps a name to (record, raw_key)
    for the keys seeded into the file.
    """
    keys_file = tmp_path / "api_keys.json"
    seed = KeyStore(keys_file)
    raws = {
        "api": seed.create(
            "api", {API_ACCESS}, plan="api_pro", monthly_call_allowance=100_000
        ),
        "app": seed.create("app", {RA_PRO}, plan="app_pro"),
        "trial": seed.create(
            "trial", {API_ACCESS}, plan="trial", monthly_call_allowance=2
        ),
    }
    monkeypatch.setattr(
        server_mod.settings.billing, "api_keys_file", str(keys_file)
    )
    app = create_app(
        orchestrator=orchestrator or _BoomOrchestrator(),
        rate_limiter=_IPRateLimiter(rate=1000, burst=1000),
        metering=metering,
    )
    return TestClient(app, raise_server_exceptions=False), raws


def _rpc(client, payload, raw=None):
    """POST a JSON-RPC payload to /mcp, carrying the key as a bearer <redacted> when given."""
    headers = {"Authorization": f"Bearer {raw}"} if raw else {}
    return client.post("/mcp", json=payload, headers=headers)


# ---------------------------------------------------------------------------
# REST: the keyless lane is closed on the gated routes
# ---------------------------------------------------------------------------


def test_keyless_research_rejected_when_key_system_configured(tmp_path, monkeypatch):
    """Verify a keyless POST /api/research gets 401 naming the key header once a key system is
    configured in settings."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = client.post("/api/research", json={"ticker": "AAA"})
    assert r.status_code == 401
    assert "X-RA-Key" in r.json()["detail"]


def test_keyless_resolve_rejected_when_key_system_configured(tmp_path, monkeypatch):
    """Verify a keyless POST /api/resolve gets 401 once a key system is configured."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = client.post("/api/resolve", json={"query": "Apple"})
    assert r.status_code == 401


def test_keyless_compare_rejected_when_key_system_configured(tmp_path, monkeypatch):
    """Verify a keyless POST /api/compare gets 401 once a key system is configured."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = client.post("/api/compare", json={"tickers": ["AAA", "BBB"]})
    assert r.status_code == 401


def test_keyless_quant_rejected_when_key_system_configured(tmp_path, monkeypatch):
    """Verify a keyless GET /api/research/quant gets 401 — the gate fires before the engine runs.
    """
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = client.get("/api/research/quant", params={"ticker": "AAA"})
    assert r.status_code == 401


def test_keyless_quant_presets_rejected_and_keyed_admitted(tmp_path, monkeypatch):
    """Verify the quant-lab presets route (same gate pair via _quant_lab_gate) rejects keyless
    calls and admits a valid API key."""
    client, raws = _armed_client(tmp_path, monkeypatch)
    assert client.get("/api/research/quant/presets").status_code == 401
    _, raw = raws["api"]
    r = client.get("/api/research/quant/presets", headers={"x-ra-key": raw})
    assert r.status_code == 200
    assert "presets" in r.json()


# ---------------------------------------------------------------------------
# REST: presented keys govern exactly as before
# ---------------------------------------------------------------------------


def test_keyed_research_admitted_and_metered(tmp_path, monkeypatch):
    """Verify a valid API key is served and its served call is metered under the research label.
    """
    metering = MeteringRecorder()
    client, raws = _armed_client(
        tmp_path, monkeypatch, orchestrator=_StubOrchestrator(), metering=metering
    )
    record, raw = raws["api"]
    r = client.post("/api/research", json={"ticker": "AAA"}, headers={"x-ra-key": raw})
    assert r.status_code == 200
    assert metering.usage(record.key_id) == {"research": 1}


def test_invalid_key_rejected_with_existing_shape(tmp_path, monkeypatch):
    """Verify an unknown key gets the keyed lane's existing 401 and detail wording."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = client.post(
        "/api/research",
        json={"ticker": "AAA"},
        headers={"x-ra-key": "ra_live_not_a_real_key"},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "The API key provided is not valid."


def test_app_only_key_gets_403(tmp_path, monkeypatch):
    """Verify a valid key without api.access gets the existing 403 naming the missing access."""
    client, raws = _armed_client(tmp_path, monkeypatch)
    _, raw = raws["app"]
    r = client.post("/api/research", json={"ticker": "AAA"}, headers={"x-ra-key": raw})
    assert r.status_code == 403
    assert "API access" in r.json()["detail"]


def test_trial_key_is_a_key_with_an_allowance(tmp_path, monkeypatch):
    """Verify the ruling's trial shape needs no new machinery: a key with a small monthly
    allowance is admitted below it and gets the allowance 429 at it."""
    metering = MeteringRecorder()
    client, raws = _armed_client(tmp_path, monkeypatch, metering=metering)
    record, raw = raws["trial"]
    metering.record(record.key_id, "research")
    metering.record(record.key_id, "research")  # allowance of 2 already served
    r = client.post("/api/research", json={"ticker": "AAA"}, headers={"x-ra-key": raw})
    assert r.status_code == 429
    assert "allowance" in r.json()["detail"]


# ---------------------------------------------------------------------------
# MCP: keyless rejected, keyed served and metered under the "mcp" label
# ---------------------------------------------------------------------------


def test_keyless_mcp_tools_list_rejected(tmp_path, monkeypatch):
    """Verify a keyless MCP tools/list is rejected with the endpoint's 401 JSON-RPC error."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = _rpc(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == -32001


def test_keyless_mcp_tools_call_rejected(tmp_path, monkeypatch):
    """Verify a keyless MCP tools/call is rejected before any tool runs."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "research", "arguments": {"ticker": "AAPL"}},
        },
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == -32001


def test_keyed_mcp_call_served_and_metered(tmp_path, monkeypatch):
    """Verify a keyed MCP research call succeeds and meters once under the mcp label."""
    metering = MeteringRecorder()
    client, raws = _armed_client(
        tmp_path, monkeypatch, orchestrator=_StubOrchestrator(), metering=metering
    )
    record, raw = raws["api"]
    r = _rpc(
        client,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "research", "arguments": {"ticker": "AAPL"}},
        },
        raw=raw,
    )
    assert r.status_code == 200
    assert r.json()["result"]["isError"] is False
    assert metering.usage(record.key_id) == {"mcp": 1}


# ---------------------------------------------------------------------------
# The boundaries: health probe open; unconfigured deployment unchanged
# ---------------------------------------------------------------------------


def test_health_stays_open_when_armed(tmp_path, monkeypatch):
    """Verify /api/health answers keyless even in the locked deployment — it is the liveness
    probe and serves no data."""
    client, _ = _armed_client(tmp_path, monkeypatch)
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_unconfigured_deployment_keeps_local_posture():
    """Verify that with no key system configured anywhere, a keyless call is still admitted —
    the lockout binds configured (hosted) deployments, not a bare local run."""
    app = create_app(
        orchestrator=_BoomOrchestrator(),
        rate_limiter=_IPRateLimiter(rate=1000, burst=1000),
    )
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/research", json={"ticker": "AAA"})
    assert r.status_code == 500  # admitted; pipeline boomed
