import { execFileSync, spawnSync } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

const script = join(import.meta.dirname, "verify-ui-icons.mjs");
const legacy = `import type { Icon } from "@ant-design/icons";
export const load = () => import("@ant-design/icons");`;
let directory: string;

function git(...args: string[]) {
  return execFileSync(
    "git",
    [
      "-c",
      "user.name=Console Test",
      "-c",
      "user.email=console@example.test",
      "-c",
      "commit.gpgsign=false",
      "-c",
      `core.hooksPath=${join(directory, "no-hooks")}`,
      ...args,
    ],
    { cwd: directory, encoding: "utf8" },
  ).trim();
}

function write(path: string, text: string) {
  const file = join(directory, path);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, text);
}

function commit(message: string) {
  git("add", "--all");
  git("commit", "--quiet", "-m", message);
}

function run(...refs: string[]) {
  return spawnSync(process.execPath, [script, ...refs], {
    cwd: join(directory, "console"),
    encoding: "utf8",
  });
}

beforeEach(() => {
  directory = mkdtempSync(join(tmpdir(), "qwenpaw-ui-icons-"));
  git("init", "--quiet", "--initial-branch=main");
  write("console/src/plugins/host.ts", legacy);
  write("console/src/old panel.tsx", 'import { Old } from "react-icons/fi";');
  write("console/src/promoted.test.ts", 'import "react-icons";');
  commit("Baseline with legacy references");
});

afterEach(() => rmSync(directory, { recursive: true, force: true }));

