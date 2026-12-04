# Copyright (C) 2026 2351485 ALBERTA INC.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 3 tests: B1-B6 masters, G1/G2 trend & technical, C1/C2(a) fintech.

Every golden below was hand-computed from the formula in the engine
docstring BEFORE the code ran (see docs/QUANT-WAVE3.md for the
arithmetic). Missing data must stay missing and named; no payload may
carry recommendation language.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from research_analyst.api_models import QuantAPIResponse
from research_analyst.quant_engine import (
    curriculum,
    damodaran_lenses,
    fintech,
    masters,
    technical,
    trend_rules,
)
from research_analyst.quant_engine.series import (
    SERIES_KEYS,
    FiscalPeriod,
    StatementSeries,
    assert_valid_series,
)
from research_analyst.reports.quant_section import compute_quant_results, render_quant_section


def make_series(**overrides: list[float | None]) -> StatementSeries:
    """Six-period fixture series; every line item defaults to a flat 100."""
    n = 6
    kwargs: dict[str, list[float | None]] = {key: [100.0] * n for key in SERIES_KEYS}
    kwargs.update(overrides)
    s = StatementSeries(
        ticker="W3",
        currency="USD",
        periods=[FiscalPeriod(period=f"FY{2020 + i}") for i in range(n)],
        **kwargs,  # type: ignore[arg-type]
    )
    assert_valid_series(s)
    return s


@pytest.fixture()
def series() -> StatementSeries:
    return make_series(
        revenue=[800.0, 850.0, 900.0, 950.0, 1000.0, 1100.0],
        net_income=[80.0, 85.0, 90.0, 95.0, 100.0, 110.0],
        eps_diluted=[2.0] * 6,
        total_equity=[1000.0] * 6,
        total_liabilities=[500.0, 520.0, 540.0, 560.0, 580.0, 600.0],
        current_assets=[400.0] * 6,
        current_liabilities=[150.0] * 6,
        total_debt=[200.0] * 6,
        shares_outstanding=[100.0] * 6,
        price=[15.0, 16.0, 17.0, 18.0, 19.0, 20.0],
        dividends_paid=[50.0] * 6,
        depreciation_amortization=[20.0] * 6,
        capital_expenditure=[30.0] * 6,
        free_cash_flow=[70.0] * 6,
    )


# ---------------------------------------------------------------------------
# B2 Dalio
# ---------------------------------------------------------------------------


class TestDalio:
    def test_diversification_factor_golden(self):
        # (1 + 14*0.3)/15 = 5.2/15
        assert masters.diversification_factor(15, 0.3) == pytest.approx(0.346667, abs=1e-6)
        assert masters.diversification_factor(1, 0.3) == pytest.approx(1.0)
        assert masters.diversification_factor(20, 0.0) == pytest.approx(0.05)

    def test_diversification_factor_missing(self):
        assert masters.diversification_factor(0, 0.3) is None
        assert masters.diversification_factor(5, None) is None

    def test_risk_parity_golden(self):
        w = masters.risk_parity_weights([0.2, 0.1])
        assert w is not None
        assert w[0] == pytest.approx(1 / 3)
        assert w[1] == pytest.approx(2 / 3)
        assert masters.risk_parity_weights([0.2, 0.0]) is None
        assert masters.risk_parity_weights([]) is None

    def test_debt_cycle_gauge_goldens(self):
        assert masters.debt_cycle_gauge(0.20, 0.10) == "expansion"
        assert masters.debt_cycle_gauge(0.02, 0.10) == "contraction"
        assert masters.debt_cycle_gauge(0.08, 0.10) == "stable"
        assert masters.debt_cycle_gauge(None, 0.10) is None

    def test_debt_cycle_template_on_series(self, series: StatementSeries):
        t = masters.debt_cycle_template(series)
        # liabilities CAGR ~3.7%, revenue CAGR ~6.6% -> gap negative, stable
        assert t.gauge == "stable"
        assert t.leverage_level == pytest.approx(600.0 / 1100.0)
        assert t.stage is not None


