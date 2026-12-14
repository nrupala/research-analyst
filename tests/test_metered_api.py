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

"""Stream B / F1.2 — the keyed analysis-API lane.

Semantics under test:
- No key header -> the free public lane, untouched.
- A presented key governs by its own entitlements: invalid/revoked 401,
  no `api.access` 403, `api.access` admitted subject to the per-key
  rate cap and the monthly allowance (429 when either is exhausted).
- The allowance counts SERVED calls (metered after the pipeline runs),
  so tests seed the recorder to represent already-served calls.
- /api/usage reports the month truthfully: per-endpoint monthly
  counts, the allowance, and the remaining calls.
- Metering counts persist to disk when a path is configured, so a
  restart never resets a customer's usage.
"""
# Module: tests/test_metered_api.py

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from research_analyst import server as server_mod
from research_analyst.entitlements import (
    API_ACCESS,
    RA_PRO,
    TWF_PRO,
    KeyStore,
    MeteringRecorder,
)
from research_analyst.server import create_app


class _BoomOrchestrator:
    async def run(self, request):  # noqa: ARG002
        """Boom orchestrator run: always raise, so gate tests can tell admitted calls (500) from
        rejected ones."""
        raise RuntimeError("STOP — pipeline must not run in gate tests")


def _client(store=None, metering=None):
    """Build a test client with the boom orchestrator (admitted calls surface as 500) and the given
    key store and metering recorder."""
    app = create_app(
        orchestrator=_BoomOrchestrator(), key_store=store, metering=metering
    )
    return TestClient(app, raise_server_exceptions=False)


def _research(client, raw=None):
    """POST a research request for AAA, carrying the given raw key in the x-ra-key header when
    present."""
    headers = {"x-ra-key": raw} if raw else {}
    return client.post("/api/research", json={"ticker": "AAA"}, headers=headers)


def test_keyless_call_uses_public_lane():
    """Verify a keyless call is admitted on the public lane (the boom orchestrator's 500 proves
    admission, not rejection)."""
    client = _client()
    assert _research(client).status_code == 500  # admitted; pipeline boomed


def test_api_access_key_admitted():
    """Verify a key with the API-access entitlement and an allowance is admitted through the gate.
    """
    store = KeyStore()
    _, raw = store.create("api", {API_ACCESS}, plan="api_pro",
                          monthly_call_allowance=100_000)
    client = _client(store=store)
    assert _research(client, raw).status_code == 500


def test_twf_bundle_key_admitted_via_bundle_api_access():
    """Verify a Think With Finance bundle key is admitted via the bundle's API access."""
    store = KeyStore()
    _, raw = store.create("twf", {TWF_PRO})
    client = _client(store=store)
    assert _research(client, raw).status_code == 500


def test_app_only_key_gets_403():
    """Verify an app-only key gets 403 naming the missing API access."""
    store = KeyStore()
    _, raw = store.create("app", {RA_PRO}, plan="app_pro")
    client = _client(store=store)
    r = _research(client, raw)
    assert r.status_code == 403
    assert "API access" in r.json()["detail"]


def test_invalid_key_gets_401():
    """Verify an unknown key gets 401."""
    store = KeyStore()
    store.create("api", {API_ACCESS})
    client = _client(store=store)
    assert _research(client, "ra_live_not_a_real_key").status_code == 401


def test_revoked_key_gets_401():
    """Verify a revoked key gets 401."""
    store = KeyStore()
    record, raw = store.create("api", {API_ACCESS})
    store.revoke(record.key_id)
    client = _client(store=store)
    assert _research(client, raw).status_code == 401


def test_legacy_paid_key_passes_the_gate(monkeypatch):
    """Verify a configured legacy paid key passes the gate without a key-store record."""
    monkeypatch.setattr(server_mod.settings.billing, "paid_keys", ["legacy-1"])
    client = _client()
    assert _research(client, "legacy-1").status_code == 500


