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

"""Ship-evidence diagnostics — crash capture + the troubleshooting bundle.

The house ship-evidence standard (2026-11-30): every product ships with
proper logs, crash capture, and ONE extractable diagnostics bundle the
user can send to the developer. This module is RA's implementation:

  - Crash capture: the app writes its own failure record BEFORE it
    dies — an unhandled exception in the server process (a route that
    raises, a background thread, interpreter-level failure) lands as a
    structured record in crash-YYYY-MM-DD.jsonl in the state
    directory, daily rotation, pruned to the retention window.
  - The bundle: one .zip holding the full troubleshooting set — a
    manifest, app state, capability state, a recent log extract, and
    the crash records — assembled from OPERATIONAL FACTS ONLY.

Content rules (the privacy line, same as telemetry.py):
  - no user data, no request bodies, no query strings, no IP addresses
  - route TEMPLATE only ("/api/research", never the raw URL)
  - configuration is reported as presence booleans — a secret VALUE
    never enters a record or the bundle; the bundle builder scans its
    own output for configured secret values and fails closed instead
    of serving a bundle that contains one
  - the app SENDS nothing, ever: the bundle is a download, and the
    send-to-developer step is a mailto the user's own mail app runs
"""
# Module: research_analyst/diagnostics.py | Version: 0.1.0 | Updated: 2026-12-01

from __future__ import annotations

import io
import json
import logging
import sys
import threading
import traceback
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any

logger = logging.getLogger(__name__)

DEVELOPER_EMAIL = "info@aimlds.org"
PRODUCT_NAME = "Research Analyst"

# The bundle's named sections — the manifest lists exactly these, and
# the tests assert every one is present in the archive.
BUNDLE_SECTIONS = [
    "manifest.json",
    "app-state.json",
    "capabilities.json",
    "logs.txt",
    "crash-records.json",
    "SEND-TO-DEVELOPER.txt",
]


def _today() -> str:
    """Return today's UTC date as an ISO string, the rotation key for crash files."""
    return datetime.now(UTC).date().isoformat()


def _now_iso() -> str:
    """Return the current UTC instant as an ISO-8601 string for record timestamps."""
    return datetime.now(UTC).isoformat()


def scrub_secrets(text: str, secret_values: list[str]) -> str:
    """Replace every configured secret value in the text with a redaction marker; empty values are
    ignored."""
    for secret in secret_values:
        if secret and secret in text:
            text = text.replace(secret, "[redacted]")
    return text


def configured_secret_values(settings: Any) -> list[str]:
    """Collect the configured secret VALUES from settings for scrubbing and fail-closed bundle
    scanning — values only, never names paired with them, and never logged."""
    values: list[str] = []
    billing = settings.billing
    values += [
        billing.stripe_secret_key,
        billing.stripe_webhook_secret,
        *billing.paid_keys,
    ]
    market = settings.market
    values += [
        market.alpha_vantage_key,
        market.tiingo_api_key,
        market.edinet_api_key,
        market.eia_api_key,
        market.fred_api_key,
    ]
    if settings.telemetry.admin_key:
        values.append(settings.telemetry.admin_key)
    return [v for v in values if v]