# ---------------------------------------------------------------------------
# B1 Graham / B6 Schloss & Klarman
# ---------------------------------------------------------------------------


class TestGraham:
    def test_graham_number_golden(self):
        # sqrt(22.5 * 2 * 10) = sqrt(450)
        assert masters.graham_number(2.0, 10.0) == pytest.approx(21.2132, abs=1e-4)
        assert masters.graham_number(-2.0, 10.0) is None

    def test_ncav_golden(self):
        assert masters.net_current_asset_value_per_share(500.0, 300.0, 100.0) == pytest.approx(2.0)

    def test_screen_criteria(self, series: StatementSeries):
        scr = masters.graham_screen(series)
        # price 20, EPS 2 -> P/E 10 (met); BVPS 10 -> P/B 2.0 (failed);
        # product 20 (met); current ratio 400/150 (met); EPS positive (met)
        assert scr.pe_ratio == pytest.approx(10.0)
        assert scr.pb_ratio == pytest.approx(2.0)
        assert "pe_at_or_below_15" in scr.criteria_met
        assert "pb_at_or_below_1_5" in scr.criteria_failed
        assert "pe_times_pb_at_or_below_22_5" in scr.criteria_met
        assert scr.untested == []


class TestSchlossKlarman:
    def test_schloss(self, series: StatementSeries):
        scr = masters.schloss_screen(series)
        assert scr.pb_ratio == pytest.approx(2.0)
        assert "price_at_or_below_book" in scr.criteria_failed
        # NCAV/share = (400-600)/100 < 0 -> price/NCAV untestable, named so
        assert "price_below_ncav" in scr.untested

    def test_klarman_golden(self):
        chk = masters.klarman_check(60.0, 100.0, 50.0)
        assert chk.margin_of_safety == pytest.approx(0.4)
        assert chk.clears_threshold is True
        assert chk.price_to_ncav == pytest.approx(1.2)
        chk2 = masters.klarman_check(90.0, 100.0, None)
        assert chk2.margin_of_safety == pytest.approx(0.1)
        assert chk2.clears_threshold is False


# ---------------------------------------------------------------------------
# B3 Buffett
# ---------------------------------------------------------------------------


class TestBuffett:
    def test_owner_earnings_golden(self):
        # 100 + 20 - 30 - 5 = 85
        assert masters.owner_earnings(100.0, 20.0, 30.0, 5.0) == pytest.approx(85.0)
        assert masters.owner_earnings(100.0, None, 30.0, 5.0) is None

    def test_moat_check(self):
        m = masters.moat_check([0.20, 0.18, 0.22, 0.05, 0.19], 0.10)
        assert m.periods_above_hurdle == pytest.approx(0.8)
        assert m.reading == "persistent"
        assert masters.moat_check([], 0.10).reading is None

    def test_equity_bond_golden(self):
        # EPS 5 / price 100 = 5% earnings yield; minus 4% Treasury = +1pp
        assert masters.equity_bond_spread(5.0, 100.0, 0.04) == pytest.approx(0.01)

    def test_buffett_track(self, series: StatementSeries):
        track = masters.buffett_track(series, 0.04)
        # WC flat (400-150 each period) -> increase 0; OE = 110 + 20 - 30 - 0
        assert track.owner_earnings_latest == pytest.approx(100.0)
        assert track.equity_bond_spread_latest == pytest.approx(2.0 / 20.0 - 0.04)


# ---------------------------------------------------------------------------
# B5 Damodaran lenses
# ---------------------------------------------------------------------------