describe("incremental Console UI icon gate", () => {
  it("allows Lucide, legacy reformatting, exact renames, tests, and other apps", () => {
    write(
      "console/src/plugins/host.ts",
      `import type {
        Icon as LegacyIcon,
      } from '@ant-design/icons';
      export const load = () => import('@ant-design/icons');
      export const IconLabel = 'plugin icon';`,
    );
    renameSync(
      join(directory, "console/src/old panel.tsx"),
      join(directory, "console/src/moved panel.tsx"),
    );
    write("console/src/ui.tsx", 'import { Settings } from "lucide-react";');
    write("console/src/ui.test.tsx", 'import "react-icons";');
    write("console/src/test/setup.ts", 'import "react-icons";');
    write("console/src/pages/Chat/tests/helper.ts", 'import "react-icons";');
    write("website/src/ui.tsx", 'import "react-icons";');
    commit("Allowed changes");

    const result = run("HEAD^1");
    expect(result.stderr).toBe("");
    expect(result.status).toBe(0);
  });

  it.each([
    ["declaration", 'import type { Icon } from "@ant-design/icons";'],
    ["specifier", 'import { type Icon } from "@ant-design/icons";'],
  ])("allows an existing %s import to become type-only", (_kind, typeOnly) => {
    const path = "console/src/icons.ts";
    write(path, 'import { Icon } from "@ant-design/icons";');
    commit("Add an existing runtime icon import");

    write(path, typeOnly);
    commit("Make the existing icon import type-only");

    const result = run("HEAD^1");
    expect(result.stderr).toBe("");
    expect(result.status).toBe(0);
  });

  it.each([
    ["declaration", 'import type { Icon } from "@ant-design/icons";'],
    ["specifier", 'import { type Icon } from "@ant-design/icons";'],
  ])("rejects a %s type-only import promoted to runtime", (_kind, typeOnly) => {
    const path = "console/src/icons.ts";
    write(path, typeOnly);
    commit("Add an existing type-only icon import");

    write(path, 'import { Icon } from "@ant-design/icons";');
    commit("Promote the icon import to runtime");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain(`${path}:1:`);
    expect(result.stderr).toContain("New reference to @ant-design/icons");
  });

  it("rejects new bindings and each supported prohibited package reference", () => {
    write(
      "console/src/plugins/host.ts",
      legacy.replace("{ Icon }", "{ Icon, OtherIcon }") +
        '\nexport const secondLoad = () => import("@ant-design/icons");',
    );
    write(
      "console/src/icons.ts",
      [
        'import { Star } from "react-icons/fi";',
        'export { Camera } from "@heroicons/react/20/solid";',
        'export * from "@tabler/icons-react";',
        "const extra = import(`@phosphor-icons/react`);",
        'const legacy = require("@agentscope-ai/icons");',
        'type IconMap = typeof import("@mui/icons-material");',
        'import ImportEquals = require("@radix-ui/react-icons");',
      ].join("\n"),
    );
    commit("Prohibited references");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(result.stderr).toMatch(/console\/src\/plugins\/host\.ts:1:\d+: New/);
    expect(result.stderr).toMatch(/console\/src\/plugins\/host\.ts:3:\d+: New/);
    expect(result.stderr).not.toContain("console/src/plugins/host.ts:2:");
    const packages = [
      "react-icons/fi",
      "@heroicons/react/20/solid",
      "@tabler/icons-react",
      "@phosphor-icons/react",
      "@agentscope-ai/icons",
      "@mui/icons-material",
      "@radix-ui/react-icons",
    ];
    for (const [index, packageName] of packages.entries()) {
      expect(result.stderr).toContain(
        `New reference to ${packageName}; use lucide-react`,
      );
      expect(result.stderr).toContain(`console/src/icons.ts:${index + 1}:`);
    }
  });

  it("checks public namespace export names but ignores local import aliases", () => {
    const path = "console/src/plugins/namespace.ts";
    write(
      path,
      'import * as OldLocal from "@ant-design/icons";\n' +
        'export * as OldPublic from "@ant-design/icons";',
    );
    commit("Add legacy namespaces");

    write(
      path,
      'import * as NewLocal from "@ant-design/icons";\n' +
        'export * as NewPublic from "@ant-design/icons";',
    );
    commit("Rename the local and public namespaces");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain(`${path}:2:`);
    expect(result.stderr).not.toContain(`${path}:1:`);
  });

  it("checks production modules in nested test and tests directories", () => {
    write(
      "console/src/App.ts",
      'import "./pages/Settings/test/panel";\n' +
        'import "./pages/Settings/tests/panel";',
    );
    write("console/src/pages/Settings/test/panel.ts", 'import "react-icons";');
    write("console/src/pages/Settings/tests/panel.ts", 'import "react-icons";');
    commit("Add production panels");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain(
      "console/src/pages/Settings/test/panel.ts:1:",
    );
    expect(result.stderr).toContain(
      "console/src/pages/Settings/tests/panel.ts:1:",
    );
  });

  it("allows an unchanged legacy module to replace its barrel", () => {
    write("console/src/plugins/index.ts", 'export * from "./host";');
    commit("Add barrel for the legacy module");

    renameSync(
      join(directory, "console/src/plugins/host.ts"),
      join(directory, "console/src/plugins/index.ts"),
    );
    commit("Replace the barrel with the legacy module");

    const result = run("HEAD^1");
    expect(result.stderr).toBe("");
    expect(result.status).toBe(0);
  });

  it("does not reuse a deleted legacy module as the baseline for two copies", () => {
    const original = "console/src/plugins/host.ts";
    const first = "console/src/plugins/first.ts";
    const second = "console/src/plugins/second.ts";
    write(first, 'export * from "./host";');
    write(second, 'export const label = "second";');
    commit("Add two tracked destinations");

    renameSync(join(directory, original), join(directory, first));
    write(second, legacy);
    commit("Move the legacy module and add a second copy");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(
      result.stderr.match(/New reference to @ant-design\/icons/g),
    ).toHaveLength(2);
  });

  it.each([false, true])(
    "checks a move that keeps a forwarding module (extra copy: %s)",
    (extraCopy) => {
      const original = "console/src/plugins/host.ts";
      const moved = "console/src/plugins/component.ts";
      renameSync(join(directory, original), join(directory, moved));
      write(original, 'export * from "./component";');
      if (extraCopy) write("console/src/plugins/duplicate.ts", legacy);
      commit("Move the legacy module and keep its entry point");

      const result = run("HEAD^1");
      expect(result.status).toBe(extraCopy ? 1 : 0);
      const violations = result.stderr.match(
        /New reference to @ant-design\/icons/g,
      );
      expect(violations ?? []).toHaveLength(extraCopy ? 2 : 0);
    },
  );

  it("rejects an exact copy when the modified source still uses the legacy package", () => {
    const copy = "console/src/plugins/component.ts";
    write(copy, legacy);
    write(
      "console/src/plugins/host.ts",
      `${legacy}\nexport const label = true;`,
    );
    commit("Copy the legacy module and modify its original");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain(`${copy}:1:`);
    expect(result.stderr).toContain(`${copy}:2:`);
  });

  it("does not grandfather a legacy reference moved from tests into production", () => {
    renameSync(
      join(directory, "console/src/promoted.test.ts"),
      join(directory, "console/src/promoted.ts"),
    );
    commit("Promote test fixture into production");

    const result = run("HEAD^1", "HEAD");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("console/src/promoted.ts:1:");
  });

  it("checks the merge result against its first parent, not the fork point", () => {
    git("switch", "--quiet", "-c", "proposed");
    write("console/src/proposed.ts", 'import "react-icons";');
    commit("Add prohibited icon to proposed change");

    git("switch", "--quiet", "main");
    write("console/src/base-only.ts", 'import "react-icons";');
    commit("Advance the target branch separately");
    git("merge", "--quiet", "--no-ff", "--no-edit", "proposed");

    const result = run("HEAD^1");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("console/src/proposed.ts:1:");
    expect(result.stderr).not.toContain("console/src/base-only.ts");
  });

  it("fails closed when the baseline is missing", () => {
    const result = run("missing-baseline", "HEAD");
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("Console icon policy could not run");
  });
});