class CrashRecorder:
    """Durable store for the app's own failure records.

    One JSON object per line in crash-YYYY-MM-DD.jsonl inside the
    state directory (the same directory family as the key store,
    metering and telemetry). Every write is best-effort: recording a
    crash must never raise into the dying process.
    """

    def __init__(
        self,
        directory: str | Path | None = None,
        retention_days: int = 90,
        version: str = "",
        commit: str = "",
        secret_values: list[str] | None = None,
    ) -> None:
        """Create a crash store rooted at the given directory (None = in-memory only), pruning
        crash files older than the retention window. Secret values are scrubbed from record text
        before it is persisted."""
        self._dir = Path(directory) if directory else None
        self._retention_days = max(1, retention_days)
        self._version = version
        self._commit = commit
        self._secret_values = [s for s in (secret_values or []) if s]
        self._lock = threading.RLock()
        self._records: list[dict[str, Any]] = []
        if self._dir is not None:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._prune()

    @property
    def persistent(self) -> bool:
        """Whether records are written to disk (False = in-memory only)."""
        return self._dir is not None

    def _scrub(self, text: str) -> str:
        """Replace any configured secret value in the text with a redaction marker — a provider
        error can echo a URL carrying a key, and a crash record must never persist it."""
        return scrub_secrets(text, self._secret_values)

    def record_exception(
        self,
        exc_type: type[BaseException],
        exc: BaseException,
        tb: TracebackType | None,
        *,
        route: str | None = None,
        method: str | None = None,
        origin: str = "unhandled",
    ) -> dict[str, Any]:
        """Persist one structured failure record and return it; never raises.

        Context is operational only: the route TEMPLATE and method for
        a request failure, never a URL, body, header or address.
        """
        record: dict[str, Any] = {
            "timestamp_utc": _now_iso(),
            "version": self._version,
            "commit": self._commit,
            "origin": origin,
            "exception_type": exc_type.__name__,
            "exception_message": self._scrub(str(exc)),
            "traceback": self._scrub(
                "".join(traceback.format_exception(exc_type, exc, tb))
            ),
        }
        if route is not None:
            record["route"] = route
        if method is not None:
            record["method"] = method
        with self._lock:
            self._records.append(record)
            if self._dir is not None:
                try:
                    path = self._dir / f"crash-{_today()}.jsonl"
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(record) + "\n")
                except OSError:
                    logger.warning("diagnostics: crash record write failed", exc_info=True)
        return record

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return the most recent crash records (oldest first), read from disk when persistent so a
        restarted process still reports its predecessor's failures."""
        with self._lock:
            if self._dir is None:
                return list(self._records[-limit:])
            records: list[dict[str, Any]] = []
            try:
                for file in sorted(self._dir.glob("crash-*.jsonl")):
                    for line in file.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if line:
                            try:
                                records.append(json.loads(line))
                            except json.JSONDecodeError:
                                continue
            except OSError:
                logger.warning("diagnostics: crash record read failed", exc_info=True)
                return list(self._records[-limit:])
            return records[-limit:]

    def total_count(self) -> int:
        """Return how many crash records the store holds (disk files when persistent, else this
        process's memory)."""
        with self._lock:
            if self._dir is None:
                return len(self._records)
            total = 0
            try:
                for file in self._dir.glob("crash-*.jsonl"):
                    total += sum(
                        1 for line in file.read_text(encoding="utf-8").splitlines() if line.strip()
                    )
            except OSError:
                return len(self._records)
            return total

    def last_crash_at(self) -> str | None:
        """Return the timestamp of the most recent crash record, or None when the store is empty."""
        records = self.recent(1)
        if not records:
            return None
        value = records[-1].get("timestamp_utc")
        return str(value) if value else None

    def install_hooks(self) -> None:
        """Install process-level crash hooks (interpreter + thread) that record through this store,
        chaining to whatever hooks were there before."""
        install_crash_hooks(self)

    def _prune(self) -> None:
        """Delete crash files older than the retention window; failures are logged, not raised."""
        if self._dir is None:
            return
        cutoff = (datetime.now(UTC).date() - timedelta(days=self._retention_days)).isoformat()
        try:
            for file in self._dir.glob("crash-*.jsonl"):
                day = file.stem.removeprefix("crash-")
                if day < cutoff:
                    file.unlink(missing_ok=True)
        except OSError:
            logger.warning("diagnostics: crash file prune failed", exc_info=True)


# -- process-level hooks ------------------------------------------------

_active_recorder: CrashRecorder | None = None
_hooks_installed = False
_previous_excepthook = sys.excepthook
_previous_threading_hook = threading.excepthook


