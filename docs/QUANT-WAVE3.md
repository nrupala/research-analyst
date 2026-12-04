<!--
Copyright (C) 2026 2351485 ALBERTA INC. — SPDX-License-Identifier: AGPL-3.0-or-later
See LICENSE and COMMERCIAL-LICENSE.md for licensing terms (commercial licenses available).
-->

# Quant Wave 3 — Masters, Trend & Technical, Fintech (B1–B6, G1, G2, C1 + C2(a))

Status: BUILT on branch `wright/quant-wave3-2026-12-02` off main `45db9a3`.
Self-contained on main: no Wave 1 or Wave 2 code is imported. Where an item
leans on an unmerged interface it is named as a dependency (see
*Dependencies*), never silently assumed.

Research and education only. Nothing in this wave recommends an action:
screens report numbers and whether published criteria are met; rule states
describe the data given; hit rates are computed from supplied outcomes.

## What shipped, per item

| Item | Where | What it is |
|---|---|---|
| B1 Graham deep dive | `quant_engine/masters.py`: `graham_number`, `net_current_asset_value_per_share`, `graham_screen` | The statistical method of *Security Analysis* as working screens: Graham number, net-net working capital per share, and the defensive-investor criteria (P/E ≤ 15, P/B ≤ 1.5, product ≤ 22.5, current ratio ≥ 2, no EPS deficits in window), each reported met / failed / untested — untested criteria are named, never counted either way. |
| B2 Dalio methods | `quant_engine/masters.py`: `diversification_factor`, `risk_parity_weights`, `debt_cycle_gauge`, `debt_cycle_template` | Holy-grail diversification math (1 + (n−1)ρ)/n, risk-parity / All-Weather inverse-volatility weights, the credit-vs-income debt-cycle gauge, and the template stage (early / bubble / top / deleveraging) as a documented heuristic over the leverage gap and level. Ported from `quant/src/lenses/dalio.ts` with the TS goldens preserved. |
| B3 Buffett reports track | `quant_engine/masters.py`: `owner_earnings`, `moat_check`, `equity_bond_spread`, `buffett_track` | The Berkshire-letter method applied to any filer's reported numbers: owner earnings (NI + D&A − capex − ΔWC, 1986 letter definition), moat persistence (share of periods ROIC clears a hurdle), equity-bond spread (earnings yield − Treasury yield). `buffett_track` composes all three over a statement series; its ROIC base (equity + debt) is stated in the docstring, not hidden. |
| B4 Famous quant methods | `quant_engine/curriculum.py`: `METHODS`, `methods_curriculum`, `kelly_fraction`; this doc's *Topic queue* | Fourteen methods in dependency order, each with its literacy requirements (what the reader must know first) and the engine function that computes it here. The order is load-bearing and test-asserted: no method appears before its dependencies. |
| B5 Damodaran lenses | `quant_engine/damodaran_lenses.py` | Beyond the value-drivers lens: Gordon DDM, two-stage DDM, justified P/E + relative valuation (the relative-valuation framework), two-stage FCFF growth-company value, distressed-company expected value, private-firm illiquidity discount + size-adjusted cost of equity, and real options (Black-Scholes expansion option; equity as a call on firm value). |
| B6 Other value lenses | `quant_engine/masters.py`: `schloss_screen`, `klarman_check` | Schloss cigar-butt criteria (price vs book, price vs NCAV, minimal debt) and Klarman margin-of-safety absolutism (margin vs an explicit required threshold, default one third; the threshold is an input, not a hidden constant). |
| G1 Trend methods | `quant_engine/trend_rules.py` | Time-series momentum, cross-sectional momentum ranking, price-vs-long-average trend filter, Weinstein stage (documented simplification), Darvas-box breakout geometry, and `hit_rate` — which computes a rate from supplied outcomes so no payload ever carries an asserted rate. |
| G2 Technical toolkit | `quant_engine/technical.py` | SMA, EMA (SMA-seeded, re-seeds after gaps), Wilder RSI, MACD, Bollinger Bands (population stdev), OBV, VWAP, moving-average system state. Every payload carries the evidence-base note: indicators describe the computed series; MA/momentum have the strongest academic record (Brock et al. 1992; Jegadeesh & Titman 1993); RSI/MACD/Bollinger evidence is mixed out of sample after costs; no predictive claim is made. |
| C1 Fintech lenses | `quant_engine/fintech.py` | Take rate, net interest margin, CAC/LTV with CAC payback, cohort retention, unit economics with break-even scale. |
| C2(a) Fintech full-depth | `quant_engine/fintech.py`: `fintech_analysis`, `FintechAnalysis` | The C1 lenses composed into one surface over an explicit input set. Inputs a filer does not report are named in `missing_inputs`; the corresponding fields are null — the surface shows the shape of a complete analysis and honestly blanks what the data does not reach. C2(b) (lab tech-stack) is Wave 4 and is not built here. |

## Payload wiring

`compute_quant_results` (in `reports/quant_section.py`) gains five keys —
`masters`, `damodaran`, `trend_technical`, `fintech`, `curriculum` — and the
report section renders them under *Masters & Lenses*, *Trend & Technical*,
and *Fintech Lenses*. Typed models for every new key live in `api_models.py`
(`QuantMastersPayload` and sub-models, `QuantDamodaranPayload`,
`QuantTrendTechnicalPayload`, `QuantFintechPayload`, `QuantMethodEntry`),
and `_serve_quant` passes all five through. A Gate 49 regression test
constructs `QuantAPIResponse` from computed results and asserts the values
survive `model_dump` — the Wave 2 lesson (pydantic silently drops unknown
keys) applied forward.

