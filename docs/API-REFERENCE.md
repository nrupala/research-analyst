<!--
Copyright (C) 2026 2351485 ALBERTA INC. — SPDX-License-Identifier: AGPL-3.0-or-later
See LICENSE and COMMERCIAL-LICENSE.md for licensing terms (commercial licenses available).
-->

# Research Analyst — API Reference & Integration Samples (Phase 9c)

The public REST surface is typed and versioned (`schema_version` on every
payload). Formats: `json` (default), `xml`, `markdown`, `html`, `ts`
(TypeScript definitions) via `?format=` or the `Accept` header.

## Endpoints

| Endpoint | Method | Purpose | Formats |
|---|---|---|---|
| `/api/research` | POST | Full 7-step research report | json, xml, markdown, html, ts, csv, pdf |
| `/api/research/quant` | GET | Quant engine results for a ticker | json |
| `/api/research/quant/presets` | GET | Quant Lab assumption presets (bull/base/bear templates) | json |
| `/api/research/quant/share` | GET | Replay a shareable assumption link (`?a=<token>`) | json |
| `/api/research/quant/citations` | GET | Per-input source citations for the assumption panel | json |
| `/api/research/quant/export` | GET | Quant analysis export (`?format=csv\|pdf`) | csv, pdf |
| `/api/quant/scenarios` | POST / GET | Save / list your Quant Lab scenarios (key required) | json |
| `/api/quant/scenarios/{id}` | DELETE | Delete your Quant Lab scenario | json |
| `/api/research/embed` | GET | Standalone embed card for a ticker's report | html |
| `/api/research/shared/{token}` | GET | A saved scenario's report via its share link (no key) | all research formats |
| `/api/scenarios` | POST / GET | Save / list your scenarios (key required) | json |
| `/api/scenarios/{id}` | DELETE | Delete your scenario (kills its share link) | json |
| `/api/watchlist` | POST / GET | Add / list your watched tickers (key required) | json |
| `/api/watchlist/{ticker}` | DELETE | Remove a ticker from your watchlist | json |
| `/api/watchlist/quotes` | GET | Current prices for your watchlist, each with its source | json |
| `/api/compare` | POST | Multi-ticker comparative (2–5) | json, xml, markdown, html, ts |
| `/api/resolve` | POST | Ticker/name resolution (+ international `X.NS`) | json, xml, ts |
| `/api/usage` | GET | Your key's plan, usage, allowance (key required) | json |
| `/api/telemetry/summary` | GET | Aggregate request counts (operator; admin key) | json |
| `/api/disclaimer` | GET | Educational disclaimer (v2) | json |
| `/api/health` | GET | Health check (`status`, `service`, `version`, `commit`) | json |
| `/api/billing/checkout` | POST | Create a Stripe Checkout session for a plan (503 until Stripe is configured) | json |
| `/api/billing/webhook` | POST | Stripe webhook receiver — signed events record grants, revoke keys on cancellation, apply plan changes | json |
| `/api/billing/claim` | GET | Claim the API key minted by a completed checkout session (once per session) | json |
| `/mcp`, `/api/mcp` | POST | MCP endpoint (streamable HTTP, JSON-RPC 2.0, stateless) — the same handler on both paths; `/api/mcp` is the path published in `server.json` | json |

Retired: `POST /api/research/data` answers **404 for everyone** — source
data is never sold, redistributed, or exported as raw data (owner ruling,
2026-10-15). The `csv` and `pdf` formats of `/api/research` export only
the report's own analysis tables.

The `csv` and `pdf` formats export the report's own analysis tables —
never raw source data. The quant endpoint computes over the same
merged, first-source-led statements as the report and names that set
in `statements_source`; it also accepts `discount_rate` and a
URL-encoded JSON `scenarios` array for expected-value computation.

**Quant payload — Wave 1 additions (2026-12-02).** The response's
`quant` object additionally carries:

