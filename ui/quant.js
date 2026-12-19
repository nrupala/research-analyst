// Copyright (C) 2026 2351485 ALBERTA INC.
// SPDX-License-Identifier: Apache-2.0
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

"use strict";

// Research Analyst — Quant screen (the paid step-up inside Research Analyst).
// One product, one account, one key: this page studies up to 25 tickers at
// once against POST /api/research/quant/batch (contract:
// docs/QUANT-BATCH-CONTRACT.md). Missing stays missing — a null is shown as
// "n/a" with its named inputs, never zero-filled, never ranked.
// Research/education only.

var QUANT_MAX_TICKERS = 25;
var QUANT_ENDPOINT = "/api/research/quant/batch";
var QUANT_KEY_STORE = "ra_quant_key"; // sessionStorage only — cleared when the tab closes

// Columns, in display order. dir: "higher" | "lower" | "none" (none = shown, never ranked).
var QUANT_METRICS = [
    { key: "roe", label: "ROE", pct: true, dir: "higher" },
    { key: "net_margin", label: "Net margin", pct: true, dir: "higher" },
    { key: "asset_turnover", label: "Asset turnover", pct: false, dir: "higher" },
    { key: "equity_multiplier", label: "Equity multiplier", pct: false, dir: "none" },
    { key: "altman_z", label: "Altman Z", pct: false, dir: "higher" },
    { key: "beneish_m", label: "Beneish M", pct: false, dir: "lower" },
    { key: "sloan_accruals", label: "Sloan accruals", pct: true, dir: "lower" },
    { key: "ccc_days", label: "Cash conversion (days)", pct: false, dir: "lower" },
    { key: "dcf_per_share", label: "DCF / share", pct: false, dir: "none" },
    { key: "price", label: "Price", pct: false, dir: "none" },
    { key: "upside_pct", label: "DCF upside", pct: true, dir: "higher" },
    { key: "momentum_12_1", label: "Momentum 12-1", pct: true, dir: "higher" }
];

/** Parse free text (commas, spaces, new lines) into unique upper-case tickers; returns {tickers, error}. */
function parseTickers(text) {
    var seen = {}, out = [];
    String(text || "").split(/[\s,;]+/).forEach(function (t) {
        t = t.trim().toUpperCase();
        if (!t) return;
        if (!/^[A-Z0-9][A-Z0-9.\-^=]{0,14}$/.test(t)) { out.bad = (out.bad || []).concat(t); return; }
        if (!seen[t]) { seen[t] = true; out.push(t); }
    });
    if (out.bad && out.bad.length) return { tickers: [], error: "Not a ticker: " + out.bad.join(", ") };
    if (!out.length) return { tickers: [], error: "Enter at least one ticker." };
    if (out.length > QUANT_MAX_TICKERS) return { tickers: [], error: "A study holds up to " + QUANT_MAX_TICKERS + " tickers; you entered " + out.length + "." };
    return { tickers: out.slice(), error: "" };
}

/** Format one metric value; "n/a" for null, undefined or non-finite (missing stays missing). */
function formatMetric(v, pct) {
    if (v === null || v === undefined || typeof v !== "number" || !isFinite(v)) return "n/a";
    return pct ? (v * 100).toFixed(1) + "%" : v.toFixed(2);
}

/** Sort result rows by a metric: values first (asc/desc), missing values always last, ticker as tiebreak. */
function sortRows(rows, key, desc) {
    return rows.slice().sort(function (a, b) {
        var va = a.metrics ? a.metrics[key] : null, vb = b.metrics ? b.metrics[key] : null;
        var ma = typeof va !== "number" || !isFinite(va), mb = typeof vb !== "number" || !isFinite(vb);
        if (ma && mb) return a.ticker < b.ticker ? -1 : 1;
        if (ma) return 1;
        if (mb) return -1;
        if (va === vb) return a.ticker < b.ticker ? -1 : 1;
        return desc ? vb - va : va - vb;
    });
}

/** Map an HTTP status from the batch endpoint to a plain message, or "" when the call succeeded. */
function statusMessage(status) {
    if (status === 200) return "";
    if (status === 404 || status === 405 || status === 501) return "The many-ticker Quant engine is not live yet. Until it ships, study one company at a time in the Analyst's Quant tab.";
    if (status === 401) return "Quant needs your Research Analyst API key. Enter it above.";
    if (status === 402 || status === 403) return "Quant is the paid step-up inside Research Analyst. Your key is not on a plan that includes it — see Pricing.";
    if (status === 429) return "Rate limit reached for your key. Wait a minute and run the study again.";
    if (status === 400) return "The engine refused the request as entered. Check the tickers and try again.";
    return "The Quant engine answered " + status + ". Try again shortly.";
}

function escQ(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }

