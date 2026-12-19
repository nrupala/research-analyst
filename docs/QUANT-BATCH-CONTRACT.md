# Quant batch engine request — contract

Status: SPECIFIED 2026-12-13 (Milo). Engine build: RA lane. UI built against it: `ui/quant.html` + `ui/quant.js`.

Director's settled shape (2026-12-13): Research Analyst stays the front door (the standard report, one company). Quant gets its own screen: many tickers at once, everything deeper than the standard report. One product, one account, one key; Quant is the paid step-up inside Research Analyst, not a second product. Cap: 25 tickers per study unless engine work says otherwise.

## Endpoint

`POST /api/research/quant/batch`

Auth: `X-RA-Key` or `Authorization: Bearer` (the existing `KeyStore`). Quant is paid-layer: a key without the Quant entitlement gets `402`.

### Request

```json
{ "tickers": ["AAPL", "MSFT", "GOOGL"], "discount_rate": 0.09 }
```

- `tickers`: 1 to 25 strings, de-duplicated, upper-cased server-side.
- `discount_rate`: optional decimal. When absent, the engine builds it (WACC build-up), exactly as `GET /api/research/quant` does.

### Response 200

```json
{
  "schema_version": "1.0",
  "generated_at": "2026-12-13T00:00:00Z",
  "tickers": ["AAPL", "MSFT", "GOOGL"],
  "results": [
    {
      "ticker": "AAPL",
      "status": "ok",
      "error": null,
      "name": "Apple Inc.",
      "statements_source": "SEC EDGAR ...",
      "periods": ["FY2021", "FY2022", "FY2023", "FY2024", "FY2025"],
      "metrics": {
        "roe": 0.0, "net_margin": 0.0, "asset_turnover": 0.0, "equity_multiplier": 0.0,
        "altman_z": 0.0, "beneish_m": 0.0, "sloan_accruals": 0.0, "ccc_days": 0.0,
        "dcf_per_share": 0.0, "price": 0.0, "upside_pct": 0.0, "momentum_12_1": 0.0
      },
      "missing_inputs": ["altman_z: retained_earnings"]
    }
  ],
  "ranks": { "roe": { "AAPL": 1, "MSFT": 2 } },
  "rank_direction": { "roe": "higher", "beneish_m": "lower", "price": "none" },
  "disclaimer": "Research/education only. Not investment advice."
}
```

Metric values are the latest-period values from the same computation path as the single-ticker Quant tab (`compute_quant_results`), so a row in the Quant screen matches that company's Quant tab. Fractions are decimals (0.123 = 12.3%). Metric names are the UI's column keys; if the engine names differ, change `QUANT_METRICS` in `ui/quant.js` in the same PR.

Rank direction used by the UI: higher ranks first for `roe`, `net_margin`, `asset_turnover`, `altman_z`, `upside_pct`, `momentum_12_1`; lower ranks first for `beneish_m`, `sloan_accruals`, `ccc_days`; not ranked: `equity_multiplier`, `dcf_per_share`, `price`.

## Rules

1. Missing stays missing: an unavailable metric is `null` and named in `missing_inputs`. Never zero-filled, never ranked.
2. Ranks run across the tickers in this request only, over non-null values; ties share a rank.
3. One ticker failing never fails the batch: that row carries `status: "error"` and a named `error`.
4. Each company's statements load once per request; no per-metric refetch.
5. Same numbers as the single-ticker path: no second computation path.
6. Errors: `400` for empty, more than 25, or malformed tickers (named); `401` no or invalid key; `402` key without the Quant entitlement; `429` rate cap. `404`/`405` are what the UI sees until this ships, and it says so plainly.
7. Metering: the RA lane decides whether a study counts as one call or N quant calls, and states it on the pricing page.
8. Research/education only, as everywhere in the product.