class TestDamodaran:
    def test_gordon_golden(self):
        assert damodaran_lenses.gordon_dividend_discount(2.0, 0.10, 0.04) == pytest.approx(
            33.3333, abs=1e-4
        )
        assert damodaran_lenses.gordon_dividend_discount(2.0, 0.04, 0.10) is None

    def test_two_stage_ddm_golden(self):
        # hand-computed: PV(1.20, 1.44, 1.728) + PV(terminal 25.4263) = 22.6824
        v = damodaran_lenses.two_stage_dividend_discount(1.0, 0.20, 3, 0.03, 0.10)
        assert v == pytest.approx(22.6824, abs=1e-4)

    def test_justified_pe_golden(self):
        # 0.5 * 1.04 / 0.06 = 8.6667
        assert damodaran_lenses.justified_pe(0.5, 0.04, 0.10) == pytest.approx(8.6667, abs=1e-4)

    def test_growth_company_golden(self):
        # 115/1.1 + 132.25/1.21 + (132.25*1.03/0.07)/1.21 = 1822.0779
        v = damodaran_lenses.growth_company_value(100.0, 0.15, 2, 0.03, 0.10)
        assert v == pytest.approx(1822.0779, abs=1e-3)

    def test_distressed_golden(self):
        assert damodaran_lenses.distressed_company_value(100.0, 40.0, 0.30) == pytest.approx(82.0)
        assert damodaran_lenses.distressed_company_value(100.0, 40.0, 1.5) is None

    def test_private_firm_golden(self):
        assert damodaran_lenses.private_firm_value(100.0, 0.25) == pytest.approx(75.0)

    def test_real_option_golden(self):
        # textbook Black-Scholes: S=K=100, T=1, r=5%, sigma=20% -> 10.4506
        opt = damodaran_lenses.expansion_option(100.0, 100.0, 1.0, 0.05, 0.20)
        assert opt.call_value == pytest.approx(10.4506, abs=1e-3)
        assert damodaran_lenses.equity_as_call(100.0, 100.0, 1.0, 0.05, 0.20) == pytest.approx(
            10.4506, abs=1e-3
        )


# ---------------------------------------------------------------------------
# G2 technical
# ---------------------------------------------------------------------------


class TestTechnical:
    def test_sma_golden(self):
        assert technical.sma([1.0, 2.0, 3.0, 4.0], 2) == [None, 1.5, 2.5, 3.5]

    def test_ema_seed_golden(self):
        # seed SMA(1,2,3)=2 at idx2; k=0.5 -> idx3: 3.0, idx4: 4.0
        assert technical.ema([1.0, 2.0, 3.0, 4.0, 5.0], 3) == [None, None, 2.0, 3.0, 4.0]

    def test_rsi_extremes(self):
        rising = [float(100 + i) for i in range(30)]
        assert technical.rsi(rising, 14)[-1] == pytest.approx(100.0)
        flat = [50.0] * 30
        assert technical.rsi(flat, 14)[-1] == pytest.approx(50.0)

    def test_macd_constant_series_is_zero(self):
        res = technical.macd([100.0] * 40)
        assert res.macd_line[-1] == pytest.approx(0.0)
        assert res.histogram[-1] == pytest.approx(0.0)

    def test_bollinger_flat(self):
        res = technical.bollinger([5.0] * 25, 20)
        assert res.upper[-1] == pytest.approx(5.0)
        assert res.lower[-1] == pytest.approx(5.0)

    def test_obv_golden(self):
        assert technical.obv([10.0, 11.0, 10.0], [100.0, 200.0, 300.0]) == [0.0, 200.0, -100.0]

    def test_vwap_golden(self):
        assert technical.vwap([10.0, 20.0], [1.0, 3.0]) == [10.0, 17.5]

    def test_ma_system_state(self):
        closes = [float(100 + i) for i in range(20)]
        st = technical.ma_system_state(closes, fast=5, slow=10)
        assert st.price_above_fast is True
        assert st.fast_above_slow is True


# ---------------------------------------------------------------------------
# G1 trend rules
# ---------------------------------------------------------------------------