- `valuation.wacc_buildup` — the A1 WACC build-up (Hamada unlever /
  relever, CAPM cost of equity, after-tax cost of debt, the weights
  used and their basis). Driven by the optional query params `beta`,
  `risk_free_rate`, `equity_risk_premium` and the optional
  `target_equity_weight` / `target_debt_weight` (the MCP `quant` tool
  accepts the same arguments). Any input not supplied is named in the
  block's `missing` list — the server never assumes a value. The
  pre-tax cost of debt is the observed ratio of latest interest
  expense to total debt.
- `valuation.dcf_fade` — a deterministic DCF whose growth rate fades
  linearly from the latest observed FCF growth to the 2.5% terminal
  rate over five years (no cliff), discounted at the built-up WACC
  when available, else the caller's `discount_rate`;
  `valuation.discount_rate_source` names which.
- `valuation.monte_carlo` — a Monte Carlo DCF (2,000 paths, fixed
  seed 42: identical inputs reproduce identical outputs) with
  distributions on growth, FCF margin and the discount rate.
  Dispersions for growth and margin are observed historical standard
  deviations; the discount-rate dispersion (±100 bp) is an analyst
  assumption and is labelled in `assumptions`. Paths whose drawn
  discount rate falls to or below the terminal growth rate are
  excluded and counted in `n_excluded`, never silently dropped.
- `mean_reversion` — exponential fade paths (3-year half-life,
  labelled assumption) for net margin and revenue growth toward a
  target median: an industry median when supplied via the compute
  layer, else the company's own history median — `target_basis`
  names which.
- `lineage` — every input series with the provider/filing source
  that produced it and its as-of date (latest period end carrying
  data). Statements now ingest the full balance sheet, including
  `inventory` and `accounts_payable`, so working-capital days
  (DSO/DIO/DPO) and the forensic screens compute on filed data.

The same blocks render in the report's Quantitative Engine section.
Saving a scenario takes a flat body (`{name, ticker, report_type?,
timeframe?, custom_assumptions?}`) and returns a `scenario_id` and a
`share_token`; the share link is the credential, so treat it like a
password.

### Quant payload — method-depth blocks (Wave 2)

The quant payload (`GET /api/research/quant`, and the MCP `quant` tool,
which serves the identical study) additionally carries:

- `forensics.ccc_latest` / `ccc_change_days` / `ccc_dso_contribution` /
  `ccc_dio_contribution` / `ccc_dpo_contribution` — the cash conversion
  cycle (DSO + DIO − DPO) for the latest computable period and the
  first→last change attribution (D2). `ccc_latest` is `null`, with a
  naming entry in `missing_inputs`, when receivables, revenue, gross
  profit, inventory, and accounts payable do not coexist in any period.
- `forensics.earnings_quality` — per-study summary of the
  earnings-quality dashboard (D3): `periods_compared`,
  `periods_ocf_below_ni`, `mean_accruals_ratio`,
  `latest_accruals_ratio`, `accruals_trend_per_period` (least-squares
  slope of the Sloan accruals ratio). Descriptive screen, not a verdict.
- `valuation.dcf_midyear_enterprise_value` /
  `valuation.dcf_end_of_year_enterprise_value` — a forward DCF of the
  latest free cash flow grown at the observed revenue CAGR for five
  years (an assumption, named in `assumptions`), discounted under the
  mid-year convention (A7: flow *t* at (1+r)^(t−0.5)) beside the same
  inputs under the end-of-year convention.
- `valuation.forecast_conclusion` / `valuation.forecast_steps` — the
  assertive arithmetic forecast (A4): a plain-language conclusion plus
  the full step trace (`label`, `expression`, `result`) so every
  projected number can be re-performed by hand.
- `backtest` — the point-in-time backtest (E4): the framework's screens
  computed on the series truncated three periods before the end
  (`as_of_period`, Altman/Beneish/Sloan as of then), beside the realized
  revenue/FCF growth and price change over the forward window. `null`
  when fewer than five periods exist.
- `history` — statement-history coverage (E1): `n_periods`,
  `span_years`, `meets_10y_quarterly_target` (40 periods).

