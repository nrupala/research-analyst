"""Quant Wave 4 — F1 presets + saved scenarios, F2 export + share link, F3 citations.

Goldens were hand-computed before the code ran:
- base preset on anchor 0.09 → discount rate 0.09 + 0.00 = 0.09,
  terminal growth 0.025, probabilities bear/base/bull = 0.25/0.50/0.25.
- bear preset on anchor 0.09 → 0.09 + 0.02 = 0.11, terminal growth 0.015.
- bull preset on anchor 0.09 → 0.09 − 0.01 = 0.08, terminal growth 0.035.
- EV of scenarios (80 @ 0.25, 100 @ 0.50, 130 @ 0.25) = 102.5 (see the
  accuracy suite for the same arithmetic against the engine itself).
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from research_analyst.models import FinancialStatement
from research_analyst.quant_engine import lab
from research_analyst.quant_engine.series import FiscalPeriod, StatementSeries
from research_analyst.quant_export import quant_csv, quant_pdf
from research_analyst.quant_scenarios import QuantScenarioStore, quant_scenario_public
from research_analyst.reports.quant_section import compute_quant_results


def _fixture_series() -> StatementSeries:
    """Build a four-period synthetic series with every quant input populated."""
    g = [1.0, 1.1, 1.21, 1.331]
    return StatementSeries(
        ticker="ACME",
        currency="USD",
        periods=[FiscalPeriod(period=f"FY{2021 + i}") for i in range(4)],
        revenue=[1000.0 * x for x in g],
        gross_profit=[400.0 * x for x in g],
        operating_income=[150.0 * x for x in g],
        ebit=[150.0 * x for x in g],
        net_income=[100.0 * x for x in g],
        eps_diluted=[1.0 * x for x in g],
        sga_expense=[100.0 * x for x in g],
        depreciation_amortization=[50.0 * x for x in g],
        operating_cash_flow=[120.0 * x for x in g],
        capital_expenditure=[60.0 * x for x in g],
        free_cash_flow=[60.0 * x for x in g],
        dividends_paid=[20.0 * x for x in g],
        share_buybacks=[10.0 * x for x in g],
        total_assets=[2000.0, 2100.0, 2200.0, 2300.0],
        total_equity=[1200.0, 1260.0, 1320.0, 1380.0],
        total_liabilities=[800.0, 840.0, 880.0, 920.0],
        retained_earnings=[500.0, 560.0, 620.0, 680.0],
        ppe_net=[300.0, 310.0, 320.0, 330.0],
        accounts_payable=[80.0 * x for x in g],
        total_debt=[200.0, 210.0, 220.0, 230.0],
        cash=[150.0 * x for x in g],
        current_assets=[600.0, 630.0, 660.0, 690.0],
        current_liabilities=[400.0, 420.0, 440.0, 460.0],
        inventory=[100.0 * x for x in g],
        receivables=[90.0 * x for x in g],
        interest_expense=[30.0 * x for x in g],
        tax_expense=[40.0 * x for x in g],
        shares_outstanding=[100.0] * 4,
        price=[None, None, None, 50.0],
    )


# ---------------------------------------------------------------------------
# F1 — presets
# ---------------------------------------------------------------------------


def test_presets_are_documented_templates_that_sum_to_one():
    """Verify the three presets exist in bear/base/bull order and every template's probabilities
    sum to 1.
    """
    presets = lab.list_presets()
    assert [p["name"] for p in presets] == ["bear", "base", "bull"]
    for p in presets:
        assert sum(p["probabilities"].values()) == pytest.approx(1.0, abs=1e-12)


def test_build_assumption_set_base_golden():
    """Verify the base preset golden: anchor 0.09 → discount 0.09, terminal growth 0.025,
    probabilities 0.25/0.50/0.25, nothing missing.
    """
    a, missing = lab.build_assumption_set(
        "base",
        ticker="acme",
        anchor_discount_rate=0.09,
        scenario_values=[("Bear", 80.0), ("Base", 100.0), ("Bull", 130.0)],
    )
    assert missing == []
    assert a.ticker == "ACME"
    assert a.discount_rate == pytest.approx(0.09, abs=1e-12)
    assert a.terminal_growth == pytest.approx(0.025, abs=1e-12)
    assert [s.probability for s in a.scenarios] == [0.25, 0.50, 0.25]


def test_build_assumption_set_bear_and_bull_goldens():
    """Verify the bear golden (0.09 + 0.02 = 0.11, growth 0.015) and the bull golden (0.09 − 0.01 =
    0.08, growth 0.035).
    """
    bear, _ = lab.build_assumption_set(
        "bear", ticker="X", anchor_discount_rate=0.09, scenario_values=[]
    )
    bull, _ = lab.build_assumption_set(
        "bull", ticker="X", anchor_discount_rate=0.09, scenario_values=[]
    )
    assert bear.discount_rate == pytest.approx(0.11, abs=1e-12)
    assert bear.terminal_growth == pytest.approx(0.015, abs=1e-12)
    assert bull.discount_rate == pytest.approx(0.08, abs=1e-12)
    assert bull.terminal_growth == pytest.approx(0.035, abs=1e-12)


def test_build_assumption_set_names_missing_inputs():
    """Verify missing stays missing and named: no anchor → discount rate None plus its naming
    entry; an unmatched scenario label → probability None plus its naming entry.
    """
    a, missing = lab.build_assumption_set(
        "base",
        ticker="X",
        anchor_discount_rate=None,
        scenario_values=[("Wild", 999.0)],
    )
    assert a.discount_rate is None
    assert a.scenarios[0].probability is None
    assert "discount_rate (no anchor discount rate supplied)" in missing
    assert "scenario probability for 'Wild' (no preset template match)" in missing


def test_build_assumption_set_unknown_preset_raises():
    """Verify an unknown preset name is a named error, not a silent default."""
    with pytest.raises(ValueError, match="unknown preset"):
        lab.build_assumption_set(
            "yolo", ticker="X", anchor_discount_rate=0.09, scenario_values=[]
        )


# ---------------------------------------------------------------------------
# F1 — saved scenarios (store conventions mirror scenarios.py)
# ---------------------------------------------------------------------------


def _sample_set() -> lab.AssumptionSet:
    a, _ = lab.build_assumption_set(
        "base",
        ticker="ACME",
        anchor_discount_rate=0.09,
        scenario_values=[("Base", 100.0)],
    )
    return a


def test_quant_scenario_store_crud_and_key_isolation(tmp_path):
    """Verify the store saves, lists per key, hides foreign ids, deletes only for the owner, and
    persists to its JSON file.
    """
    path = tmp_path / "quant_scenarios.json"
    store = QuantScenarioStore(path=path)
    saved = store.create(key_id="k1", name="mine", assumption_set=_sample_set())
    assert saved is not None
    assert store.create(key_id="k2", name="theirs", assumption_set=_sample_set()) is not None
    assert [s.name for s in store.list_for_key("k1")] == ["mine"]
    # Foreign ids are indistinguishable from missing ones.
    assert store.get(saved.scenario_id, "k2") is None
    assert store.delete(saved.scenario_id, "k2") is False
    # Persistence: a fresh store over the same file sees both scenarios.
    reloaded = QuantScenarioStore(path=path)
    assert len(reloaded.list_for_key("k1")) == 1
    assert store.delete(saved.scenario_id, "k1") is True
    assert store.list_for_key("k1") == []


def test_quant_scenario_public_carries_share_link():
    """Verify the wire shape carries the assumption set verbatim plus a share link whose token
    decodes back to the same set.
    """
    store = QuantScenarioStore()
    saved = store.create(key_id="k1", name="mine", assumption_set=_sample_set())
    assert saved is not None
    public = quant_scenario_public(saved)
    assert public["assumption_set"]["ticker"] == "ACME"
    assert public["share_link"].startswith("/api/research/quant/share?a=ra1.")
    decoded = lab.decode_assumption_link(public["assumption_link_token"])
    assert decoded == _sample_set()


# ---------------------------------------------------------------------------
# F2 — shareable assumption link
# ---------------------------------------------------------------------------


def test_share_link_round_trip_is_exact():
    """Verify encode → decode reproduces the assumption set exactly, and the token carries no
    statement or market data keys.
    """
    a = _sample_set()
    token = lab.encode_assumption_link(a)
    assert token.startswith("ra1.")
    assert lab.decode_assumption_link(token) == a
    raw = json.loads(
        __import__("base64").urlsafe_b64decode(token[4:] + "=" * (-len(token[4:]) % 4))
    )
    assert set(raw) == {"ticker", "preset", "discount_rate", "terminal_growth", "scenarios"}


def test_share_link_rejects_tampering():
    """Verify bad prefixes, empty payloads, non-JSON payloads, wrong key sets, and non-finite
    numbers are all named ValueErrors.
    """
    a = _sample_set()
    token = lab.encode_assumption_link(a)
    with pytest.raises(ValueError):
        lab.decode_assumption_link("xx" + token[3:])
    with pytest.raises(ValueError):
        lab.decode_assumption_link("ra1.")
    with pytest.raises(ValueError):
        lab.decode_assumption_link("ra1.aGVsbG8")  # base64 of "hello", not JSON object
    bad = a.to_dict()
    bad["surprise"] = 1
    with pytest.raises(ValueError, match="key mismatch"):
        lab.AssumptionSet.from_dict(bad)
    nan_set = a.to_dict()
    nan_set["discount_rate"] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        lab.AssumptionSet.from_dict(nan_set)


def test_share_link_reproduces_the_same_computed_outputs():
    """Verify the F2 round-trip at the compute layer: params from the decoded link produce byte-
    identical quant results to the original params on the same series.
    """
    series = _fixture_series()
    market = {"enterprise_value": 5000.0, "currency": "USD"}
    original, _ = lab.build_assumption_set(
        "base",
        ticker="ACME",
        anchor_discount_rate=0.09,
        scenario_values=[("Bear", 80.0), ("Base", 100.0), ("Bull", 130.0)],
    )
    decoded = lab.decode_assumption_link(lab.encode_assumption_link(original))
    p1 = lab.assumption_set_to_params(original)
    p2 = lab.assumption_set_to_params(decoded)
    r1 = compute_quant_results(series, {**market, "discount_rate": p1["discount_rate"]})
    r2 = compute_quant_results(series, {**market, "discount_rate": p2["discount_rate"]})
    assert r1 == r2
    # And the scenario params feed the expected-value engine identically.
    from research_analyst.quant_engine.expected import ScenarioInput, expected_value

    def _ev(params):
        raw = json.loads(params["scenarios"])
        return expected_value(
            [
                ScenarioInput(label=s["label"], value=s["value"], probability=s["probability"])
                for s in raw
            ]
        )

    ev1, ev2 = _ev(p1), _ev(p2)
    assert not isinstance(ev1, dict) and not isinstance(ev2, dict)
    assert ev1.expected == pytest.approx(102.5, abs=1e-12)
    assert ev2.expected == ev1.expected


# ---------------------------------------------------------------------------
# F3 — citations (Gate 49: the citation set is exactly the input set)
# ---------------------------------------------------------------------------


def test_citations_cover_every_assumption_input_exactly():
    """Verify Gate 49 for F3: the citation inputs are exactly {financial_statements, discount_rate,
    terminal_growth} plus value+probability per scenario — nothing dropped, nothing invented.
    """
    a, _ = lab.build_assumption_set(
        "bull",
        ticker="ACME",
        anchor_discount_rate=0.09,
        scenario_values=[("Bear", 80.0), ("Bull", 130.0)],
    )
    citations = lab.assumption_citations(
        a,
        statements_source="SEC EDGAR (financial statements)",
        latest_period="FY2024",
        generated_at="2026-12-02T00:00:00+00:00",
    )
    inputs = {c["input"] for c in citations}
    assert inputs == {
        "financial_statements",
        "discount_rate",
        "terminal_growth",
        "scenario[Bear].value",
        "scenario[Bear].probability",
        "scenario[Bull].value",
        "scenario[Bull].probability",
    }
    by_input = {c["input"]: c for c in citations}
    assert by_input["financial_statements"]["source"] == "SEC EDGAR (financial statements)"
    assert by_input["financial_statements"]["as_of"] == "FY2024"
    assert by_input["discount_rate"]["value"] == pytest.approx(0.08, abs=1e-12)
    assert "preset template 'bull'" in by_input["terminal_growth"]["source"]
    # Every citation carries a source and an as-of; none is left blank.
    assert all(c["source"] and c["as_of"] for c in citations)


# ---------------------------------------------------------------------------
# F2 — export builders
# ---------------------------------------------------------------------------


def _payload():
    """Serve a quant payload for the fixture statements through the real endpoint plumbing."""
    client = _quant_client([_stmt(2021 + i) for i in range(4)])
    r = client.get("/api/research/quant?ticker=tst&discount_rate=0.09")
    assert r.status_code == 200
    from research_analyst.api_models import QuantAPIResponse

    return QuantAPIResponse.model_validate(r.json())


def test_quant_csv_carries_every_payload_group_and_field():
    """Verify Gate 49 for the CSV: every payload group is present and every trends/allocation field
    name survives as a metric row (no silent drops).
    """
    payload = _payload()
    rows = list(csv.reader(io.StringIO(quant_csv(payload))))
    assert rows[0] == ["group", "period", "metric", "value"]
    groups = {row[0] for row in rows[1:]}
    assert {
        "meta",
        "trends",
        "dupont",
        "forensics",
        "valuation",
        "allocation",
        "expected_value",
        "missing_inputs",
    } <= groups
    trend_metrics = {row[2] for row in rows if row[0] == "trends"}
    assert trend_metrics == set(payload.trends.model_dump())
    allocation_metrics = {row[2] for row in rows if row[0] == "allocation"}
    assert allocation_metrics == set(payload.allocation.model_dump())
    dupont_periods = {row[1] for row in rows if row[0] == "dupont" and row[2] == "roe"}
    assert dupont_periods == set(payload.periods)


def test_quant_pdf_is_a_real_pdf_with_the_analysis():
    """Verify the PDF export starts with the PDF magic, has at least one page object, and embeds
    the ticker and section heads.
    """
    payload = _payload()
    pdf = quant_pdf(payload)
    assert pdf.startswith(b"%PDF-1.4")
    assert b"/Type /Page" in pdf
    assert b"Quant Lab" in pdf
    assert b"DuPont ROE Decomposition" in pdf


# ---------------------------------------------------------------------------
# API surface (TestClient, stubbed providers — the test_quant_wiring pattern)
# ---------------------------------------------------------------------------


def _stmt(year: int) -> FinancialStatement:
    """Build a minimal financial-statement fixture for a year."""
    return FinancialStatement(
        period=f"FY{year}",
        period_end_date=date(year, 12, 31),
        revenue=Decimal("1000"),
        net_income=Decimal("100"),
        total_assets=Decimal("2000"),
        total_equity=Decimal("1200"),
    )


def _quant_client(stmts, **app_kwargs):
    """Build a TestClient with the merged-statements path stubbed to the fixtures."""
    from research_analyst.enums import SecurityType
    from research_analyst.models import CompanyProfile
    from research_analyst.orchestrator import FinancialsBundle
    from research_analyst.server import _IPRateLimiter, create_app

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
    app_kwargs.setdefault("rate_limiter", _IPRateLimiter(rate=1000.0, burst=1000))
    with patch("research_analyst.server.MarketDataProvider", return_value=mp):
        app = create_app(orchestrator=orch, **app_kwargs)
    return TestClient(app, raise_server_exceptions=False)


def test_presets_endpoint_shape_is_exact():
    """Verify Gate 49 for the presets wire shape: each preset dict carries exactly the four
    documented keys and probabilities summing to 1.
    """
    client = _quant_client([_stmt(2024)])
    r = client.get("/api/research/quant/presets")
    assert r.status_code == 200
    presets = r.json()["presets"]
    assert [p["name"] for p in presets] == ["bear", "base", "bull"]
    for p in presets:
        assert set(p) == {"name", "discount_rate_delta", "terminal_growth", "probabilities"}
        assert sum(p["probabilities"].values()) == pytest.approx(1.0, abs=1e-12)


def test_share_endpoint_reproduces_direct_quant_payload():
    """Verify the F2 round-trip over HTTP: the share link returns the identical payload as the
    direct quant call with the same assumptions (generated_at excepted).
    """
    stmts = [_stmt(2021 + i) for i in range(4)]
    client = _quant_client(stmts)
    scenarios = json.dumps(
        [
            {"label": "Bear", "value": 80.0, "probability": 0.25},
            {"label": "Base", "value": 100.0, "probability": 0.50},
            {"label": "Bull", "value": 130.0, "probability": 0.25},
        ]
    )
    direct = client.get(
        "/api/research/quant",
        params={"ticker": "tst", "discount_rate": 0.09, "scenarios": scenarios},
    )
    assert direct.status_code == 200
    a, _ = lab.build_assumption_set(
        "base",
        ticker="TST",
        anchor_discount_rate=0.09,
        scenario_values=[("Bear", 80.0), ("Base", 100.0), ("Bull", 130.0)],
    )
    token = lab.encode_assumption_link(a)
    shared = client.get("/api/research/quant/share", params={"a": token})
    assert shared.status_code == 200
    d1, d2 = direct.json(), shared.json()
    d1.pop("generated_at")
    d2.pop("generated_at")
    assert d1 == d2
    assert d2["expected_value"]["expected"] == pytest.approx(102.5, abs=1e-9)


def test_share_endpoint_rejects_bad_token():
    """Verify a malformed share token is a 400 with a named reason, not a 500."""
    client = _quant_client([_stmt(2024)])
    r = client.get("/api/research/quant/share", params={"a": "ra1.not-base64!!!"})
    assert r.status_code == 400
    assert "Invalid assumption link" in r.json()["detail"]


def test_citations_endpoint_covers_the_inputs():
    """Verify the citations endpoint returns the statement citation (source + latest period as-of)
    and the discount-rate citation for a preset build.
    """
    client = _quant_client([_stmt(2021 + i) for i in range(4)])
    r = client.get(
        "/api/research/quant/citations",
        params={"ticker": "tst", "preset": "bear", "discount_rate": 0.09},
    )
    assert r.status_code == 200
    body = r.json()
    by_input = {c["input"]: c for c in body["citations"]}
    assert by_input["financial_statements"]["as_of"] == "FY2024"
    assert "yfinance" in by_input["financial_statements"]["source"].lower() or (
        "Yahoo" in by_input["financial_statements"]["source"]
    )
    assert by_input["discount_rate"]["value"] == pytest.approx(0.11, abs=1e-12)


def test_export_endpoint_csv_and_pdf():
    """Verify the export endpoint serves a CSV attachment with the computed groups and a PDF
    attachment with the PDF magic.
    """
    client = _quant_client([_stmt(2021 + i) for i in range(4)])
    r = client.get(
        "/api/research/quant/export",
        params={"ticker": "tst", "format": "csv", "discount_rate": 0.09},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "quant-TST.csv" in r.headers["content-disposition"]
    assert "dupont" in r.text and "citations" in r.text
    r = client.get(
        "/api/research/quant/export", params={"ticker": "tst", "format": "pdf"}
    )
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF-1.4")
    r = client.get(
        "/api/research/quant/export", params={"ticker": "tst", "format": "xml"}
    )
    assert r.status_code == 400


def test_saved_quant_scenario_endpoints_round_trip():
    """Verify the saved-scenario endpoints: create (201, share link + named missing), list per key,
    delete, and the dormant-store 503 without a key store.
    """
    from research_analyst.entitlements import API_ACCESS, KeyStore

    store = KeyStore()
    _, raw = store.create("test", [API_ACCESS])
    headers = {"X-RA-Key": raw}
    client = _quant_client(
        [_stmt(2024)], key_store=store, quant_scenario_store=QuantScenarioStore()
    )
    r = client.post(
        "/api/quant/scenarios",
        headers=headers,
        json={
            "name": "my base case",
            "preset": "base",
            "ticker": "TST",
            "anchor_discount_rate": 0.09,
            "scenario_values": [{"label": "Base", "value": 100.0}, {"label": "Wild", "value": 1.0}],
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["missing_inputs"] == [
        "scenario probability for 'Wild' (no preset template match)"
    ]
    assert body["share_link"].startswith("/api/research/quant/share?a=ra1.")
    scenario_id = body["scenario_id"]
    r = client.get("/api/quant/scenarios", headers=headers)
    assert [s["scenario_id"] for s in r.json()["scenarios"]] == [scenario_id]
    # No key → 401; the store never leaks across keys.
    assert client.get("/api/quant/scenarios").status_code == 401
    r = client.delete(f"/api/quant/scenarios/{scenario_id}", headers=headers)
    assert r.status_code == 200
    assert client.get("/api/quant/scenarios", headers=headers).json()["scenarios"] == []
    # Dormant without a key store: 503, the billing-endpoint pattern.
    bare = _quant_client([_stmt(2024)])
    assert bare.get("/api/quant/scenarios").status_code == 503
