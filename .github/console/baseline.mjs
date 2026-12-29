// Dependency-free so CI can run the version from the target commit.
import { execFileSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import { appendFileSync } from "node:fs";
import assert from "node:assert/strict";
const git = (...args) =>
  execFileSync("git", args, {
    encoding: "utf8",
    maxBuffer: 32 * 1024 * 1024,
  }).trimEnd();
export function resolveBase(event, target, head, run = git) {
  assert(["pull_request", "push"].includes(event), "unsupported event");
  for (const id of [target, head])
    assert(
      /^[a-f0-9]{40}$/.test(id) && !/^0+$/.test(id),
      "missing event revision",
    );
  assert.equal(run("rev-parse", "HEAD"), head, "candidate is not event head");
  const base =
    event === "pull_request" ? run("merge-base", target, head) : target;
  assert.equal(
    run("rev-parse", "--verify", "--end-of-options", base + "^{commit}"),
    base,
  );
  assert.notEqual(base, head, "candidate cannot be its own baseline");
  return base;
}
export function classify(path, status, patch = "") {
  const flags = [];
  if (
    /^(?:\.github\/(?:CODEOWNERS|workflows\/pr-spam-gate\.yml)|CODEOWNERS|docs\/CODEOWNERS|\.nvmrc|(?:console\/)?\.(?:npmrc|gitattributes|gitignore)|console\/(?:scripts\/design-system|src\/test\/setup\.[cm]?[jt]s|.*(?:setupTests|testSetup|setupTestsAfterEnv)\.[cm]?[jt]s))$/i.test(
      path,
    )
  )
    flags.push("guard-or-baseline");
  if (
    /^(\.github\/workflows\/frontend-tests\.yml|\.github\/console\/.*\.mjs|console\/(scripts\/design-system\/.*|.*(?:budget|ratchet).*|package(?:-lock)?\.json|(?:vite|vitest|eslint|tsconfig)[^/]*))$/i.test(
      path,
    )
  )
    flags.push("guard-or-baseline");
  if (
    /^(design\.md|AGENTS\.md|\.agents\/skills\/console-uiux\/|\.github\/console\/.*\.md)/.test(
      path,
    )
  )
    flags.push("contract");
  if (/(?:\.(test|spec)\.|\/__tests__\/).+/.test(path)) {
    if (
      status === "D" ||
      /^-\s*(?:await\s+)?(?:expect\s*\(|assert\.|(?:test|it|describe)\s*\()/m.test(
        patch,
      )
    )
      flags.push("removed-test-or-assertion");
    if (
      /^\+.*\b(?:(?:it|test|describe|suite)\s*\.\s*(?:skip|only|fails|todo|skipIf|runIf)\b|(?:xit|xtest|xdescribe|fit|fdescribe)\s*\()/m.test(
        patch,
      )
    )
      flags.push("test-exemption");
  }
  if (
    /^\+.*(?:eslint-disable|stylelint-disable|@ts-(ignore|nocheck|expect-error)|istanbul ignore|v8 ignore)/m.test(
      patch,
    )
  )
    flags.push("suppression");
  return flags;
}
const staticChecks = ["baseline", "deps", "previous", "candidate"];
const runtimeChecks = ["types", "browser", "matrix"];
export const stages = {
  P0: [...staticChecks, ...runtimeChecks],
  P1: ["cards", "existing"],
};
export function documentsOnly(paths) {
  return (
    paths.length > 0 &&
    paths.every((path) =>
      /^(?:AGENTS|design|(?:\.github\/console|\.agents\/skills\/console-uiux)\/.+)\.md$/.test(
        path,
      ),
    )
  );
}

// Both jobs decide independently. Inspect both sides of renames and all
// paths, including plugin sources outside the protection scan.
function trialScope(base, head, target) {
  const paths = git("diff", "--no-renames", "--name-only", "-z", base, head)
    .split("\0")
    .filter(Boolean);
  if (!documentsOnly(paths)) return "full";
  const required = [
    ".github/console/baseline.mjs",
    ".github/console/verify.mjs",
    "console/scripts/design-system/layout.cjs",
    "console/scripts/design-system/matrix.cjs",
  ];
  const trusted = git(
    "ls-tree",
    "-r",
    "--name-only",
    target,
    "--",
    ...required,
  );
  return trusted.split("\n").length === required.length ? "docs" : "full";
}

export function verdict(results, flags, scope = "full") {
  const skipRuntime =
    scope === "docs" &&
    !results.probes &&
    [...runtimeChecks, ...stages.P1].every(
      (name) => results[name] === "skipped",
    );
  const applicable = skipRuntime ? { P0: staticChecks, P1: [] } : stages;
  const gaps = Object.fromEntries(
    Object.entries(applicable).map(([tier, names]) => [
      tier,
      names.filter((name) => results[name] !== "success"),
    ]),
  );
  for (const name of applicable.P1) {
    if (!["success", "failure"].includes(results[name]))
      gaps.P0.push(name + "-missing");
  }
  if (results.coverage !== "replayed") gaps.P0.push("trusted-replay");
  if (!skipRuntime && results.probes !== "target")
    gaps.P0.push("trusted-probes");
  if (flags.some((x) => x !== "contract")) gaps.P0.push("maintainer-review");
  if (flags.includes("contract")) gaps.P2 = ["contract-review"];
  else gaps.P2 = [];
  for (const key of ["design", "copy"]) {
    if (
      typeof results[key] !== "string" ||
      !/^(0|[1-9]\d*)$/.test(results[key])
    )
      gaps.P0.push(key + "-missing");
    else if (results[key] !== "0") gaps.P2.push(key + "-review");
  }
  return gaps;
}
function main() {
  const [event, target, head, expected] = process.argv.slice(2);
  const base = resolveBase(event, target, head);
  assert.equal(expected, base, "unexpected baseline override");
  const scope = trialScope(base, head, target);
  if (process.argv[6] !== "--verdict" && process.env.GITHUB_OUTPUT)
    appendFileSync(process.env.GITHUB_OUTPUT, `scope=${scope}\n`);
  const changes = git(
    "diff",
    "--no-renames",
    "--name-status",
    "-z",
    base,
    head,
    "--",
    "console",
    ".github/console",
    ".github/workflows/frontend-tests.yml",
    ".github/workflows/pr-spam-gate.yml",
    ".github/CODEOWNERS",
    "CODEOWNERS",
    "docs/CODEOWNERS",
    ".nvmrc",
    ".npmrc",
    ".gitignore",
    ".gitattributes",
    "design.md",
    "AGENTS.md",
    ".agents/skills/console-uiux",
  ).split("\0");
  const all = new Set();
  let count = 0;
  for (let i = 0; i + 1 < changes.length; i += 2) {
    const [status, path] = changes.slice(i, i + 2);
    const patch = /\.(?:[cm]?[jt]sx?|css|less)$/.test(path)
      ? git(
          "diff",
          "--no-ext-diff",
          "--no-textconv",
          "--unified=0",
          base,
          head,
          "--",
          path,
        )
      : "";
    const flags = classify(path, status, patch);
    for (const flag of flags) all.add(flag);
    if (flags.length) {
      // No source lines or user-controlled workflow commands in diagnostics.
      console.log("REVIEW", flags.join(","), JSON.stringify(path));
      count++;
    }
  }
  console.log("baseline", base, "candidate", head, "review paths", count);
  if (process.argv[6] === "--verdict") {
    const results = JSON.parse(process.env.TRIAL_RESULTS);
    const gaps = verdict(results, [...all], scope);
    const lines = [
      "### Console design decision (advisory)",
      `Target ${target} · base ${base} · candidate ${head} · scope ${scope}`,
    ];
    for (const [tier, items] of Object.entries(gaps)) {
      lines.push(
        `- ${tier} · ${
          items.length
            ? items.join(", ")
            : tier === "P2"
            ? "manual review remains"
            : "clear"
        }`,
      );
    }
    lines.push(`- Protection flags · ${[...all].join(", ") || "none"}`);
    const result = gaps.P0.length
      ? "HOLD"
      : gaps.P1.length || gaps.P2.length
      ? "REVIEW"
      : "AUTOMATED CHECKS CLEAR";
    lines.push(`**${result}**`);
    console.log(lines.join("\n"));
    if (process.env.GITHUB_STEP_SUMMARY)
      appendFileSync(process.env.GITHUB_STEP_SUMMARY, lines.join("\n") + "\n");
    if (process.env.GITHUB_OUTPUT)
      appendFileSync(process.env.GITHUB_OUTPUT, "decision=" + result + "\n");
    if (gaps.P0.length) process.exitCode = 1;
    if (gaps.P1.length || gaps.P2.length)
      console.log("::warning::Review outstanding Console design findings.");
  }
  if (count)
    console.log(
      "::warning::Design guard, contract or test delta requires maintainer review. See the baseline log.",
    );
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  main();