Optional caller inputs ride the existing `market` dict: `treasury_yield`,
`cost_of_equity`, `stable_growth`, `high_growth`, `high_growth_years`,
`wacc`, `asset_volatilities`, `n_streams`, `avg_correlation`,
`intrinsic_value`, distress/expansion inputs, and the fintech input set
(`gtv`, `fintech_net_revenue`, `net_interest_income`,
`average_earning_assets`, `sales_marketing_spend`, `new_customers`,
`arpu_monthly`, `fintech_gross_margin`, `monthly_churn`, `cohort_active`,
`cohort_initial`, `revenue_per_user`, `variable_cost_per_user`,
`fixed_costs`, `users`). Absent inputs produce null fields plus a naming
entry in `missing_inputs` — never an estimate.

Trend/technical rows are computed on period-end statement prices; the
payload's `assumptions` state that windows are in periods, not days, and
that RSI(14)/MACD at standard parameters are usually undefined on annual
data and are then reported missing. That is the honest consequence of the
data the quant path has today.

## Goldens (hand-computed before the code ran)

- Diversification factor (15, 0.30) = 5.2/15 = 0.346667; risk parity
  [0.20, 0.10] → [1/3, 2/3]; debt-cycle gauge (0.20, 0.10) expansion,
  (0.02, 0.10) contraction, (0.08, 0.10) stable.
- Graham number (EPS 2, BVPS 10) = √450 = 21.2132; NCAV/share
  (500 − 300)/100 = 2.0.
- Owner earnings 100 + 20 − 30 − 5 = 85; equity-bond spread
  5/100 − 4% = +0.01.
- Gordon DDM 2/(0.10 − 0.04) = 33.3333; two-stage DDM (D0 1, 20% × 3y,
  3% stable, r 10%) = 22.6824; justified P/E 0.5 × 1.04/0.06 = 8.6667;
  growth value (FCFF 100, 15% × 2y, 3%, WACC 10%) = 1822.0779;
  distressed 0.7 × 100 + 0.3 × 40 = 82; private firm 100 × 0.75 = 75;
  Black-Scholes (S=K=100, T=1, r=5%, σ=20%) = 10.4506.
- SMA [1,2,3,4] w2 → [—, 1.5, 2.5, 3.5]; RSI rising → 100, flat → 50;
  OBV [10,11,10]/[100,200,300] → [0, 200, −100]; VWAP [10,20]/[1,3] →
  [10, 17.5].
- TSMOM [100, 105, 110] lookback 2 → +0.10; hit rate [T,T,F,T] → 0.75
  (computed by `hit_rate`, asserted nowhere).
- Take rate 25/1000 = 0.025; NIM 40/1000 = 0.04; CAC/LTV: CAC 100,
  LTV 2000, ratio 20, payback 2.5 months; break-even 10000/20 = 500 users.
- Kelly (p 0.6, b 1) = 0.2.

## Topic queue (B4 — the TWF blog queue, dependency-ordered)

1. Expected value — probabilities sum to 1; weighted averages.
2. Base rates — expected value; counting a reference class.
3. Multiples — division; what EPS and EBITDA mean.
4. DuPont decomposition — the three statements; ratios.
5. Accruals (Sloan) — cash flow vs profit; balance-sheet basics.
6. CAPM — expected value; risk-free rate; volatility as a risk proxy.
7. Discounted cash flow — CAPM; present value; free cash flow.
8. Reverse DCF — DCF; solving for an unknown.
9. Margin of safety — DCF; the idea that estimates are wrong.
10. Monte Carlo DCF — DCF; distributions, not point estimates.
11. Diversification math — variance and correlation, intuitively.
12. Kelly criterion — expected value; logarithms, intuitively; odds.
13. Mean reversion — averages over a full cycle; multiples.
14. Magic Formula — earnings yield; return on capital; ranking.

The machine-readable form of this queue is
`quant_engine.curriculum.METHODS` (slug, dependencies, literacy
requirements, engine reference, one-line summary per entry).

## Dependencies (named, per the build rules)

- **Monte Carlo DCF** and **mean reversion** (curriculum entries 10 and
  13) are Wave 1 functions on PR #151 (`wright/quant-wave1-2026-12-02`,
  unmerged). Their `engine_ref` says so explicitly; nothing here imports
  them.
- **Daily price history** for standard-parameter RSI/MACD/200-period
  averages depends on the history work (Wave 2's E1 path, PR not yet
  opened at build time). Until it lands, those rows report missing on
  annual statement series.

## Gate 49 correspondence

Artifact inventory (this change): 6 new engine modules (`masters`,
`damodaran_lenses`, `technical`, `trend_rules`, `fintech`, `curriculum`),
`quant_engine/__init__` exports, 5 new payload keys + typed models,
3 new rendered subsections, 47 tests in `tests/test_quant_wave3.py`,
this document, the API-reference section, and the CHANGELOG entry.
Documented set: the same list — every payload key named above appears in
`docs/API-REFERENCE.md`, and every module appears in the table at the top
of this document. No undocumented surface was added; no documented item
is missing from the artifact.

## Diagnostics story

This wave adds no new surface, server, or storage. Failures inside the
new engine functions surface the same way as the rest of the quant
engine: pure functions return nulls with named missing inputs, and the
report/quant payload carries them in `missing_inputs`. The product's
diagnostics story (logs, bundle export, send-to-developer) is unchanged
by this wave and is documented with the ship-evidence work.
