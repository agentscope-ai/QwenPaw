// Run every fast check against one explicit comparison base.
import { execFileSync, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const cwd = fileURLToPath(new URL("../../console/", import.meta.url));
if (!process.env.DS_BASE) throw Error("Set DS_BASE before running checks.");
const base = execFileSync(
  "git",
  [
    "rev-parse",
    "--verify",
    "--end-of-options",
    process.env.DS_BASE + "^{commit}",
  ],
  { cwd, encoding: "utf8" },
).trim();
const run = (...args) => {
  const result = spawnSync(process.execPath, args, {
    cwd,
    env: { ...process.env, DS_BASE: base },
    stdio: "inherit",
  });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status ?? 1);
};
run(
  "--test",
  "scripts/design-system/rules.node.mjs",
  "../.github/console/copy-check.test.mjs",
  "../.github/console/baseline.test.mjs",
);
run("scripts/design-system/check.mjs");
run("../.github/console/copy-check.mjs");