def install_crash_hooks(recorder: CrashRecorder) -> None:
    """Point the process crash hooks at the given recorder, installing them once; later calls only
    re-point the active recorder (the last app built owns the process)."""
    global _active_recorder, _hooks_installed
    _active_recorder = recorder
    if _hooks_installed:
        return
    _hooks_installed = True

    def _excepthook(
        exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
    ) -> None:
        """Record an interpreter-level unhandled exception, then chain to the previous hook."""
        if _active_recorder is not None and not issubclass(exc_type, KeyboardInterrupt):
            _active_recorder.record_exception(exc_type, exc, tb, origin="interpreter")
        _previous_excepthook(exc_type, exc, tb)

    def _threading_hook(args: threading.ExceptHookArgs) -> None:
        """Record an unhandled exception in a background thread, then chain to the previous hook."""
        if _active_recorder is not None:
            exc = args.exc_value
            if exc is None:
                exc = RuntimeError("thread failed without an exception value")
            _active_recorder.record_exception(
                args.exc_type, exc, args.exc_traceback, origin="thread"
            )
        _previous_threading_hook(args)

    sys.excepthook = _excepthook
    threading.excepthook = _threading_hook


# -- the bundle ----------------------------------------------------------


def send_subject(version: str, commit: str) -> str:
    """Return the pre-formed email subject naming the product and the build the bundle came from."""
    return f"{PRODUCT_NAME} diagnostics — v{version} ({commit})"


def send_mailto(version: str, commit: str) -> str:
    """Return the pre-addressed mailto URL for the send-to-developer step; the user's own mail app
    executes it — this app never sends."""
    from urllib.parse import quote

    return f"mailto:{DEVELOPER_EMAIL}?subject={quote(send_subject(version, commit))}"


def build_bundle(
    *,
    version: str,
    commit: str,
    generated_at: str,
    app_state: dict[str, Any],
    capabilities: list[dict[str, Any]],
    log_lines: list[str],
    crash_records: list[dict[str, Any]],
    secret_values: list[str],
) -> bytes:
    """Assemble the full troubleshooting set as ONE .zip and return its bytes.

    Fails closed: if any configured secret value appears anywhere in
    the assembled text, raise ValueError instead of producing a bundle
    that leaks it. Sections carry operational facts only, so a leak
    here means a programming error upstream — never serve it.
    """
    manifest = {
        "product": PRODUCT_NAME,
        "version": version,
        "commit": commit,
        "generated_at_utc": generated_at,
        "sections": BUNDLE_SECTIONS,
        "contents_note": (
            "Operational facts only: no user data, no request bodies, "
            "no configuration values — presence booleans only."
        ),
        "log_source": "the service's structured request log (telemetry JSONL), most recent lines",
    }
    send_text = (
        f"Send this bundle to the developer\n"
        f"==================================\n\n"
        f"1. Download the bundle file (you have it — this note is inside it).\n"
        f"2. Open your own email app and write to: {DEVELOPER_EMAIL}\n"
        f"3. Subject: {send_subject(version, commit)}\n"
        f"4. Attach the bundle .zip and send.\n\n"
        f"Research Analyst itself never sends anything — the send is yours,\n"
        f"from your mail app, only when you choose. The bundle holds the\n"
        f"app's own operational facts (logs, crash records, version and\n"
        f"capability state). It holds no user data and no secret values.\n"
    )
    text_members: dict[str, str] = {
        "manifest.json": json.dumps(manifest, indent=2),
        "app-state.json": json.dumps(app_state, indent=2),
        "capabilities.json": json.dumps({"providers": capabilities}, indent=2),
        "logs.txt": "\n".join(log_lines) + ("\n" if log_lines else ""),
        "crash-records.json": json.dumps({"crash_records": crash_records}, indent=2),
        "SEND-TO-DEVELOPER.txt": send_text,
    }
    joined = "\n".join(text_members.values())
    for secret in secret_values:
        if secret and secret in joined:
            raise ValueError(
                "diagnostics bundle would contain a configured secret value; refusing to build it"
            )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in BUNDLE_SECTIONS:
            zf.writestr(name, text_members[name])
    return buffer.getvalue()
