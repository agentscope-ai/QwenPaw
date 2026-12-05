#!/usr/bin/env node
/**
 * experiment-timing.mjs — QWEN-102 causality experiments
 *
 * E1 early-install (counterfactual): hook the assignment of
 *    window.QwenPaw.host so the REAL installHostSdk() runs immediately
 *    after hostExternals attaches the host, i.e. before any plugin bundle
 *    can render. No product code is modified; only the browser-side
 *    ordering changes. If the cold-load crash disappears, the ordering gap
 *    between the route-level plugin load and the idle-scheduled
 *    installHostSdk() is the cause.
 *
 * E2 reload-recovery: cold-load /mcp, wait for the crash, click the error
 *    boundary's "Reload" button, and record whether the page recovers.
 *    Determines the cost of the user-visible workaround.
 *
 * Usage:
 *   node experiment-timing.mjs --base-url http://127.0.0.1:7103
 *        [--runs 3] [--out-dir ./evidence-experiments]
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
    outDir: path.join(HERE, "evidence-experiments"),
    settleMs: 20000,
    only: null,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === "--base-url") out.baseUrl = argv[++i];
    else if (a === "--runs") out.runs = Number(argv[++i]);
    else if (a === "--out-dir") out.outDir = path.resolve(argv[++i]);
    else if (a === "--settle-ms") out.settleMs = Number(argv[++i]);
    else if (a === "--only") out.only = argv[++i];
    else throw new Error(`unknown argument: ${a}`);
  }
  if (!out.baseUrl) throw new Error("--base-url is required");
  out.baseUrl = out.baseUrl.replace(/\/+$/, "");
  return out;
}

function resolvePlaywrightCore() {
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
      const entry = path.join(dir, "driver", "package", "index.js");
      if (fs.existsSync(entry)) {
        return createRequire(import.meta.url)(entry);
      }
    } catch {
      /* next interpreter */
    }
  }
  throw new Error("playwright-core not found");
}

const PROBE = `(() => {
  const host = window.QwenPaw && window.QwenPaw.host;
  const root = document.getElementById("root");
  return {
    typeofUseSelectedAgent: host ? typeof host.useSelectedAgent : "no-host",
    earlyInstall: window.__earlyInstall || "not-run",
    rootChildren: root ? root.childElementCount : -1,
    bodyTextLength: (document.body && document.body.innerText || "").length,
    bodyTextHead: (document.body && document.body.innerText || "").slice(0, 200),
    url: location.href,
  };
})()`;

async function waitFor(page, fn, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      if (await page.evaluate(fn)) return true;
    } catch {
      /* page may be navigating */
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  return false;
}