def test_allowance_exhausted_gets_429():
    """Verify a key at its monthly allowance gets 429 naming the allowance."""
    store = KeyStore()
    record, raw = store.create("api", {API_ACCESS}, plan="api_pro",
                               monthly_call_allowance=2)
    metering = MeteringRecorder()
    metering.record(record.key_id, "research")
    metering.record(record.key_id, "research")  # 2 served calls this month
    client = _client(store=store, metering=metering)
    r = _research(client, raw)
    assert r.status_code == 429
    assert "allowance" in r.json()["detail"]


def test_allowance_not_yet_reached_admits():
    """Verify a key below its monthly allowance (counting all endpoints) is admitted."""
    store = KeyStore()
    record, raw = store.create("api", {API_ACCESS}, plan="api_pro",
                               monthly_call_allowance=3)
    metering = MeteringRecorder()
    metering.record(record.key_id, "research")
    metering.record(record.key_id, "quant")
    client = _client(store=store, metering=metering)
    assert _research(client, raw).status_code == 500


def test_no_allowance_means_no_allowance_cap():
    """Verify a key with no allowance set is never capped by usage volume."""
    store = KeyStore()
    record, raw = store.create("api", {API_ACCESS})
    metering = MeteringRecorder()
    for _ in range(50):
        metering.record(record.key_id, "research")
    client = _client(store=store, metering=metering)
    assert _research(client, raw).status_code == 500


def test_rate_cap_gets_429(monkeypatch):
    """Verify the third call inside a minute under a plan rate cap of 2 gets 429 with the rate-limit
    message."""
    monkeypatch.setitem(server_mod._PLAN_RATE_CAPS_PER_MIN, "api_pro", 2)
    store = KeyStore()
    _, raw = store.create("api", {API_ACCESS}, plan="api_pro")
    client = _client(store=store)
    assert _research(client, raw).status_code == 500
    assert _research(client, raw).status_code == 500
    r = _research(client, raw)
    assert r.status_code == 429
    assert "Rate limit" in r.json()["detail"]


def test_unlimited_plan_has_no_rate_cap(monkeypatch):
    """Verify a key on the unlimited plan is never rate-capped: with the
    Pro cap monkeypatched to 1, a Pro key gets 429 on its second call
    while an unlimited key is still admitted on its fifth. The per-IP
    limiter is raised out of the way (the lockout tests' pattern) so
    only the per-key cap can bite."""
    monkeypatch.setitem(server_mod._PLAN_RATE_CAPS_PER_MIN, "api_pro", 1)
    store = KeyStore()
    _, raw_pro = store.create("api", {API_ACCESS}, plan="api_pro")
    _, raw_unlimited = store.create("director", {API_ACCESS}, plan="unlimited")
    app = create_app(
        orchestrator=_BoomOrchestrator(),
        key_store=store,
        rate_limiter=server_mod._IPRateLimiter(rate=1000, burst=1000),
    )
    client = TestClient(app, raise_server_exceptions=False)
    assert _research(client, raw_pro).status_code == 500
    assert _research(client, raw_pro).status_code == 429
    for _ in range(5):
        assert _research(client, raw_unlimited).status_code == 500


def test_usage_reports_month_truthfully():
    """Verify /api/usage reports the month truthfully: per-endpoint month counts, total, allowance,
    and remaining, while the legacy day field counts only today."""
    store = KeyStore()
    record, raw = store.create("api", {API_ACCESS}, plan="api_team",
                               monthly_call_allowance=1_000_000)
    metering = MeteringRecorder()
    first_of_month = datetime.now(UTC).strftime("%Y-%m-01")
    metering.record(record.key_id, "research")  # today
    metering.record(record.key_id, "research", day=first_of_month)
    metering.record(record.key_id, "quant", day=first_of_month)
    metering.record(record.key_id, "research", day="2020-01-15")  # old month
    client = _client(store=store, metering=metering)
    r = client.get("/api/usage", headers={"x-ra-key": raw})
    assert r.status_code == 200
    data = r.json()
    assert data["plan"] == "api_team"
    assert data["monthly_usage"] == {"research": 2, "quant": 1}
    assert data["monthly_total_requests"] == 3
    assert data["monthly_call_allowance"] == 1_000_000
    assert data["monthly_remaining"] == 1_000_000 - 3
    # Day fields stay for back-compat and count only today.
    assert data["total_requests"] == 1


