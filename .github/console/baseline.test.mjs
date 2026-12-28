import assert from "node:assert/strict";
import { test } from "node:test";
import { classify, documentsOnly, resolveBase, verdict } from "./baseline.mjs";
test("use the merge base for PRs and the previous revision for pushes", () => {
  const head = "a".repeat(40),
    target = "b".repeat(40),
    base = "c".repeat(40);
  const git = (cmd, ...args) =>
    cmd === "merge-base"
      ? base
      : args[0] === "HEAD"
      ? head
      : args.at(-1).slice(0, 40);
  assert.equal(resolveBase("pull_request", target, head, git), base);
  assert.equal(resolveBase("push", target, head, git), target);
  assert.throws(() => resolveBase("push", head, head, git));
  assert.throws(() => resolveBase("push", "0".repeat(40), head, git));
  assert.throws(() => resolveBase("pull_request", target, base, git));
});
test("surface rule replacements and removed coverage without blocking ordinary tests", () => {
  const f = "console/src/x.test.tsx";
  for (const path of [
    "console/scripts/design-system/rules.mjs",
    ".github/console/verify.mjs",
    ".github/workflows/frontend-tests.yml",
    "console/vite.config.ts",
  ])
    assert.deepEqual(classify(path, "M"), ["guard-or-baseline"]);
  assert.deepEqual(classify(f, "D"), ["removed-test-or-assertion"]);
  assert.deepEqual(
    classify(f, "M", '-  expect(ok).toBe(true)\n+it.fails("x",fn)'),
    ["removed-test-or-assertion", "test-exemption"],
  );
  assert.deepEqual(classify(f, "A", '+it("checks the skip message",fn)'), []);
  assert.deepEqual(classify(f, "M", "+// @ts-ignore"), ["suppression"]);
});

const ok = {
  baseline: "success",
  deps: "success",
  previous: "success",
  candidate: "success",
  types: "success",
  browser: "success",
  matrix: "success",
  cards: "success",
  existing: "success",
  coverage: "replayed",
  probes: "target",
  design: "0",
  copy: "0",
};
test("incomplete or failed P0 evidence never clears, even with green candidate checks", () => {
  assert.deepEqual(verdict(ok, []), { P0: [], P1: [], P2: [] });
  for (const key of [
    "baseline",
    "deps",
    "previous",
    "candidate",
    "types",
    "browser",
    "matrix",
    "coverage",
    "probes",
    "design",
    "copy",
  ])
    for (const value of [
      undefined,
      "",
      "failure",
      "skipped",
      "cancelled",
      "bootstrap",
    ])
      assert.ok(verdict({ ...ok, [key]: value }, []).P0.length, key);
});
test("keep component regression and human review findings distinct", () => {
  assert.deepEqual(
    verdict(
      {
        ...ok,
        cards: "failure",
        existing: "failure",
        design: "2",
        copy: "3",
      },
      ["contract"],
    ),
    {
      P0: [],
      P1: ["cards", "existing"],
      P2: ["contract-review", "design-review", "copy-review"],
    },
  );
  assert.deepEqual(verdict({ ...ok, copy: "-1" }, []).P0, ["copy-missing"]);
});
test("guard edits, test bypasses and suppressions require a separate decision", () => {
  for (const [path, status, patch] of [
    [".github/console/baseline.mjs", "D"],
    ["console/scripts/design-system/matrix.cjs", "M"],
    [".github/workflows/frontend-tests.yml", "M"],
    [".github/CODEOWNERS", "D"],
    ["console/package-lock.json", "M"],
    ["console/src/test/setup.ts", "M"],
    ["console/src/__tests__/a.ts", "M", "+suite.skip('case', fn)"],
    ["console/src/x.test.ts", "M", "+fit('case', fn)"],
    ["console/src/x.spec.ts", "D"],
    ["console/src/ok.ts", "M", "+// @ts-expect-error"],
    ["console/src/a.test.ts", "M", "-  expect(x).toBeTruthy()"],
  ])
    assert.deepEqual(
      verdict(ok, classify(path, status, patch)).P0,
      ["maintainer-review"],
      path,
    );
  assert.deepEqual(
    verdict(ok, classify("console/src/Page.tsx", "M", "+const x=1")).P0,
    [],
  );
});

test("missing P1 evidence must not appear as an ordinary finding", () => {
  assert.deepEqual(verdict({ ...ok, cards: "skipped" }, []).P0, [
    "cards-missing",
  ]);
  assert.deepEqual(verdict({ ...ok, existing: "cancelled" }, []).P0, [
    "existing-missing",
  ]);
  assert.deepEqual(verdict({ ...ok, copy: 0 }, []).P0, ["copy-missing"]);
});

test("limit the docs trial to Console Markdown with no other changes", () => {
  const docs = [
    "AGENTS.md",
    "design.md",
    ".github/console/checks.md",
    ".agents/skills/console-uiux/references/rendered-validation.md",
  ];
  assert.ok(documentsOnly(docs));
  assert.equal(documentsOnly([]), false);
  for (const other of [
    "console/src/Page.tsx",
    ".github/console/baseline.mjs",
    "plugins/protocol/mcp/frontend/index.ts",
    ".github/workflows/frontend-tests.yml",
    "README.md",
    "design.md.js",
    ".github/console-other/guide.md",
  ])
    assert.equal(documentsOnly([other, ...docs]), false, other);
});

test("only an explicit docs plan can omit all runtime steps together", () => {
  const docs = {
    ...ok,
    types: "skipped",
    browser: "skipped",
    matrix: "skipped",
    cards: "skipped",
    existing: "skipped",
    probes: "",
  };
  assert.deepEqual(verdict(docs, ["contract"], "docs"), {
    P0: [],
    P1: [],
    P2: ["contract-review"],
  });
  assert.ok(verdict({ ...docs, scope: "docs" }, ["contract"]).P0.length);
  for (const key of [
    "previous",
    "types",
    "browser",
    "cards",
    "matrix",
    "existing",
    "design",
    "copy",
    "coverage",
  ])
    for (const value of [undefined, "failure", "cancelled"])
      assert.ok(verdict({ ...docs, [key]: value }, [], "docs").P0.length, key);
  assert.ok(verdict({ ...docs, probes: "bootstrap" }, [], "docs").P0.length);
  assert.ok(verdict(docs, ["guard-or-baseline"], "docs").P0.length);
});
