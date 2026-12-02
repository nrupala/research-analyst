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
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
# A separate commercial license is available for uses incompatible with
# the AGPL-3.0. See COMMERCIAL-LICENSE.md.

"""Ship-evidence diagnostics tests (standard of 2026-11-30).

Proves the four behaviours the census found missing:
  - crash capture: an unhandled exception in the server process is
    written as a structured record BEFORE the 500 leaves, and the
    record survives on disk for a fresh process to read back;
  - the bundle: one download holding every named section;
  - no leaks: a planted canary secret appears nowhere in the bundle,
    and crash records scrub secret values out of exception text;
  - access control + the send shape: the full bundle is operator-key
    gated (503 dormant / 401 unauthenticated), and sending is a
    mailto the user's own mail app runs — the app sends nothing.
"""

from __future__ import annotations

import io
import json
import sys
import threading
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from research_analyst import __version__
from research_analyst.config import settings
from research_analyst.diagnostics import (
    BUNDLE_SECTIONS,
    CrashRecorder,
    install_crash_hooks,
)
from research_analyst.server import create_app
from research_analyst.telemetry import TelemetryRecorder

CANARY = "CANARY-DO-NOT-LEAK-7f3a9c"
ADMIN = "test-admin-key"


class _BoomOrchestrator:
    async def run(self, request):  # noqa: ARG002
        """Boom orchestrator run: always raise (the research endpoint handles pipeline errors
        itself, so crash tests use the summary stub below)."""
        raise RuntimeError("boom")


class _BoomSummaryRecorder(TelemetryRecorder):
    """Telemetry recorder whose summary raises — an UNHANDLED exception inside a route, the
    crash-capture trigger."""

    def summary(self, day=None):  # noqa: ARG002
        """Summary stub: always raise, so the endpoint's exception propagates unhandled."""
        raise RuntimeError("summary boom")


def _client(tmp_path, monkeypatch, *, admin_key=ADMIN, crash_recorder=None, telemetry=None):
    """Build a test client with telemetry + crash stores in a temp state dir and the operator key
    set as given."""
    monkeypatch.setattr(settings.telemetry, "admin_key", admin_key)
    state_dir = tmp_path / "state"
    recorder = crash_recorder or CrashRecorder(
        directory=state_dir, version="9.9.9-test", commit="testcommit"
    )
    app = create_app(
        orchestrator=_BoomOrchestrator(),
        telemetry=telemetry or TelemetryRecorder(directory=state_dir),
        crash_recorder=recorder,
    )
    return TestClient(app, raise_server_exceptions=False), recorder, state_dir


def _crash_via_summary(tmp_path, monkeypatch):
    """Build a client whose telemetry summary raises unhandled, fire it, and return (client, crash
    recorder, state dir) with one crash record on file."""
    state_dir = tmp_path / "state"
    client, recorder, _ = _client(
        tmp_path, monkeypatch, telemetry=_BoomSummaryRecorder(directory=state_dir)
    )
    resp = client.get("/api/telemetry/summary", headers={"x-ra-admin-key": ADMIN})
    assert resp.status_code == 500
    return client, recorder, state_dir


# -- crash capture -------------------------------------------------------


def test_unhandled_route_exception_writes_crash_record(tmp_path, monkeypatch):
    """Verify an unhandled exception inside a route returns 500 AND leaves a structured crash
    record naming the route template, the exception and the build."""
    _, recorder, _ = _crash_via_summary(tmp_path, monkeypatch)
    records = recorder.recent()
    assert len(records) == 1
    record = records[0]
    assert record["exception_type"] == "RuntimeError"
    assert record["route"] == "/api/telemetry/summary"
    assert record["method"] == "GET"
    assert record["origin"] == "request"
    assert record["version"] == "9.9.9-test"
    assert "summary boom" in record["exception_message"]
    assert "RuntimeError" in record["traceback"]


def test_crash_record_survives_on_disk_for_a_fresh_reader(tmp_path, monkeypatch):
    """Verify the crash record is durable: a brand-new recorder over the same directory reads back
    what the dying process wrote."""
    _, _, state_dir = _crash_via_summary(tmp_path, monkeypatch)
    crash_files = list(state_dir.glob("crash-*.jsonl"))
    assert len(crash_files) == 1
    fresh = CrashRecorder(directory=state_dir)
    records = fresh.recent()
    assert len(records) == 1
    assert records[0]["exception_type"] == "RuntimeError"
    assert fresh.total_count() == 1
    assert fresh.last_crash_at() == records[0]["timestamp_utc"]


def test_interpreter_excepthook_records(tmp_path):
    """Verify the process-level hook records an interpreter-level failure (origin=interpreter)."""
    recorder = CrashRecorder(directory=tmp_path, version="9.9.9-test", commit="testcommit")
    install_crash_hooks(recorder)
    try:
        raise ValueError("interpreter level failure")
    except ValueError:
        exc_type, exc, tb = sys.exc_info()
        sys.excepthook(exc_type, exc, tb)
    records = recorder.recent()
    assert len(records) == 1
    assert records[0]["origin"] == "interpreter"
    assert records[0]["exception_type"] == "ValueError"


def test_thread_excepthook_records(tmp_path):
    """Verify an unhandled exception in a background thread is recorded (origin=thread)."""
    recorder = CrashRecorder(directory=tmp_path, version="9.9.9-test", commit="testcommit")
    install_crash_hooks(recorder)

    def _die() -> None:
        raise KeyError("thread failure")

    thread = threading.Thread(target=_die)
    thread.start()
    thread.join(timeout=10)
    records = [r for r in recorder.recent() if r["origin"] == "thread"]
    assert len(records) == 1
    assert records[0]["exception_type"] == "KeyError"


