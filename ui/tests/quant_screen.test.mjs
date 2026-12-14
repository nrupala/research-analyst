// Copyright (C) 2026 2351485 ALBERTA INC.
// SPDX-License-Identifier: Apache-2.0
//
// Headless test for the Quant screen (ui/quant.js): ticker parsing and the
// 25-ticker cap, missing-stays-missing formatting, ranking order with missing
// values last, status messages, and table rendering. No DOM, no network.
//
//   Run:  node ui/tests/quant_screen.test.mjs

import assert from "node:assert";
import vm from "node:vm";
import fs from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC = fs.readFileSync(path.join(__dirname, "..", "quant.js"), "utf8");
const ctx = { module: { exports: {} } };
vm.runInNewContext(SRC, ctx);
const Q = ctx.module.exports;

// parsing + cap
let p = Q.parseTickers("aapl, msft\nGOOGL  aapl");
assert.deepStrictEqual(Array.from(p.tickers), ["AAPL", "MSFT", "GOOGL"]);
assert.strictEqual(p.error, "");
assert.match(Q.parseTickers("").error, /at least one/);
const many = Array.from({ length: 26 }, (_, i) => "T" + i).join(",");
assert.match(Q.parseTickers(many).error, /up to 25/);
assert.strictEqual(Q.parseTickers(Array.from({ length: 25 }, (_, i) => "T" + i).join(",")).tickers.length, 25);
assert.match(Q.parseTickers("AAPL, <script>").error, /Not a ticker/);

// missing stays missing
assert.strictEqual(Q.formatMetric(null, false), "n/a");
assert.strictEqual(Q.formatMetric(undefined, true), "n/a");
assert.strictEqual(Q.formatMetric(NaN, false), "n/a");
assert.strictEqual(Q.formatMetric(0, false), "0.00");
assert.strictEqual(Q.formatMetric(0.1234, true), "12.3%");

// sorting: missing always last, both directions
const rows = [
  { ticker: "A", metrics: { roe: 0.1 } },
  { ticker: "B", metrics: { roe: null } },
  { ticker: "C", metrics: { roe: 0.3 } },
];
assert.deepStrictEqual(Q.sortRows(rows, "roe", true).map((r) => r.ticker), ["C", "A", "B"]);
assert.deepStrictEqual(Q.sortRows(rows, "roe", false).map((r) => r.ticker), ["A", "C", "B"]);

// status messages
assert.strictEqual(Q.statusMessage(200), "");
assert.match(Q.statusMessage(404), /not live yet/);
assert.match(Q.statusMessage(402), /paid step-up/);
assert.match(Q.statusMessage(401), /API key/);

// rendering: n/a shown, n/a never ranked, error rows named, links to the Analyst
const html = Q.renderQuantTable({
  results: [
    { ticker: "AAA", status: "ok", metrics: { roe: 0.2, altman_z: null }, missing_inputs: ["altman_z: retained_earnings"] },
    { ticker: "BBB", status: "error", error: "no filings found" },
  ],
  ranks: { roe: { AAA: 1 }, altman_z: {} },
}, "roe", true);
assert.ok(html.includes("20.0% <span class=\"quant-rank\">#1</span>"));
assert.ok(html.includes('title="Missing inputs: altman_z: retained_earnings"'));
assert.ok(html.includes("Not studied: no filings found"));
assert.ok(html.includes('href="/?ticker=AAA"'));
assert.ok(!/n\/a <span class="quant-rank">/.test(html));

console.log("quant_screen.test.mjs: all assertions passed");