def test_metering_persistence_round_trip(tmp_path):
    """Verify metering persists to disk and reloads, with buckets older than the ~92-day prune
    window dropped by design."""
    path = tmp_path / "metering.json"
    rec = MeteringRecorder(path=path)
    rec.record("key_a", "research")
    rec.record("key_a", "research", day="2020-01-15")  # ancient bucket
    rec2 = MeteringRecorder(path=path)
    assert rec2.usage("key_a") == {"research": 1}
    # Buckets older than ~92 days are pruned on load by design, so the
    # ancient record does not come back; the current month is intact.
    assert rec2.month_total("key_a", month="2020-01") == 0
    assert rec2.month_total("key_a") == 1


def test_metering_month_aggregation_ignores_other_months():
    """Verify month aggregation counts only the requested month's records, across endpoints."""
    rec = MeteringRecorder()
    rec.record("key_a", "research", day="2026-10-02")
    rec.record("key_a", "research", day="2026-10-31")
    rec.record("key_a", "quant", day="2026-09-30")
    assert rec.month_usage("key_a", month="2026-10") == {"research": 2}
    assert rec.month_total("key_a", month="2026-10") == 2


# ---------------------------------------------------------------------------
# Internal key class (§6, 2026-11-07): full pipeline, no toll, stamped.
# Served-call metering is seeded on the recorder, this file's convention
# (a pipeline-failed call is never metered, so the Boom orchestrator's
# 500 proves admission only).
# ---------------------------------------------------------------------------


def test_internal_key_admitted_through_the_same_gates():
    """Verify an internal key with API access is admitted through the same gates as a customer key.
    """
    store = KeyStore()
    _, raw = store.create("ops", {API_ACCESS}, kind="internal")
    client = _client(store=store, metering=MeteringRecorder())
    assert _research(client, raw).status_code == 500  # admitted; pipeline ran


def test_internal_key_still_needs_api_access():
    """Verify an internal key without API access still gets 403."""
    store = KeyStore()
    _, raw = store.create("ops-app", {RA_PRO}, kind="internal")
    client = _client(store=store)
    assert _research(client, raw).status_code == 403  # the checks unchanged


def test_internal_usage_lands_in_the_internal_bucket_only():
    """Verify internal records land only in the internal bucket: the customer (billing) bucket stays
    untouched while internal usage and totals are recorded."""
    store = KeyStore()
    record, _ = store.create("ops", {API_ACCESS}, kind="internal")
    metering = MeteringRecorder()
    metering.record(record.key_id, "research", kind="internal")
    metering.record(record.key_id, "mcp", kind="internal")
    # Customer bucket — the billing truth — is untouched: no debit.
    assert metering.month_total(record.key_id) == 0
    assert metering.usage(record.key_id) == {}
    # The usage is recorded, stamped internal.
    assert metering.month_total(record.key_id, kind="internal") == 2
    assert metering.usage(record.key_id, kind="internal") == {
        "research": 1,
        "mcp": 1,
    }


def test_internal_key_never_trips_an_allowance_gate():
    """Verify internal usage never trips an allowance gate, however much is recorded."""
    store = KeyStore()
    record, raw = store.create("ops", {API_ACCESS}, kind="internal")
    metering = MeteringRecorder()
    for _ in range(50):
        metering.record(record.key_id, "research", kind="internal")
    client = _client(store=store, metering=metering)
    assert _research(client, raw).status_code == 500