function earlyInstallInitScript(baseUrl) {
  // Runs before any page script. When hostExternals assigns
  // window.QwenPaw.host, immediately run the real installHostSdk() so the
  // hooks exist before any plugin bundle renders.
  return `(() => {
    const BASE = ${JSON.stringify(baseUrl)};
    Object.defineProperty(window, "QwenPaw", {
      configurable: true,
      get() { return this.__qw; },
      set(v) {
        this.__qw = v;
        if (v && typeof v === "object" && !v.__hooked) {
          v.__hooked = true;
          let hv;
          Object.defineProperty(v, "host", {
            configurable: true,
            get() { return hv; },
            set(h) {
              hv = h;
              import(BASE + "/src/plugins/hostSdk/install.ts")
                .then((m) => {
                  m.installHostSdk();
                  window.__earlyInstall = "ok";
                })
                .catch((e) => {
                  window.__earlyInstall = "fail:" + String(e);
                });
            },
          });
        }
      },
    });
  })()`;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  fs.mkdirSync(args.outDir, { recursive: true });
  const pw = resolvePlaywrightCore();
  const browser = await pw.chromium.launch({
    headless: true,
    executablePath: pw.chromium.executablePath(),
  });
  const results = { meta: { base_url: args.baseUrl, browser_version: browser.version(), started_at: new Date().toISOString() }, early_install: [], reload_recovery: [] };
  const outFile = path.join(args.outDir, "experiments-result.json");
  // Keep the group this invocation skips, so partial re-runs stay additive.
  if (fs.existsSync(outFile)) {
    try {
      const prev = JSON.parse(fs.readFileSync(outFile, "utf8"));
      if (args.only === "recovery") results.early_install = prev.early_install || [];
      if (args.only === "early") results.reload_recovery = prev.reload_recovery || [];
    } catch {
      /* unreadable prior evidence is replaced */
    }
  }

  // ── E1: counterfactual early install ───────────────────────────────────
  if (!args.only || args.only === "early") {
  for (let i = 0; i < args.runs; i += 1) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await context.addInitScript(earlyInstallInitScript(args.baseUrl));
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push({ message: String(e.message), stack: String(e.stack).split("\n").slice(0, 3).join(" | ") }));
    const rec = { run: i + 1 };
    try {
      await page.goto(`${args.baseUrl}/mcp`, { waitUntil: "domcontentloaded", timeout: 60000 });
      rec.settled = await waitFor(
        page,
        `(() => {
          const h = window.QwenPaw && window.QwenPaw.host;
          const root = document.getElementById("root");
          return h && typeof h.useSelectedAgent === "function" && root && root.childElementCount > 0;
        })()`,
        args.settleMs,
      );
      rec.probe = await page.evaluate(PROBE);
      rec.pageerror_count = errors.length;
      rec.pageerrors = errors;
      await page.screenshot({ path: path.join(args.outDir, `early-install-${i + 1}.png`) });
    } catch (error) {
      rec.harness_error = String(error);
    }
    results.early_install.push(rec);
    await context.close();
  }
  }

  // ── E2: reload recovery after the crash ────────────────────────────────
  if (!args.only || args.only === "recovery") {
  for (let i = 0; i < 2; i += 1) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push({ t: Date.now(), message: String(e.message) }));
    const rec = { run: i + 1 };
    try {
      await page.goto(`${args.baseUrl}/mcp`, { waitUntil: "domcontentloaded", timeout: 60000 });
      rec.crashed = await waitFor(page, `document.body.innerText.includes("Something went wrong")`, args.settleMs);
      rec.errors_before_reload = errors.length;
      await page.screenshot({ path: path.join(args.outDir, `recovery-${i + 1}-crashed.png`) });
      if (!rec.crashed) {
        rec.note = "cold load did not crash in this run; nothing to reload";
        rec.probe_no_crash = await page.evaluate(PROBE);
        results.reload_recovery.push(rec);
        await context.close();
        continue;
      }
      const before = errors.length;
      await page.getByRole("button", { name: "Reload" }).click({ timeout: 10000 });
      rec.reload_clicked = true;
      // Settled recovery: host SDK installed, boundary gone, MCP heading up.
      rec.recovered = await waitFor(
        page,
        `(() => {
          const h = window.QwenPaw && window.QwenPaw.host;
          const t = document.body.innerText;
          return h && typeof h.useSelectedAgent === "function" &&
            !t.includes("Something went wrong") && t.includes("MCP");
        })()`,
        args.settleMs,
      );
      rec.errors_after_reload = errors.length - before;
      rec.probe_after_reload = await page.evaluate(PROBE);
      await page.screenshot({ path: path.join(args.outDir, `recovery-${i + 1}-after.png`) });
    } catch (error) {
      rec.harness_error = String(error);
    }
    results.reload_recovery.push(rec);
    await context.close();
  }
  }

  await browser.close();
  results.meta.finished_at = new Date().toISOString();
  fs.writeFileSync(outFile, `${JSON.stringify(results, null, 2)}\n`);
  process.stdout.write(`${JSON.stringify(results, null, 2)}\n`);
  process.stderr.write(`\n[evidence] ${outFile}\n`);
}

main().catch((error) => {
  process.stderr.write(`${String((error && error.stack) || error)}\n`);
  process.exitCode = 1;
});