/** Render the result table HTML from a batch payload, sorted by the given metric. */
function renderQuantTable(payload, sortKey, desc) {
    var rows = (payload && payload.results) || [];
    var ranks = (payload && payload.ranks) || {};
    if (sortKey) rows = sortRows(rows, sortKey, desc);
    var head = '<tr><th scope="col">Ticker</th>' + QUANT_METRICS.map(function (m) {
        var active = m.key === sortKey;
        var aria = active ? (desc ? "descending" : "ascending") : "none";
        var hint = m.dir === "higher" ? "Higher ranks first" : m.dir === "lower" ? "Lower ranks first" : "Shown, not ranked";
        return '<th scope="col" aria-sort="' + aria + '"><button type="button" class="quant-sort" data-key="' + m.key + '" title="' + hint + '">' + escQ(m.label) + (active ? (desc ? " \u25BC" : " \u25B2") : "") + "</button></th>";
    }).join("") + '<th scope="col">Open</th></tr>';
    var body = rows.map(function (r) {
        var t = escQ(r.ticker);
        if (r.status && r.status !== "ok") {
            return '<tr class="quant-row--error"><th scope="row">' + t + '</th><td colspan="' + QUANT_METRICS.length + '">Not studied: ' + escQ(r.error || "unavailable") + '</td><td><a href="/?ticker=' + encodeURIComponent(r.ticker) + '">Analyst</a></td></tr>';
        }
        var missing = (r.missing_inputs || []).join(", ");
        var cells = QUANT_METRICS.map(function (m) {
            var v = r.metrics ? r.metrics[m.key] : null;
            var txt = formatMetric(v, m.pct);
            var rk = ranks[m.key] && ranks[m.key][r.ticker];
            var rankHtml = (m.dir !== "none" && typeof rk === "number") ? ' <span class="quant-rank">#' + rk + "</span>" : "";
            var title = txt === "n/a" && missing ? ' title="Missing inputs: ' + escQ(missing) + '"' : "";
            return "<td" + title + ">" + txt + rankHtml + "</td>";
        }).join("");
        var name = r.name ? '<br><span class="quant-name">' + escQ(r.name) + "</span>" : "";
        return '<tr><th scope="row">' + t + name + "</th>" + cells + '<td><a href="/?ticker=' + encodeURIComponent(r.ticker) + '">Full report</a></td></tr>';
    }).join("");
    return '<div class="table-scroll"><table class="quant-table"><caption>Quant study: ' + rows.length + " ticker" + (rows.length === 1 ? "" : "s") + ". Ranks run across this set only; n/a means the inputs were not available and is never ranked.</caption><thead>" + head + "</thead><tbody>" + body + "</tbody></table></div>";
}

if (typeof module !== "undefined" && module.exports) {
    module.exports = { parseTickers: parseTickers, formatMetric: formatMetric, sortRows: sortRows, statusMessage: statusMessage, renderQuantTable: renderQuantTable, QUANT_METRICS: QUANT_METRICS, QUANT_MAX_TICKERS: QUANT_MAX_TICKERS };
}

if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", function () {
        var form = document.getElementById("quant-form");
        if (!form) return;
        var tickersEl = document.getElementById("quant-tickers");
        var keyEl = document.getElementById("quant-key");
        var rateEl = document.getElementById("quant-discount");
        var statusEl = document.getElementById("quant-status");
        var outEl = document.getElementById("quant-results");
        var runBtn = document.getElementById("quant-run");
        var state = { payload: null, sortKey: "", desc: true };

        try { var saved = window.sessionStorage.getItem(QUANT_KEY_STORE); if (saved) keyEl.value = saved; } catch (e) {}
        var pre = new URLSearchParams(window.location.search).get("tickers") || new URLSearchParams(window.location.search).get("ticker");
        if (pre) tickersEl.value = pre.split(",").join(", ");

        function setStatus(msg, isError) { statusEl.textContent = msg; statusEl.className = "quant-status" + (isError ? " quant-status--error" : ""); }
        function draw() { outEl.innerHTML = renderQuantTable(state.payload, state.sortKey, state.desc); }

        outEl.addEventListener("click", function (e) {
            var b = e.target.closest ? e.target.closest(".quant-sort") : null;
            if (!b || !state.payload) return;
            var k = b.getAttribute("data-key");
            var m = QUANT_METRICS.filter(function (x) { return x.key === k; })[0];
            if (state.sortKey === k) state.desc = !state.desc; else { state.sortKey = k; state.desc = !(m && m.dir === "lower"); }
            draw();
        });

        form.addEventListener("submit", async function (e) {
            e.preventDefault();
            var parsed = parseTickers(tickersEl.value);
            if (parsed.error) { setStatus(parsed.error, true); return; }
            var key = keyEl.value.trim();
            if (!key) { setStatus(statusMessage(401), true); return; }
            try { window.sessionStorage.setItem(QUANT_KEY_STORE, key); } catch (e2) {}
            var body = { tickers: parsed.tickers };
            var dr = parseFloat(rateEl.value);
            if (rateEl.value.trim() !== "") {
                if (!isFinite(dr) || dr <= 0 || dr >= 50) { setStatus("Discount rate must be a percentage between 0 and 50.", true); return; }
                body.discount_rate = dr / 100;
            }
            runBtn.disabled = true;
            setStatus("Studying " + parsed.tickers.length + " ticker" + (parsed.tickers.length === 1 ? "" : "s") + "\u2026", false);
            outEl.innerHTML = "";
            try {
                var resp = await fetch(QUANT_ENDPOINT, { method: "POST", headers: { "Content-Type": "application/json", "X-RA-Key": key }, body: JSON.stringify(body) });
                var msg = statusMessage(resp.status);
                if (msg) { setStatus(msg, true); return; }
                state.payload = await resp.json();
                state.sortKey = ""; state.desc = true;
                draw();
                var bad = (state.payload.results || []).filter(function (r) { return r.status && r.status !== "ok"; }).length;
                setStatus("Done. " + (state.payload.results || []).length + " studied" + (bad ? ", " + bad + " not available" : "") + ". Click a column to rank by it.", false);
            } catch (err) {
                setStatus("Could not reach the Quant engine. Check your connection and try again.", true);
            } finally {
                runBtn.disabled = false;
            }
        });
    });
}
