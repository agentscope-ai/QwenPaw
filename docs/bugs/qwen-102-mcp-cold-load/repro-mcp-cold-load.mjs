#!/usr/bin/env node
/**
 * repro-mcp-cold-load.mjs — QWEN-102
 *
 * Reproduces the "/mcp cold-load whole-page crash" report against a running
 * isolated Console + backend, using a real Chromium.
 *
 * Two groups, 3 runs each:
 *   cold — first screen is /mcp (page.goto directly to the route)
 *   hot  — first screen is /chat, wait until the host SDK is installed,
 *          then navigate to /mcp on the client (no document reload)
 *
 * For every run it records the FULL pageerror sequence in arrival order,
 * console errors, failed requests, the typeof
 * window.QwenPaw.host.useSelectedAgent at two sampling points, and whether
 * the React root still has children (whole-page crash signal).
 *
 * Usage:
 *   node repro-mcp-cold-load.mjs --base-url http://127.0.0.1:7103
 *        [--runs 3] [--out-dir ./evidence] [--settle-ms 20000]
 *        [--playwright-core /abs/path/to/playwright-core]
 *
 * No npm install is required: playwright-core is resolved from the Python
 * playwright package's bundled Node driver, or from --playwright-core /
 * PLAYWRIGHT_CORE_PATH.
 */

import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));

function parseArgs(argv) {
  const out = {
    baseUrl: null,
    runs: 3,
    outDir: path.join(HERE, "evidence"),
    settleMs: 20000,
    playwrightCore: process.env.PLAYWRIGHT_CORE_PATH || null,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    const next = () => argv[++i];
    if (a === "--base-url") out.baseUrl = next();
    else if (a === "--runs") out.runs = Number(next());
    else if (a === "--out-dir") out.outDir = path.resolve(next());
    else if (a === "--settle-ms") out.settleMs = Number(next());
    else if (a === "--playwright-core") out.playwrightCore = next();
    else throw new Error(`unknown argument: ${a}`);
  }
  if (!out.baseUrl) throw new Error("--base-url is required");
  out.baseUrl = out.baseUrl.replace(/\/+$/, "");
  return out;
}

/** Locate a usable playwright-core without installing anything. */
function resolvePlaywrightCore(explicit) {
  const candidates = [];
  if (explicit) candidates.push(explicit);
  const pythons = [
    "/Users/mazhijian/miniconda3/envs/qwenpaw-qoder/bin/python",
    "/Users/mazhijian/miniconda3/envs/qwenpaw/bin/python",
    "python3",
  ];
  for (const py of pythons) {
    try {
      const dir = execFileSync(
        py,
        ["-c", "import playwright,os;print(os.path.dirname(playwright.__file__))"],
        { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] },
      ).trim();
      if (dir) candidates.push(path.join(dir, "driver", "package"));
    } catch {
      /* try the next interpreter */
    }
  }
  for (const c of candidates) {
    const entry = path.join(c, "index.js");
    if (fs.existsSync(entry)) {
      const require = createRequire(import.meta.url);
      return { module: require(entry), resolvedFrom: c };
    }
  }
  throw new Error(
    "playwright-core not found; pass --playwright-core <dir> or set " +
      "PLAYWRIGHT_CORE_PATH",
  );
}

const PROBE = `(() => {
  const host = window.QwenPaw && window.QwenPaw.host;
  const root = document.getElementById("root");
  return {
    hasNamespace: Boolean(window.QwenPaw),
    typeofUseSelectedAgent: host ? typeof host.useSelectedAgent : "no-host",
    typeofUseLocale: host ? typeof host.useLocale : "no-host",
    typeofFetch: host ? typeof host.fetch : "no-host",
    typeofReact: host ? typeof host.React : "no-host",
    hostKeys: host ? Object.keys(host) : [],
    rootChildren: root ? root.childElementCount : -1,
    bodyTextLength: (document.body && document.body.innerText || "").length,
    url: location.href,
  };
})()`;

/** Poll a page-side predicate with an explicit deadline. */
async function waitFor(page, fn, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate(fn);
      if (last) return { ok: true, value: last };
    } catch (error) {
      last = String(error);
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  return { ok: false, label, last };
}