class TestTrendRules:
    def test_tsmom_golden(self):
        assert trend_rules.time_series_momentum([100.0, 105.0, 110.0], 2) == pytest.approx(0.10)

    def test_cross_sectional_ranks(self):
        ranked = trend_rules.cross_sectional_momentum({"A": 0.05, "B": 0.20, "C": -0.01, "D": None})
        assert [t for t, _, _ in ranked] == ["B", "A", "C"]
        assert ranked[0][2] == 1

    def test_trend_filter(self):
        st = trend_rules.trend_filter([100.0, 110.0, 120.0], window=3)
        assert st.position == "above"
        assert st.distance == pytest.approx((120.0 - 110.0) / 110.0)

    def test_weinstein_stage_two(self):
        prices = [100.0 + 2.0 * i for i in range(12)]
        assert trend_rules.weinstein_stage(prices, window=5) == 2

    def test_darvas_breakout(self):
        prices = [10.0, 12.0, 11.0, 12.0, 11.0, 13.0]
        box = trend_rules.darvas_box(prices, window=5)
        assert box.box_top == pytest.approx(12.0)
        assert box.above_box is True

    def test_hit_rate_is_computed(self):
        hr = trend_rules.hit_rate([True, True, False, True])
        assert hr.hits == 3
        assert hr.trials == 4
        assert hr.rate == pytest.approx(0.75)
        assert trend_rules.hit_rate([]).rate is None


# ---------------------------------------------------------------------------
# C1 + C2(a) fintech
# ---------------------------------------------------------------------------


class TestFintech:
    def test_take_rate_golden(self):
        assert fintech.take_rate(1000.0, 25.0) == pytest.approx(0.025)
        assert fintech.take_rate(0.0, 25.0) is None

    def test_nim_golden(self):
        assert fintech.net_interest_margin(40.0, 1000.0) == pytest.approx(0.04)

    def test_cac_ltv_golden(self):
        res = fintech.cac_ltv(10000.0, 100.0, 50.0, 0.8, 0.02)
        assert res.cac == pytest.approx(100.0)
        assert res.ltv == pytest.approx(2000.0)
        assert res.ltv_to_cac == pytest.approx(20.0)
        assert res.cac_payback_months == pytest.approx(2.5)

    def test_cohort_retention_golden(self):
        assert fintech.cohort_retention([100.0, 80.0, 60.0], 100.0) == [1.0, 0.8, 0.6]
        assert fintech.cohort_retention([100.0, None], None) == [None, None]

    def test_unit_economics_golden(self):
        ue = fintech.unit_economics(50.0, 30.0, 10000.0, 1000.0)
        assert ue.contribution_per_user == pytest.approx(20.0)
        assert ue.total_contribution == pytest.approx(20000.0)
        assert ue.break_even_users == pytest.approx(500.0)

    def test_fintech_analysis_composed(self):
        fa = fintech.fintech_analysis(
            gross_transaction_volume=1000.0,
            net_revenue=25.0,
            sales_marketing_spend=10000.0,
            new_customers=100.0,
            arpu_monthly=50.0,
            gross_margin=0.8,
            monthly_churn=0.02,
            cohort_active=[100.0, 80.0],
            cohort_initial=100.0,
            revenue_per_user=50.0,
            variable_cost_per_user=30.0,
            fixed_costs=10000.0,
            users=1000.0,
        )
        assert fa.take_rate == pytest.approx(0.025)
        assert fa.ltv == pytest.approx(2000.0)
        assert fa.cohort_retention == [1.0, 0.8]
        # NIM inputs not supplied -> named missing, value None
        assert fa.net_interest_margin is None
        assert any("net_interest_margin" in m for m in fa.missing_inputs)


# ---------------------------------------------------------------------------
# B4 curriculum
# ---------------------------------------------------------------------------