Two Wave 2 capabilities are engine-level only for now, and the payload
says so in `missing_inputs` rather than inventing their inputs:
`segment_dcf` (A5, sum-of-the-parts DCF in
`research_analyst.quant_engine.segments`) needs segment-level
statements the providers do not supply, and
`relative_valuation_panel` (A6, Magic Formula peer ranking plus a
multiples panel in `research_analyst.quant_engine.peers`) needs peer
statement series the quant path does not fetch. Both are importable
Python APIs with hand-verified tests.

The 10-year quarterly history path (E1) is
`SECEdgarProvider.get_quarterly_financials(ticker, quarters=40)`: it
parses the SEC companyfacts document keeping only single-quarter
(~90-day) durations for flow items and period-end instants for
balance-sheet items, returning `is_annual=False` statements;
`research_analyst.quant_engine.history` assembles trailing-twelve-month
series from quarterly flows and reports per-key coverage. Quarters a
filer did not report do not appear — gaps stay gaps.
### Quant payload — masters, trend & technical, fintech blocks (Wave 3)

The quant payload additionally carries (full detail in
`docs/QUANT-WAVE3.md`):

- `masters.graham` — Graham screen values (P/E, P/B, their product,
  current ratio, EPS-deficit flag) with `criteria_met` /
  `criteria_failed` / `untested` name lists (B1). A screen reports
  criteria; it does not recommend an action.
- `masters.dalio` — `diversification_factor`, `risk_parity_weights`,
  `debt_cycle_gauge`, `debt_cycle_stage`, `leverage_gap`,
  `leverage_level` (B2). The factor and weights are `null` unless the
  caller supplies `n_streams`/`avg_correlation`/`asset_volatilities`
  market inputs; the absence is named in `missing_inputs`.
- `masters.buffett` — `owner_earnings_latest`, moat mean ROIC /
  periods-above-hurdle / reading, `equity_bond_spread_latest` (B3;
  needs a `treasury_yield` market input for the spread and hurdle).
- `masters.schloss` / `masters.klarman` — Schloss criteria lists and
  the Klarman margin of safety vs the one-third threshold (B6; the
  margin needs an `intrinsic_value` market input).
- `damodaran` — `gordon_ddm`, `justified_pe`, `growth_company_value`,
  `distressed_company_value`, `expansion_option_value` (B5). Each is
  `null`, with a naming `missing_inputs` entry, unless its stated
  assumption inputs (`cost_of_equity`, `stable_growth`, `high_growth`,
  distress/expansion inputs) are supplied.
- `trend_technical` — time-series momentum, trend-filter position and
  distance, Weinstein stage, Darvas box, `rsi_14_latest`,
  `macd_latest`, fast/slow period moving averages, and the
  `evidence_base` note (G1/G2). Computed on period-end statement
  prices; standard-parameter RSI/MACD are usually `null` on annual
  data and are reported missing, not estimated.
- `fintech` — take rate, NIM, CAC, LTV, LTV/CAC, CAC payback, cohort
  retention series, contribution per user, total contribution,
  break-even users (C1 + the composed C2(a) surface). Fintech inputs
  are caller-supplied market keys; unsupplied lenses are `null` and
  named in `missing_inputs`.
- `curriculum` — the B4 dependency-ordered method list (slug, name,
  `depends_on`, `literacy_requirements`, `engine_ref`, `summary`):
  the TWF blog topic queue in machine-readable form. Two entries
  (Monte Carlo DCF, mean reversion) name Wave 1 PR #151 as their
  engine dependency.
### Quant Lab (Wave 4: F1, F2, F3)

The lab surfaces ride the same compute path and the same key/rate gates
as `/api/research/quant`. Full record: `docs/QUANT-WAVE4.md`.

- **Presets (F1).** `GET /api/research/quant/presets` returns the three
  templates. Each is a documented convention: a discount-rate delta
  against the caller's own anchor rate (bear +0.02, base 0.00,
  bull −0.01), a terminal growth (0.015 / 0.025 / 0.035), and
  expected-value scenario probabilities (0.50/0.35/0.15,
  0.25/0.50/0.25, 0.15/0.35/0.50). Templates never invent scenario
  values; values always come from the caller.