function attachCollectors(page, bag) {
  const t0 = Date.now();
  page.on("pageerror", (error) => {
    bag.pageerrors.push({
      t_ms: Date.now() - t0,
      name: error && error.name,
      message: String((error && error.message) || error),
      stack: String((error && error.stack) || ""),
    });
    // Sample the host namespace at the instant of the first error: the
    // late sample can already show a repaired namespace.
    if (bag.pageerrors.length === 1) {
      page
        .evaluate(PROBE)
        .then((probe) => {
          bag.probeAtFirstError = probe;
        })
        .catch(() => {
          bag.probeAtFirstError = null;
        });
    }
  });
  page.on("console", (msg) => {
    if (msg.type() === "error" || msg.type() === "warning") {
      bag.console.push({
        t_ms: Date.now() - t0,
        type: msg.type(),
        text: msg.text().slice(0, 2000),
      });
    }
  });
  page.on("requestfailed", (req) => {
    bag.requestfailed.push({
      t_ms: Date.now() - t0,
      url: req.url(),
      failure: req.failure() && req.failure().errorText,
    });
  });
}

async function shoot(page, file) {
  try {
    await page.screenshot({ path: file, fullPage: false });
    return path.basename(file);
  } catch (error) {
    return `screenshot-failed: ${String(error)}`;
  }
}

