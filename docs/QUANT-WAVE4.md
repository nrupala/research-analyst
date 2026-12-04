<!--
Copyright (C) 2026 2351485 ALBERTA INC. — SPDX-License-Identifier: AGPL-3.0-or-later
See LICENSE and COMMERCIAL-LICENSE.md for licensing terms (commercial licenses available).
-->

# Quant Wave 4 — Pro Polish + Lab Tech-Stack (F1, F2, F3 + C2(b))

Status: BUILT on branch `wright/quant-wave4-2026-12-02` off main `45db9a3`.
Self-contained on main: no Wave 1–3 code is imported. Where an item leans
on an unmerged interface it is named as a dependency (see *Dependencies*),
never silently assumed.

Research and education only. Nothing in this wave recommends an action:
presets are documented template conventions, screens report numbers, and
the share link carries assumptions — never a conclusion.

## What shipped, per item

| Item | Where | What it is |
|---|---|---|
| F1 Assumption presets | `quant_engine/lab.py`: `PRESETS`, `list_presets`, `build_assumption_set`; `GET /api/research/quant/presets` | Bull/base/bear templates for the lab's assumption set. A template is three documented conventions: a discount-rate delta against the caller's own anchor (bear +0.02, base 0.00, bull −0.01), a terminal growth (0.015 / 0.025 / 0.035 — base matches the engine's existing `_TERMINAL_GROWTH` constant), and expected-value scenario probabilities (bear-weighted 0.50/0.35/0.15, base 0.25/0.50/0.25, bull-weighted 0.15/0.35/0.50). Scenario *values* always come from the caller; a template never invents one. An unanchored discount rate and an unmatched scenario label are returned in `missing_inputs`, named — never defaulted. |
| F1 Saved scenarios | `quant_scenarios.py`: `QuantScenarioStore`; `POST/GET /api/quant/scenarios`, `DELETE /api/quant/scenarios/{id}` | Named assumption sets saved per API key. Persistence mirrors the app's existing state handling exactly (the `scenarios.py` / `watchlists.py` pattern: JSON file in the state directory — `quant_scenarios.json` beside the key file, or `RA_BILLING_QUANT_SCENARIOS_FILE` — best-effort load/save, in-memory when no path is configured, 100 per key, foreign ids indistinguishable from missing). No new persistence layer was introduced. Dormant (503) without a key store, like the billing endpoints. |
| F2 Export | `quant_export.py`: `quant_csv`, `quant_pdf`; `GET /api/research/quant/export?format=csv\|pdf` | CSV of the computed series — per-period DuPont rows plus every computed scalar, grouped (`meta`, `trends`, `dupont`, `forensics`, `valuation`, `allocation`, `expected_value`, `assumptions`, `missing_inputs`, `citations`) — and a PDF report of the quant analysis rendered by the app's stdlib PDF writer conventions. Exports carry the computed analysis only, never underlying source data (the F1.6 licensing boundary in `report_export.py`). Missing values export as "Not available", never zero. |
| F2 Shareable assumption link | `quant_engine/lab.py`: `encode_assumption_link` / `decode_assumption_link`; `GET /api/research/quant/share?a=<token>` | The token (`ra1.` + base64url of the canonical assumption-set JSON) encodes the assumption set ONLY — ticker, preset, discount rate, terminal growth, scenario values/probabilities. No statement data, no market data, no computed output. Opening the link recomputes the study from live statements through the same `_serve_quant` path; a test proves the returned payload is identical to the direct call with the same assumptions (generated_at excepted), and a compute-level test proves identical results from decoded parameters. Tampered, non-JSON, wrong-schema, and non-finite tokens are named 400s. |
| F3 Per-input source citations | `quant_engine/lab.py`: `assumption_citations`; `GET /api/research/quant/citations`; citation rows ride the F2 exports | Every assumption input carries `{input, value, source, as_of, kind}`: the statements row (source = the payload's declared `statements_source`, as-of = the latest period), the discount rate (preset template applied to the caller anchor, or caller-supplied), terminal growth (template or caller), and per-scenario value (caller-supplied) and probability (template, caller, or *not supplied* — named as such). A Gate 49 test asserts the citation input set is exactly the assumption input set: nothing dropped, nothing invented. |
| C2(b)(i) Performance budget | `quant_engine/lab.py`: `LAB_PERF_BUDGET`; `tests/test_quant_lab_perf.py` | Stated budget for the quant payload path: median compute of `compute_quant_results` over a 10-period fully-populated series < **250 ms**; serialized payload < **256 KiB**. Measured at build time on the build VM: median **0.273 ms**, payload ≈ **3.2 KB**. The budget is a regression ceiling with wide headroom — it exists to catch an accidental quadratic or a payload blowup, not to micro-benchmark. Changing it requires changing `lab.py` and this doc in the same commit. |
| C2(b)(ii) Numerical-accuracy tests | `tests/test_quant_accuracy.py` | Hand-computed known-answer cases across the engine surface that exists ON MAIN: CAGR/YoY/margins/log-linear trend, the DuPont identity and averaged second period, Altman Z (Z = 3.345 on the hand fixture), Beneish M (M = −2.34401 on a fixture where every index is 1 except SGI = 1.1 and TATA = 0.01), Sloan/cash-conversion/working-capital days, CAPM, WACC, a one-period DCF (EV = 1571.428571), the Gordon inversion, a reverse-DCF round-trip recovering g = 0.08, percentile, sensitivity grid, operating tax rate, expected value, margin of safety, tornado, and the bisection solver. **Limit, stated plainly:** the Wave 1–3 engine additions (WACC build-up, Monte Carlo DCF, masters, trend rules, fintech) live on unmerged branches PR #151/#154/#155 and are not covered here; their accuracy tests ride with those branches. |
| C2(b)(iii) Lab diagnostics story | This section | See *Diagnostics* below. |

## Payload wiring

The lab rides the existing compute path — `_serve_quant` in `server.py`,
shared with the REST endpoint and the MCP quant tool — so a preset, a
saved scenario, a share link, and a direct call with the same assumptions
all produce the same study by construction, not by parallel
implementation.

`api_models.py` is deliberately **not** extended in this wave: the
chart-layer PR (#142) owns that file this cycle (collision fence). The
lab's non-payload surfaces (presets, citations, saved scenarios) answer
as `JSONResponse` dicts — the established scenarios/watchlist precedent —
and Gate 49 regression tests pin their exact key sets so no key the lab
emits can be silently dropped on the wire. When #142 lands, typing these
surfaces into `api_models.py` is a mechanical follow-up.

## Diagnostics (C2(b)(iii)) — the lab's ship-evidence story

Consistent with the Ship-Evidence Standard (logs, diagnostics page,
crash capture, help files; one-action bundle export with a user-fired
send-to-developer path):

- **Logs.** The quant path logs through the `research_analyst.reports.
  quant_section` and `research_analyst.server` loggers: profile/price
  fetch failures are logged at debug with the ticker and reason, and
  pipeline errors on the metered endpoints are recorded via
  `telemetry.record_error(endpoint, error_type)` and logged with
  tracebacks. The lab modules themselves are pure (no I/O, no logging)
  by design — every failure they can raise is a named `ValueError` at a
  validated boundary, which the server turns into a named 400.
- **Diagnostics.** `GET /api/telemetry/summary` (admin-key gated) is the
  app's diagnostics surface for request/error counts. The lab adds no
  second diagnostics surface; its budgets (C2(b)(i)) and accuracy suite
  (C2(b)(ii)) are the lab-specific health evidence, runnable any time
  via `pytest tests/test_quant_lab_perf.py tests/test_quant_accuracy.py`.
- **Crash capture.** The app-side crash recorder and the one-action
  diagnostics bundle (`GET /api/diagnostics/bundle`, with the
  user-fired send-to-developer path to info@aimlds.org) are PR #149's
  lane and are **not** rebuilt here. The lab's story against them: a
  quant request that fails inside the bundle's coverage is captured by
  that recorder like any other request; the lab introduces no new
  failure mode outside it (pure functions, validated inputs, no new
  persistence beyond the fleet-pattern JSON store, whose load/save
  failures are logged, never raised). **Dependency:** until #149 lands,
  the bundle leg of this story is documented, not live.
- **Help.** This doc, the API reference's Quant Lab section, and the
  preset templates' own documentation in `quant_engine/lab.py` (every
  template constant is stated in code and in the F1 table above).

## Goldens (hand-computed before the code ran)

- Base preset, anchor 0.09: discount rate 0.09, terminal growth 0.025,
  probabilities 0.25/0.50/0.25. Bear: 0.11 / 0.015. Bull: 0.08 / 0.035.
- Expected value of (80 @ 0.25, 100 @ 0.50, 130 @ 0.25) = 102.5.
- Altman Z hand fixture: X = (0.15, 0.30, 0.15, 1.25, 1.5) → Z = 3.345.
- Beneish hand fixture: M = −2.34401 (derivation in the accuracy suite).
- DCF: FCF₀ 100, one year at 10%, r = 10%, g = 3% → EV = 1571.428571.

## Gate 49 correspondence

- Documented set (this doc + API reference) → artifact: every endpoint
  named above exists and is test-covered; every preset constant in the
  F1 table matches `PRESETS` in code (asserted by the golden tests).
- Artifact → documented set: the branch's route inventory was diffed
  against the API reference; the seven quant-lab routes
  (`/api/research/quant/presets`, `/share`, `/citations`, `/export`,
  `/api/quant/scenarios` ×3) are all documented, and no undocumented
  route was added. The zero-lost-keys runtime check runs in
  `tests/test_quant_wave4.py` (exact key sets for presets and saved
  scenarios; full field coverage for the CSV; citation set equality).

## Dependencies (named, not assumed)

- **PR #151 (Wave 1)** — F3 is built to E3's lineage interface (source +
  as-of per input). On main today the statements citation takes its
  source from the payload's declared `statements_source` and its as-of
  from the latest period; when #151 lands, per-series lineage can feed
  finer-grained statement citations without changing the citation shape.
- **PR #149 (ship-evidence)** — the diagnostics bundle + crash capture
  the lab's diagnostics story points at (see above).
- **PR #142 (chart layer)** — owns `api_models.py`, `reports/
  quant_section.py`, and the UI files; this wave modifies none of them.
  The assumption panel's *rendering* of F1/F3 in the web UI rides that
  layer; this wave ships the engine, payload, and API surfaces the
  panel consumes.
- **Waves 2–3 (PR #154/#155)** — their payload keys (masters, fintech,
  trend) are not exported by `quant_csv`/`quant_pdf` yet, because those
  keys do not exist on main; the exporters iterate the on-main payload
  models, so the rows appear automatically once the typed models carry
  them — except the CSV's explicit group list, which gains their groups
  in the wave that merges them.