- **Saved quant scenarios (F1).** `POST /api/quant/scenarios` takes
  either `{name, preset, ticker, anchor_discount_rate, scenario_values:
  [{label, value}]}` (built from a template) or `{name, assumption_set:
  {ticker, preset, discount_rate, terminal_growth, scenarios}}`. The
  response carries the saved scenario, its shareable assumption link,
  and `missing_inputs` naming anything the build could not supply (an
  unanchored discount rate, an unmatched scenario label). List and
  delete mirror `/api/scenarios`; without a key store the endpoints
  answer 503.
- **Shareable assumption link (F2).** `GET /api/research/quant/share?a=
  <token>` recomputes the study from the token's assumption set. The
  token encodes assumptions ONLY (ticker, preset, discount rate,
  terminal growth, scenario values/probabilities) — no statement or
  market data — so the same link reproduces the same computed outputs
  for the same statements.
- **Export (F2).** `GET /api/research/quant/export?ticker=…&format=
  csv|pdf` (assumptions via `discount_rate`/`scenarios` or the share
  token `a`) returns the computed series as CSV or the quant report as
  PDF. Exports carry the computed analysis only — never underlying
  source data — and missing values export as "Not available".
- **Citations (F3).** `GET /api/research/quant/citations?ticker=…`
  (with `preset` + `discount_rate`, or a share token `a`) returns one
  `{input, value, source, as_of, kind}` row per assumption input,
  including the statements row (declared statement source; as-of = the
  latest period). Citation rows also ride both exports.

### Request bodies

```jsonc
// /api/research
{ "ticker": "AAPL", "report_type": "comprehensive", "timeframe": "1Y" }
// report_type: comprehensive | long_term | tactical | all

// /api/compare
{ "tickers": ["AAPL", "MSFT", "NVDA"], "timeframe": "1Y" }

// /api/resolve
{ "query": "Apple" }
```

### API keys, metering and allowances

The analysis endpoints also serve a keyed lane for API plans. Send
`X-RA-Key: <key>` to attribute calls to your key:

- A valid key without `api.access` gets **403**; an invalid or revoked
  key gets **401**. On a deployment with a key system configured,
  keyless calls get **401** too — there is no keyless tier; a trial
  is a key with a small monthly allowance (Director's ruling,
  2026-12-14).
- API plans carry a monthly call allowance (API Pro 100,000; API Team
  1,000,000) and a per-key rate cap (60/min Pro, 300/min Team).
  Director-issued keys carry the unlimited plan instead: no per-key
  rate cap and no monthly allowance. Served
  calls count toward the allowance — a call our pipeline fails is never
  counted. Exceeding either limit returns **429**.
- `GET /api/usage` with your key returns today's and this month's
  per-endpoint counts, your plan's allowance, and the remaining calls.

### Typed schemas

```bash
research-analyst schema-export --out exports/
# -> exports/research.schema.json, compare.schema.json, resolve.schema.json
# -> exports/types.d.ts   (TypeScript definitions for every payload)
```

## Python sample

```python
import urllib.request, json

def research(ticker, report_type="comprehensive", fmt="json"):
    body = json.dumps({"ticker": ticker, "report_type": report_type}).encode()
    url = f"https://ra.devinfo.dev/api/research?format={fmt}"
    req = urllib.request.Request(url, data=body,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)

data = research("AAPL")
print(data["schema_version"], data["reports"][0]["title"])
```

## TypeScript sample

```typescript
// types come from: research-analyst schema-export --out exports/
import type { ResearchAPIResponse } from "./exports/types";

const resp = await fetch("https://ra.devinfo.dev/api/research", {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify({ ticker: "MSFT", report_type: "tactical" }),
});
const data = (await resp.json()) as ResearchAPIResponse;
console.log(data.schema_version, data.ticker);
```

## CLI / TUI / Sync

```bash
research-analyst serve                         # web API on 127.0.0.1:8700
research-analyst tui                           # interactive terminal
research-analyst tui --query AAPL              # headless report to stdout
research-analyst sync watchlist.json --out ./data
research-analyst schema-export --out exports/
research-analyst billing generate-key          # paid keys (operator)
```