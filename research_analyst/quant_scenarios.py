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

"""Saved Quant Lab scenarios (Wave 4 / F1).

A saved quant scenario is a named Quant Lab assumption set
(:class:`~research_analyst.quant_engine.lab.AssumptionSet`) owned by an
API key: ticker, the optional preset it was built from, the discount
rate and terminal growth, and the expected-value scenario values.
Saving needs a key because ownership needs an identity — KeyStore keys
are the only identities RA has (no account system). This is the quant
counterpart of the research-report scenarios in ``scenarios.py``; the
two stores are separate because the payloads are different contracts.

Each saved scenario also yields a shareable assumption link (F2): the
link token encodes the assumption set only — never statement or market
data — and opening it recomputes the same study from live statements.

Persistence mirrors the fleet pattern (scenarios/grants/metering): a
JSON file in the state directory, best-effort load/save, in-memory when
no path is configured.
"""
# Module: research_analyst/quant_scenarios.py | Version: 0.1.0 | Updated: 2026-12-02

from __future__ import annotations

import json
import logging
import secrets
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .quant_engine.lab import AssumptionSet, encode_assumption_link

logger = logging.getLogger(__name__)

MAX_QUANT_SCENARIOS_PER_KEY = 100


@dataclass
class SavedQuantScenario:
    scenario_id: str
    key_id: str
    name: str
    assumption_set: dict[str, Any] = field(default_factory=dict)
    created_at_utc: str = ""


class QuantScenarioStore:
    """Persisted saved quant scenarios (JSON file; in-memory for tests)."""

    def __init__(self, path: Path | str | None = None) -> None:
        """Create a quant-scenario store, optionally backed by a JSON file.

        Loads any existing scenarios from the file at path.
        """
        self._path = Path(path) if path else None
        self._scenarios: dict[str, SavedQuantScenario] = {}
        self._lock = threading.RLock()
        if self._path and self._path.exists():
            self._load()

    def create(
        self,
        *,
        key_id: str,
        name: str,
        assumption_set: AssumptionSet,
    ) -> SavedQuantScenario | None:
        """Insert a scenario; None when the per-key cap is reached."""
        with self._lock:
            owned = sum(1 for s in self._scenarios.values() if s.key_id == key_id)
            if owned >= MAX_QUANT_SCENARIOS_PER_KEY:
                return None
            scenario = SavedQuantScenario(
                scenario_id=f"qsc_{secrets.token_urlsafe(9)}",
                key_id=key_id,
                name=name,
                assumption_set=assumption_set.to_dict(),
                created_at_utc=datetime.now(UTC).isoformat(),
            )
            self._scenarios[scenario.scenario_id] = scenario
            self._save()
            return scenario

    def list_for_key(self, key_id: str) -> list[SavedQuantScenario]:
        """List the scenarios owned by an API key, oldest first."""
        with self._lock:
            owned = [s for s in self._scenarios.values() if s.key_id == key_id]
        return sorted(owned, key=lambda s: s.created_at_utc)

    def get(self, scenario_id: str, key_id: str) -> SavedQuantScenario | None:
        """Return the owner's own scenario; a foreign or missing id is None.

        Foreign and missing are indistinguishable by design (no existence
        leak across keys), exactly as in ``ScenarioStore.delete``.
        """
        with self._lock:
            scenario = self._scenarios.get(scenario_id)
            if scenario is None or scenario.key_id != key_id:
                return None
            return scenario

    def delete(self, scenario_id: str, key_id: str) -> bool:
        """Delete only the owner's own scenario. A foreign or missing
        id is indistinguishable — both are simply False (-> 404)."""
        with self._lock:
            scenario = self._scenarios.get(scenario_id)
            if scenario is None or scenario.key_id != key_id:
                return False
            del self._scenarios[scenario_id]
            self._save()
            return True

    def _load(self) -> None:
        """Load persisted scenarios into memory, skipping malformed entries.

        An unreadable file leaves the store empty with a warning.
        """
        try:
            assert self._path is not None
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Could not load quant scenarios file %s: %s", self._path, e)
            return
        for d in data.get("scenarios", []):
            try:
                scenario = SavedQuantScenario(**d)
            except Exception:
                continue
            self._scenarios[scenario.scenario_id] = scenario

    def _save(self) -> None:
        """Persist all scenarios to the backing JSON file; failures are logged, not raised."""
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(
                    {"scenarios": [asdict(s) for s in self._scenarios.values()]},
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as e:
            logger.warning("Could not persist quant scenarios file %s: %s", self._path, e)


def quant_scenario_public(scenario: SavedQuantScenario) -> dict[str, Any]:
    """The wire shape: the scenario, its assumption set, and its share link."""
    data = asdict(scenario)
    try:
        link = encode_assumption_link(AssumptionSet.from_dict(scenario.assumption_set))
    except ValueError:
        link = ""
    data["share_link"] = f"/api/research/quant/share?a={link}" if link else ""
    data["assumption_link_token"] = link
    return data
