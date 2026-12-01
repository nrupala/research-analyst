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

/**
 * backup-cron - fallback runner for the Cloudflare Workers backup.
 *
 * Primary is a GitHub Actions cron (03:00 MDT). This Worker fires at 03:30 MDT
 * and, if the primary did not already snapshot, captures the day. It is
 * independent of GitHub's Actions scheduler, so a GHA outage never loses a backup.
 *
 * Snapshots EVERY Worker (source + settings) and commits changed files to the
 * `backup` branch via the GitHub Git Data API - committing ONLY when the tree
 * actually differs (no empty commits, so a no-op after the primary is silent).
 *
 * Secrets (wrangler secret put - never committed):
 *   CF_API_TOKEN  Cloudflare token, Account > Workers Scripts > Read
 *   GITHUB_TOKEN  GitHub fine-grained PAT, contents:write on GITHUB_REPO only
 * Vars (wrangler.toml):
 *   CF_ACCOUNT_ID, GITHUB_REPO ("owner/repo"), GITHUB_BRANCH ("backup")
 *
 * STORAGE SEAM: pushSnapshot() is the ONLY GitHub-specific function. To drop the
 * PAT and store to R2 instead, replace pushSnapshot() and bind an R2 bucket.
 */

const CF_API = "https://api.cloudflare.com/client/v4";
const GH_API = "https://api.github.com";

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(run(env));
  },
  async fetch(req, env) {
    // Manual test trigger: GET ...?run=1 (kept trivial; the write path still
    // needs valid secrets, so this cannot do anything an attacker couldn't get
    // by waiting for the cron).
    const url = new URL(req.url);
    if (url.searchParams.get("run") !== "1") {
      return new Response("backup-cron: cron runner. Append ?run=1 to trigger manually.\n", { status: 200 });
    }
    const result = await run(env).catch((e) => ({ error: String(e) }));
    return new Response(JSON.stringify(result, null, 2) + "\n", {
      headers: { "content-type": "application/json" },
    });
  },
};

/** Run one backup pass: collect all worker files and push the snapshot, returning worker and file counts with the push result. */
async function run(env) {
  const { files, workerCount } = await collectWorkerFiles(env);
  const res = await pushSnapshot(env, files);
  return { ok: true, workers: workerCount, files: files.length, ...res };
}

// ---- Cloudflare: list + download all workers ----

/** Return the Cloudflare API authorization header built from the worker's API token. */
function cfHeaders(env) {
  return { Authorization: `Bearer ${env.CF_API_TOKEN}` };
}

/** GET a Cloudflare API path with auth and return the decoded JSON, throwing on a non-OK status. */
async function cfJson(env, path) {
  const r = await fetch(CF_API + path, { headers: cfHeaders(env) });
  if (!r.ok) throw new Error(`CF ${path} -> ${r.status}`);
  return r.json();
}

/** Collect every worker script in the account: download each script's modules plus a metadata.json of its settings, returning the file list and worker count. */
async function collectWorkerFiles(env) {
  const acct = env.CF_ACCOUNT_ID;
  const listing = await cfJson(env, `/accounts/${acct}/workers/scripts`);
  const scripts = listing.result || [];
  const files = [];
  for (const s of scripts) {
    const name = s.id;
    try {
      const r = await fetch(`${CF_API}/accounts/${acct}/workers/scripts/${name}`, { headers: cfHeaders(env) });
      if (!r.ok) throw new Error(`download -> ${r.status}`);
      const ctype = r.headers.get("content-type") || "";
      const buf = new Uint8Array(await r.arrayBuffer());
      const modules = parseModules(buf, ctype);
      for (const [fname, text] of Object.entries(modules)) {
        files.push({ path: `workers/${name}/src/${fname}`, content: text });
      }
      const settings = (await cfJson(env, `/accounts/${acct}/workers/scripts/${name}/settings`)).result || {};
      const meta = {
        name,
        created_on: s.created_on || null,
        modified_on: s.modified_on || null,
        compatibility_date: settings.compatibility_date || null,
        compatibility_flags: settings.compatibility_flags || null,
        usage_model: settings.usage_model || null,
        bindings: settings.bindings || null,
      };
      files.push({ path: `workers/${name}/metadata.json`, content: JSON.stringify(meta, null, 2) + "\n" });
    } catch (e) {
      // fail-soft per worker: record the error, keep backing up the rest.
      files.push({ path: `workers/${name}/BACKUP_ERROR.txt`, content: `backup failed: ${String(e)}\n` });
    }
  }
  return { files, workerCount: scripts.length };
}