def test_usage_views_are_stamped_and_class_separate():
    """Verify each key's usage view is stamped with its own class (customer or internal), counts
    only its own calls, and internal keys report no allowance or remaining."""
    store = KeyStore()
    cust, cust_raw = store.create(
        "cust", {API_ACCESS}, plan="api_pro", monthly_call_allowance=100_000
    )
    internal, int_raw = store.create("ops", {API_ACCESS}, kind="internal")
    metering = MeteringRecorder()
    metering.record(cust.key_id, "research")
    metering.record(internal.key_id, "research", kind="internal")
    client = _client(store=store, metering=metering)
    cust_view = client.get("/api/usage", headers={"x-ra-key": cust_raw}).json()
    assert cust_view["kind"] == "customer"
    assert cust_view["monthly_total_requests"] == 1  # its own call only
    int_view = client.get("/api/usage", headers={"x-ra-key": int_raw}).json()
    assert int_view["kind"] == "internal"
    assert int_view["monthly_total_requests"] == 1  # its own internal call
    assert int_view["monthly_call_allowance"] is None
    assert int_view["monthly_remaining"] is None


def test_operator_summary_reports_internal_separately(monkeypatch):
    """Verify the operator telemetry summary reports customer and internal usage as separate classes
    with their own totals, endpoints, and active keys, and refuses non-operators."""
    monkeypatch.setattr(server_mod.settings.telemetry, "admin_key", "test-admin")
    store = KeyStore()
    cust, _ = store.create("cust", {API_ACCESS})
    internal, _ = store.create("ops", {API_ACCESS}, kind="internal")
    metering = MeteringRecorder()
    metering.record(cust.key_id, "research")
    metering.record(cust.key_id, "research")
    metering.record(internal.key_id, "research", kind="internal")
    metering.record(internal.key_id, "mcp", kind="internal")
    client = _client(store=store, metering=metering)
    r = client.get(
        "/api/telemetry/summary", headers={"x-ra-admin-key": "test-admin"}
    )
    assert r.status_code == 200
    usage = r.json()["api_usage"]
    assert usage["customer"]["total_requests"] == 2
    assert usage["customer"]["by_endpoint"] == {"research": 2}
    assert usage["customer"]["keys_active"] == 1
    assert usage["internal"]["total_requests"] == 2
    assert usage["internal"]["by_endpoint"] == {"research": 1, "mcp": 1}
    assert usage["internal"]["keys_active"] == 1
    # And the operator surface still refuses non-operators.
    assert client.get("/api/telemetry/summary").status_code == 401


def test_metering_buckets_split_persist_and_sink_stays_customer_only(tmp_path):
    """Verify the customer and internal buckets split, persist across a reload, and the billing sink
    only ever sees customer usage."""
    path = tmp_path / "metering.json"
    events = []
    rec = MeteringRecorder(sink=lambda k, e, d: events.append(k), path=path)
    rec.record("key_c", "research")
    rec.record("key_i", "research", kind="internal")
    rec.record("key_i", "mcp", kind="internal")
    assert events == ["key_c"]  # the billing sink never sees internal usage
    assert rec.day_totals()["total_requests"] == 1
    internal_totals = rec.day_totals(kind="internal")
    assert internal_totals["total_requests"] == 2
    assert internal_totals["by_endpoint"] == {"research": 1, "mcp": 1}
    assert internal_totals["keys_active"] == 1
    rec2 = MeteringRecorder(path=path)
    assert rec2.day_totals()["total_requests"] == 1
    assert rec2.day_totals(kind="internal")["total_requests"] == 2
    assert rec2.month_total("key_i") == 0
    assert rec2.month_total("key_i", kind="internal") == 2


def test_no_http_route_mints_keys():
    """Verify no HTTP route mints keys — POST /api/keys is 404/405 anonymously and with a customer
    key alike; minting is an operator act on the key file."""
    store = KeyStore()
    _, raw = store.create("cust", {API_ACCESS})
    client = _client(store=store)
    # Minting is an operator act on the key file itself; the API surface
    # exposes no mint route — anonymously, or with a customer key.
    body = {"label": "x", "kind": "internal"}
    assert client.post("/api/keys", json=body).status_code in (404, 405)
    assert client.post(
        "/api/keys", json=body, headers={"x-ra-key": raw}
    ).status_code in (404, 405)
