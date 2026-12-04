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

"""Slice 0 (data-integrity) regression tests.

Covers the two bugs found in the live AAPL pull:
  - RC2: empty Competitive/Moat step (target had no comparable metrics)
  - Bug 2: macro step "unknown" (FRED never wired) -> FRED client parsing

Offline only: no network. FRED transport is mocked.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from research_analyst.engines.competitor import CompetitorEngine
from research_analyst.models import CompanyProfile, Competitor
from research_analyst.providers.market_data import (
    _fred_observations,
    _sector_peer_candidates,
)

SEC = 'equity'


def _profile():
    """Build the AAPL company-profile fixture."""
    return CompanyProfile(
        ticker="AAPL",
        name="Apple Inc.",
        security_type=SEC,
        sector="Technology",
        industry="Consumer Electronics",
        market_cap=3_000_000_000_000,
    )


def _peers():
    """Build the four-competitor fixture set (MSFT, NVDA, ORCL, CRM) with margins, growth, leverage,
    and P/E values."""
    return [
        Competitor(ticker="MSFT", name="Microsoft", market_cap=2_800_000_000_000,
                   gross_margin=0.69, operating_margin=0.42, roe=0.38,
                   revenue_growth_yoy=0.15, debt_to_equity=0.5, pe_ratio=35.0),
        Competitor(ticker="NVDA", name="NVIDIA", market_cap=2_500_000_000_000,
                   gross_margin=0.73, operating_margin=0.54, roe=0.90,
                   revenue_growth_yoy=1.20, debt_to_equity=0.4, pe_ratio=55.0),
        Competitor(ticker="ORCL", name="Oracle", market_cap=400_000_000_000,
                   gross_margin=0.72, operating_margin=0.30, roe=0.60,
                   revenue_growth_yoy=0.07, debt_to_equity=6.0, pe_ratio=30.0),
        Competitor(ticker="CRM", name="Salesforce", market_cap=270_000_000_000,
                   gross_margin=0.76, operating_margin=0.20, roe=0.10,
                   revenue_growth_yoy=0.11, debt_to_equity=0.2, pe_ratio=45.0),
    ]


def _fundamental():
    """Build a fundamental-metrics namespace fixture (margins, ROE, ROIC, growth, leverage) for the
    target company."""
    return SimpleNamespace(
        gross_margin_latest=0.44,
        operating_margin_latest=0.30,
        net_margin_latest=0.25,
        roe_latest=1.5,
        roic_latest=0.55,
        revenue_growth_yoy=0.08,
        debt_to_equity=1.2,
    )


def test_curated_peer_map_known_sector():
    """Verify the curated peer map returns at least three candidates including MSFT for Technology.
    """
    peers = _sector_peer_candidates("Technology")
    assert len(peers) >= 3
    assert "MSFT" in peers


def test_curated_peer_map_unknown_sector_is_empty():
    """Verify an unknown sector yields no peer candidates."""
    assert _sector_peer_candidates("Nonexistent Sector") == []


def test_target_metrics_populated_from_fundamental():
    """Verify the competitor engine populates the target's landscape metrics from its fundamentals
    and ranks metrics against peers."""
    engine = CompetitorEngine()
    result = engine.analyze(_profile(), _peers(), fundamental=_fundamental())
    assert len(result.rankings) > 0
    metrics = {r.metric for r in result.rankings}
    assert "Gross Margin" in metrics
    assert result.landscape.target.gross_margin == 0.44
    assert result.landscape.target.roic == 0.55


def test_rankings_empty_without_fundamental():
    """Verify without target fundamentals, metrics that need the target's own values are not ranked.
    """
    engine = CompetitorEngine()
    result = engine.analyze(_profile(), _peers())
    ranked = {r.metric for r in result.rankings}
    assert "Gross Margin" not in ranked


def test_no_peers_emits_honest_gap():
    """Verify with no peers the competitor analysis has no rankings and records an honest
    competitive-analysis-unavailable gap."""
    engine = CompetitorEngine()
    result = engine.analyze(_profile(), [], fundamental=_fundamental())
    assert result.rankings == []
    assert any("Competitive analysis unavailable" in g for g in result.data_gaps)


def test_fred_observations_parsing_skips_missing():
    """Verify FRED observation parsing skips missing ('.') values and keeps the dated numeric
    observations in order."""
    payload = {"observations": [
        {"date": "2026-06-01", "value": "322.0"},
        {"date": "2026-05-01", "value": "."},
        {"date": "2026-04-01", "value": "318.5"},
    ]}
    fake = MagicMock()
    fake.read.return_value = json.dumps(payload).encode()
    cm = MagicMock()
    cm.__enter__.return_value = fake
    cm.__exit__.return_value = False
    with patch("urllib.request.urlopen", return_value=cm):
        obs = _fred_observations("CPIAUCSL", "x" * 32, "https://api.stlouisfed.org/fred")
    dates = [d for d, _ in obs]
    assert dates == ["2026-06-01", "2026-04-01"]
    assert obs[0][1] == 322.0