/** Split a downloaded worker script response into its module files: a single worker.js when the response is not multipart, otherwise one entry per named multipart part (metadata excluded). */
function parseModules(buf, ctype) {
  const dec = new TextDecoder("utf-8");
  if (!ctype.includes("boundary=")) {
    return { "worker.js": dec.decode(buf) };
  }
  const boundary = ctype.split("boundary=")[1].split(";")[0].trim().replace(/^"|"$/g, "");
  const text = dec.decode(buf);
  const out = {};
  for (const part of text.split("--" + boundary)) {
    if (!part.includes("Content-Disposition")) continue;
    const idx = part.indexOf("\r\n\r\n");
    if (idx === -1) continue;
    const head = part.slice(0, idx);
    let body = part.slice(idx + 4).replace(/\r\n$/, "");
    let filename = null;
    let partname = null;
    for (let tok of head.split(";")) {
      tok = tok.trim();
      const fm = tok.match(/^filename="(.*)"$/);
      const nm = tok.match(/^name="(.*)"$/);
      if (fm) filename = fm[1];
      else if (nm) partname = nm[1];
    }
    const key = filename || partname;
    if (!key || key === "metadata") continue;
    out[key] = body;
  }
  return out;
}

// ---- GitHub: atomic commit-on-diff to the backup branch ----

/** Call the GitHub API with the backup token and JSON body handling, throwing with the response text on a non-OK status. */
async function ghApi(env, method, path, body) {
  const r = await fetch(GH_API + path, {
    method,
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "backup-cron",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(body ? { "content-type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw new Error(`GitHub ${method} ${path} -> ${r.status} ${await r.text()}`);
  return r.json();
}

/** Push the collected files to the backup repository as one git commit via blobs, tree, and commit; reports without committing when the tree is unchanged. */
async function pushSnapshot(env, files) {
  const repo = env.GITHUB_REPO;
  const branch = env.GITHUB_BRANCH;
  const ref = await ghApi(env, "GET", `/repos/${repo}/git/ref/heads/${branch}`);
  const headSha = ref.object.sha;
  const headCommit = await ghApi(env, "GET", `/repos/${repo}/git/commits/${headSha}`);
  const baseTreeSha = headCommit.tree.sha;

  const tree = [];
  for (const f of files) {
    const blob = await ghApi(env, "POST", `/repos/${repo}/git/blobs`, {
      content: b64utf8(f.content),
      encoding: "base64",
    });
    tree.push({ path: f.path, mode: "100644", type: "blob", sha: blob.sha });
  }
  const newTree = await ghApi(env, "POST", `/repos/${repo}/git/trees`, { base_tree: baseTreeSha, tree });
  if (newTree.sha === baseTreeSha) {
    return { committed: false, reason: "no changes (primary already captured today)" };
  }
  const stamp = new Date().toISOString().slice(0, 16) + "Z";
  const commit = await ghApi(env, "POST", `/repos/${repo}/git/commits`, {
    message: `chore(backup): worker snapshot ${stamp} [skip ci] (fallback)`,
    tree: newTree.sha,
    parents: [headSha],
  });
  await ghApi(env, "PATCH", `/repos/${repo}/git/refs/heads/${branch}`, { sha: commit.sha });
  return { committed: true, commit: commit.sha };
}

/** Encode a text string as base64 of its UTF-8 bytes, as the GitHub git-data API expects for blob content. */
function b64utf8(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}