def test_crash_record_scrubs_configured_secret_values(tmp_path):
    """Verify a secret echoed inside an exception message (a provider URL carrying a key) is
    redacted before the record persists."""
    recorder = CrashRecorder(
        directory=tmp_path, version="9.9.9-test", commit="testcommit", secret_values=[CANARY]
    )
    try:
        raise RuntimeError(f"provider failed: https://example.test/v2?api_key={CANARY}")
    except RuntimeError:
        exc_type, exc, tb = sys.exc_info()
        recorder.record_exception(exc_type, exc, tb, origin="interpreter")
    record = recorder.recent()[0]
    assert CANARY not in record["exception_message"]
    assert CANARY not in record["traceback"]
    assert "[redacted]" in record["exception_message"]
    on_disk = (tmp_path / sorted(p.name for p in tmp_path.glob("crash-*.jsonl"))[0]).read_text()
    assert CANARY not in on_disk


# -- access control --------------------------------------------------------


def test_bundle_refused_without_operator_key(tmp_path, monkeypatch):
    """Verify the full bundle refuses unauthenticated and wrong-key requests (401)."""
    client, _, _ = _client(tmp_path, monkeypatch)
    assert client.get("/api/diagnostics/bundle").status_code == 401
    wrong = client.get("/api/diagnostics/bundle", headers={"x-ra-admin-key": "wrong"})
    assert wrong.status_code == 401
    assert client.get("/api/diagnostics").status_code == 401


def test_bundle_dormant_until_operator_key_configured(tmp_path, monkeypatch):
    """Verify the diagnostics surfaces stay dormant (503) while RA_TELEMETRY_ADMIN_KEY is unset —
    the telemetry pattern."""
    client, _, _ = _client(tmp_path, monkeypatch, admin_key="")
    bundle = client.get("/api/diagnostics/bundle", headers={"x-ra-admin-key": "anything"})
    assert bundle.status_code == 503
    index = client.get("/api/diagnostics", headers={"x-ra-admin-key": "anything"})
    assert index.status_code == 503


# -- the bundle ------------------------------------------------------------


def _bundle_zip(client) -> zipfile.ZipFile:
    """Fetch the bundle with the operator key and open it as a zip."""
    resp = client.get("/api/diagnostics/bundle", headers={"x-ra-admin-key": ADMIN})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "attachment" in resp.headers["content-disposition"]
    return zipfile.ZipFile(io.BytesIO(resp.content))


def test_bundle_holds_every_named_section(tmp_path, monkeypatch):
    """Verify the one-action download is ONE zip holding exactly the named sections, with a
    manifest that lists them."""
    client, _, _ = _crash_via_summary(tmp_path, monkeypatch)  # one crash on record
    client.get("/api/health")  # one ordinary request in the log extract
    zf = _bundle_zip(client)
    assert sorted(zf.namelist()) == sorted(BUNDLE_SECTIONS)
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["sections"] == BUNDLE_SECTIONS
    assert manifest["product"] == "Research Analyst"
    app_state = json.loads(zf.read("app-state.json"))
    assert app_state["version"] == __version__
    assert app_state["crash_capture"]["records_total"] == 1
    capabilities = json.loads(zf.read("capabilities.json"))["providers"]
    names = {row["provider"] for row in capabilities}
    assert {"sec_edgar", "edinet", "eia", "fred"} <= names
    assert all(isinstance(row["armed"], bool) for row in capabilities)
    crash_records = json.loads(zf.read("crash-records.json"))["crash_records"]
    assert len(crash_records) == 1
    assert crash_records[0]["exception_type"] == "RuntimeError"
    logs = zf.read("logs.txt").decode()
    assert "/api/health" in logs
    send_note = zf.read("SEND-TO-DEVELOPER.txt").decode()
    assert "info@aimlds.org" in send_note


def test_bundle_never_contains_a_configured_secret(tmp_path, monkeypatch):
    """Verify a canary planted in configuration appears NOWHERE in the bundle — state is booleans
    only — while its presence is still reported as a boolean."""
    monkeypatch.setattr(settings.billing, "stripe_secret_key", CANARY)
    monkeypatch.setattr(settings.market, "eia_api_key", CANARY + "-eia")
    client, _, _ = _client(tmp_path, monkeypatch)
    zf = _bundle_zip(client)
    for name in zf.namelist():
        body = zf.read(name)
        assert CANARY.encode() not in body, f"canary leaked into {name}"
    app_state = json.loads(zf.read("app-state.json"))
    assert app_state["configuration_present"]["stripe_secret_key"] is True
    assert app_state["configuration_present"]["eia_api_key"] is True


# -- the send affordance ---------------------------------------------------


def test_send_affordance_is_a_mailto_and_the_app_sends_nothing(tmp_path, monkeypatch):
    """Verify the diagnostics surface offers a pre-addressed mailto (product + version in the
    subject) and that the diagnostics module contains no sending machinery at all."""
    client, _, _ = _client(tmp_path, monkeypatch)
    resp = client.get("/api/diagnostics", headers={"x-ra-admin-key": ADMIN})
    assert resp.status_code == 200
    data = resp.json()
    send = data["send"]
    assert send["to"] == "info@aimlds.org"
    assert send["mailto"].startswith("mailto:info@aimlds.org?subject=")
    assert __version__ in send["subject"]
    assert data["bundle"]["sections"] == BUNDLE_SECTIONS
    module_source = (
        Path(__file__).resolve().parent.parent / "research_analyst" / "diagnostics.py"
    ).read_text()
    for forbidden in ("smtplib", "urlopen", "sendmail", "httpx", "requests.post", "socket"):
        assert forbidden not in module_source, f"diagnostics.py must not send: found {forbidden}"