async function runOnce(browser, args, group, index) {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
  });
  const page = await context.newPage();
  const bag = { pageerrors: [], console: [], requestfailed: [], probeAtFirstError: null };
  attachCollectors(page, bag);
  const startedAt = new Date().toISOString();
  const shots = {};
  const record = {
    group,
    run: index + 1,
    started_at: startedAt,
    navigation: null,
    probe_early: null,
    probe_late: null,
    host_ready_wait: null,
    settle_wait: null,
    screenshots: shots,
    pageerror_count: 0,
    first_pageerror: null,
    pageerrors: bag.pageerrors,
    console_errors: bag.console.filter((c) => c.type === "error"),
    console_warnings: bag.console.filter((c) => c.type === "warning"),
    requestfailed: bag.requestfailed,
  };

  const target = `${args.baseUrl}/mcp`;
  try {
    if (group === "cold") {
      record.navigation = { method: "goto", url: target };
      await page.goto(target, { waitUntil: "domcontentloaded", timeout: 60000 });
      record.probe_early = await page.evaluate(PROBE);
      shots.cold_early = await shoot(
        page,
        path.join(args.outDir, `cold-${index + 1}-early.png`),
      );
    } else {
      const chat = `${args.baseUrl}/chat`;
      record.navigation = { method: "goto+client-nav", url: chat, then: target };
      await page.goto(chat, { waitUntil: "domcontentloaded", timeout: 60000 });
      record.probe_early = await page.evaluate(PROBE);
      // Condition wait: the host SDK must have installed useSelectedAgent.
      record.host_ready_wait = await waitFor(
        page,
        `(() => {
          const h = window.QwenPaw && window.QwenPaw.host;
          return h && typeof h.useSelectedAgent === "function";
        })()`,
        args.settleMs,
        "host.useSelectedAgent became a function on /chat",
      );
      shots.hot_before_nav = await shoot(
        page,
        path.join(args.outDir, `hot-${index + 1}-before-nav.png`),
      );
      // Client-side navigation: prefer a real sidebar click, fall back to
      // history + popstate (both keep the same document).
      const link = page.locator('a[href="/mcp"], a[href$="/mcp"]').first();
      let clicked = false;
      try {
        await link.click({ timeout: 5000 });
        clicked = true;
      } catch {
        clicked = false;
      }
      if (!clicked) {
        await page.evaluate(() => {
          window.history.pushState({}, "", "/mcp");
          window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
        });
      }
      record.navigation.client_nav = clicked ? "sidebar-click" : "pushState+popstate";
      await waitFor(
        page,
        `location.pathname === "/mcp"`,
        10000,
        "pathname became /mcp",
      );
    }

    // Settle: wait until the host SDK is installed AND the plugin route has
    // had a chance to render, or the deadline expires. Errors are collected
    // throughout, so a crash short-circuits nothing.
    record.settle_wait = await waitFor(
      page,
      `(() => {
        const h = window.QwenPaw && window.QwenPaw.host;
        const root = document.getElementById("root");
        const installed = h && typeof h.useSelectedAgent === "function";
        const rendered = root && root.childElementCount > 0;
        return installed && rendered;
      })()`,
      args.settleMs,
      "host installed and root rendered",
    );
    record.probe_late = await page.evaluate(PROBE);
    shots.settled = await shoot(
      page,
      path.join(args.outDir, `${group}-${index + 1}-settled.png`),
    );
  } catch (error) {
    record.harness_error = String((error && error.stack) || error);
  }

  record.pageerror_count = bag.pageerrors.length;
  record.first_pageerror = bag.pageerrors.length ? bag.pageerrors[0] : null;
  record.probe_at_first_error = bag.probeAtFirstError;
  record.finished_at = new Date().toISOString();
  await context.close();
  return record;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  fs.mkdirSync(args.outDir, { recursive: true });
  const { module: pw, resolvedFrom } = resolvePlaywrightCore(args.playwrightCore);
  // Use the installed full Chromium: the separate headless-shell build is
  // not always downloaded, and `headless: true` alone would demand it.
  const executablePath = pw.chromium.executablePath();
  const browser = await pw.chromium.launch({ headless: true, executablePath });
  const meta = {
    issue: "QWEN-102",
    chromium_executable: executablePath,
    base_url: args.baseUrl,
    runs_per_group: args.runs,
    settle_ms: args.settleMs,
    browser_version: browser.version(),
    playwright_core_resolved_from: resolvedFrom,
    started_at: new Date().toISOString(),
    node_version: process.version,
  };
  const runs = [];
  try {
    for (let i = 0; i < args.runs; i += 1) {
      runs.push(await runOnce(browser, args, "cold", i));
    }
    for (let i = 0; i < args.runs; i += 1) {
      runs.push(await runOnce(browser, args, "hot", i));
    }
  } finally {
    await browser.close();
  }
  meta.finished_at = new Date().toISOString();

  const cold = runs.filter((r) => r.group === "cold");
  const hot = runs.filter((r) => r.group === "hot");
  const summary = {
    cold_pageerror_counts: cold.map((r) => r.pageerror_count),
    hot_pageerror_counts: hot.map((r) => r.pageerror_count),
    cold_typeof_useSelectedAgent_early: cold.map(
      (r) => r.probe_early && r.probe_early.typeofUseSelectedAgent,
    ),
    cold_typeof_useSelectedAgent_late: cold.map(
      (r) => r.probe_late && r.probe_late.typeofUseSelectedAgent,
    ),
    cold_typeof_useSelectedAgent_at_first_error: cold.map(
      (r) => r.probe_at_first_error && r.probe_at_first_error.typeofUseSelectedAgent,
    ),
    hot_typeof_useSelectedAgent_before_nav: hot.map(
      (r) => r.probe_early && r.probe_early.typeofUseSelectedAgent,
    ),
    hot_typeof_useSelectedAgent_late: hot.map(
      (r) => r.probe_late && r.probe_late.typeofUseSelectedAgent,
    ),
    cold_root_children_late: cold.map(
      (r) => r.probe_late && r.probe_late.rootChildren,
    ),
    hot_root_children_late: hot.map(
      (r) => r.probe_late && r.probe_late.rootChildren,
    ),
    cold_first_errors: cold.map(
      (r) => r.first_pageerror && r.first_pageerror.message,
    ),
    reproduced:
      cold.every((r) => r.pageerror_count >= 1) &&
      hot.every((r) => r.pageerror_count === 0),
  };
  const result = { meta, summary, runs };
  const outFile = path.join(args.outDir, "repro-result.json");
  fs.writeFileSync(outFile, `${JSON.stringify(result, null, 2)}\n`);
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
  process.stderr.write(`\n[evidence] ${outFile}\n`);
}

main().catch((error) => {
  process.stderr.write(`${String((error && error.stack) || error)}\n`);
  process.exitCode = 1;
});