class TestCurriculum:
    def test_fourteen_methods_dependency_ordered(self):
        methods = curriculum.methods_curriculum()
        assert len(methods) == 14
        seen: set[str] = set()
        for m in methods:
            for dep in m.depends_on:
                assert dep in seen, f"{m.slug} depends on later/absent {dep}"
            seen.add(m.slug)
            assert m.literacy_requirements, f"{m.slug} has no literacy requirements"
            assert m.engine_ref

    def test_kelly_golden(self):
        # f = 0.6 - 0.4/1.0 = 0.2
        assert curriculum.kelly_fraction(0.6, 1.0) == pytest.approx(0.2)
        assert curriculum.kelly_fraction(0.6, 0.0) is None


# ---------------------------------------------------------------------------
# Payload wiring + Gate 49 regression (typed models must not drop keys)
# ---------------------------------------------------------------------------


class TestWave3Payload:
    MARKET = {
        "treasury_yield": 0.04,
        "cost_of_equity": 0.10,
        "stable_growth": 0.03,
        "asset_volatilities": [0.2, 0.1],
        "n_streams": 15,
        "avg_correlation": 0.3,
        "intrinsic_value": 50.0,
        "gtv": 1000.0,
        "fintech_net_revenue": 25.0,
    }

    def test_compute_results_wave3_keys(self, series: StatementSeries):
        r = compute_quant_results(series, self.MARKET)
        assert r["masters"]["dalio"]["diversification_factor"] == pytest.approx(0.346667, abs=1e-6)
        assert r["masters"]["dalio"]["risk_parity_weights"][0] == pytest.approx(1 / 3)
        assert r["masters"]["graham"]["pe_ratio"] == pytest.approx(10.0)
        assert r["fintech"]["take_rate"] == pytest.approx(0.025)
        assert r["damodaran"]["gordon_ddm"] is not None
        assert len(r["curriculum"]) == 14
        assert r["curriculum"][0]["slug"] == "expected-value"
        assert r["trend_technical"]["evidence_base"]

    def test_typed_model_retains_wave3_values(self, series: StatementSeries):
        # Gate 49 regression (Wave 2 lesson): pydantic silently drops
        # unknown keys — the typed model must carry every Wave 3 key.
        r = compute_quant_results(series, self.MARKET)
        resp = QuantAPIResponse(
            ticker="W3",
            generated_at=datetime.now(UTC),
            masters=r["masters"],
            damodaran=r["damodaran"],
            trend_technical=r["trend_technical"],
            fintech=r["fintech"],
            curriculum=r["curriculum"],
            missing_inputs=r["missing_inputs"],
            assumptions=r["assumptions"],
        )
        dump = resp.model_dump(mode="json")
        assert dump["masters"]["dalio"]["diversification_factor"] == pytest.approx(
            0.346667, abs=1e-6
        )
        assert dump["fintech"]["take_rate"] == pytest.approx(0.025)
        assert dump["damodaran"]["gordon_ddm"] == pytest.approx(r["damodaran"]["gordon_ddm"])
        assert dump["trend_technical"]["time_series_momentum"] == pytest.approx(
            r["trend_technical"]["time_series_momentum"]
        )
        assert len(dump["curriculum"]) == 14
        assert dump["curriculum"][10]["slug"] == "diversification-math"

    def test_missing_inputs_named_not_fabricated(self, series: StatementSeries):
        r = compute_quant_results(series, {})
        assert r["fintech"]["take_rate"] is None
        assert any("take_rate" in m for m in r["missing_inputs"])
        assert any("risk_parity_weights" in m for m in r["missing_inputs"])
        assert any("gordon_ddm" in m for m in r["missing_inputs"])

    def test_rendered_section_has_no_recommendation_language(self, series: StatementSeries):
        section = render_quant_section(series, self.MARKET)
        assert section is not None
        text = section.content.lower()
        assert "not investment advice" in text
        banned = ("buy this", "sell this", "you should buy",
                  "you should sell", "we recommend")
        for phrase in banned:
            assert phrase not in text
        assert "masters & lenses" in text
        assert "fintech lenses" in text
