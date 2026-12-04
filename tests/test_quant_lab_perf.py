"""Wave 4 C2(b)(i) — the Quant Lab performance budget, enforced.

Stated budget (research_analyst.quant_engine.lab.LAB_PERF_BUDGET):
- compute: the median wall time of compute_quant_results over a
  10-period fully-populated series stays under 250 ms;
- size: the serialized QuantAPIResponse for that series stays under
  256 KiB (262144 bytes).

The budget is a ceiling with wide headroom over the measured cost (the
compute leg measures in single-digit milliseconds on this class of
machine); it exists to catch an accidental quadratic or a payload blowup,
not to micro-benchmark. If a future change legitimately needs more, the
budget changes in lab.py and docs/QUANT-WAVE4.md in the same commit —
never silently in this test.
"""

from __future__ import annotations

import json
import statistics
import time
from datetime import UTC, datetime

from research_analyst.api_models import QuantAPIResponse, QuantDupontPayload
from research_analyst.quant_engine.lab import LAB_PERF_BUDGET
from research_analyst.quant_engine.series import FiscalPeriod, StatementSeries
from research_analyst.reports.quant_section import compute_quant_results

_PERIODS = 10


def _wide_series() -> StatementSeries:
    """Build a 10-period series with every engine input populated, growing at 7% a year."""
    g = [1.07**i for i in range(_PERIODS)]

    def scaled(base: float) -> list[float]:
        return [base * x for x in g]

    return StatementSeries(
        ticker="PERF",
        currency="USD",
        periods=[FiscalPeriod(period=f"FY{2016 + i}") for i in range(_PERIODS)],
        revenue=scaled(1000.0),
        gross_profit=scaled(400.0),
        operating_income=scaled(150.0),
        ebit=scaled(150.0),
        net_income=scaled(100.0),
        eps_diluted=scaled(1.0),
        sga_expense=scaled(100.0),
        depreciation_amortization=scaled(50.0),
        operating_cash_flow=scaled(120.0),
        capital_expenditure=scaled(60.0),
        free_cash_flow=scaled(60.0),
        dividends_paid=scaled(20.0),
        share_buybacks=scaled(10.0),
        total_assets=scaled(2000.0),
        total_equity=scaled(1200.0),
        total_liabilities=scaled(800.0),
        retained_earnings=scaled(500.0),
        ppe_net=scaled(300.0),
        accounts_payable=scaled(80.0),
        total_debt=scaled(200.0),
        cash=scaled(150.0),
        current_assets=scaled(600.0),
        current_liabilities=scaled(400.0),
        inventory=scaled(100.0),
        receivables=scaled(90.0),
        interest_expense=scaled(30.0),
        tax_expense=scaled(40.0),
        shares_outstanding=[100.0] * _PERIODS,
        price=[50.0] * _PERIODS,
    )


def test_compute_time_within_budget():
    """Verify the median compute time over 21 runs of the 10-period series is inside the stated
    budget.
    """
    series = _wide_series()
    market = {"enterprise_value": 9000.0, "discount_rate": 0.09, "currency": "USD"}
    compute_quant_results(series, market)  # warm-up
    samples = []
    for _ in range(21):
        start = time.perf_counter()
        compute_quant_results(series, market)
        samples.append((time.perf_counter() - start) * 1000)
    median_ms = statistics.median(samples)
    assert median_ms < LAB_PERF_BUDGET["compute_ms_median_max"], (
        f"median compute {median_ms:.2f} ms exceeds the stated budget "
        f"{LAB_PERF_BUDGET['compute_ms_median_max']} ms"
    )


def test_payload_size_within_budget():
    """Verify the serialized quant payload for the 10-period series is inside the stated size
    budget.
    """
    series = _wide_series()
    market = {"enterprise_value": 9000.0, "discount_rate": 0.09, "currency": "USD"}
    results = compute_quant_results(series, market)
    payload = QuantAPIResponse(
        ticker="PERF",
        statements_source="synthetic fixture",
        periods=[p.period for p in series.periods],
        currency="USD",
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
        missing_inputs=results["missing_inputs"],
        assumptions=results["assumptions"],
    )
    size = len(json.dumps(payload.model_dump(mode="json")))
    assert size < LAB_PERF_BUDGET["payload_bytes_max"], (
        f"payload {size} bytes exceeds the stated budget "
        f"{LAB_PERF_BUDGET['payload_bytes_max']} bytes"
    )
