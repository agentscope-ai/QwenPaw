import { execFileSync } from "node:child_process";
import {
  appendFileSync,
  closeSync,
  constants,
  fstatSync,
  lstatSync,
  openSync,
  readFileSync,
} from "node:fs";
import { fileURLToPath } from "node:url";
import { inspect, added, reviewSummary } from "./rules.mjs";

process.chdir(fileURLToPath(new URL("../../", import.meta.url)));
const git = (...args) =>
  execFileSync("git", args, { encoding: "utf8", maxBuffer: 32 * 1024 * 1024 });
const files = (...args) =>
  git(...args)
    .split("\0")
    .filter(Boolean);
// Check and read the same handle, even if a source file changes during the scan.
function readSource(file) {
  let fd;
  try {
    fd = openSync(
      file,
      constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK,
    );
  } catch (error) {
    // O_NOFOLLOW rejects a symlink before we can inspect its descriptor.
    if (error.code === "ELOOP") return null;
    throw error;
  }
  try {
    const entry = lstatSync(file);
    if (!entry.isFile()) return null;
    const opened = fstatSync(fd);
    if (
      !opened.isFile() ||
      opened.dev !== entry.dev ||
      opened.ino !== entry.ino
    )
      throw Error("Source changed during inspection");
    return readFileSync(fd, "utf8");
  } finally {
    closeSync(fd);
  }
}

const base = git(
  "rev-parse",
  "--verify",
  "--end-of-options",
  (process.env.DS_BASE || "HEAD") + "^{commit}",
).trim();
const prior = new Set(
  files("ls-tree", "-r", "-z", "--name-only", base, "--", "src"),
);
const paths = new Set([
  ...files(
    "diff",
    "--relative",
    "--no-renames",
    "--diff-filter=ACMT",
    "--name-only",
    "-z",
    base,
    "--",
    "src",
  ),
  ...files("ls-files", "--others", "--exclude-standard", "-z", "--", "src"),
]);
let checked = 0,
  inherited = 0,
  errors = 0,
  reviews = 0;
const groups = new Map(),
  details = [];
const all = process.argv.includes("--all");
let matchedFallbacks = 0;
for (const file of [...paths].sort()) {
  if (
    !/\.(?:[jt]sx?|css|less)$/.test(file) ||
    /\.(test|spec)\.|\/__tests__\//.test(file)
  )
    continue;
  try {
    const source = readSource(file);
    if (source === null) continue;
    checked++;
    const before = prior.has(file)
      ? await inspect(file, git("show", base + ":./" + file))
      : [];
    const after = await inspect(file, source);
    const delta = added(before, after);
    inherited += after.length - delta.length;
    for (const item of delta) {
      const kind = item.key.split(" ")[0];
      if (item.level === "error") errors++;
      else if (item.matchedFallback) matchedFallbacks++;
      else {
        reviews++;
        details.push({ file, ...item });
      }
      groups.set(kind, 1 + (groups.get(kind) || 0));
      if (item.level === "error" || all)
        console.log(
          item.matchedFallback ? "matched-fallback" : item.level,
          file + ":" + item.line,
          item.key,
        );
    }
  } catch (e) {
    console.error(file, e.message);
    errors++;
  }
}
if (details.length && !all) {
  console.table(reviewSummary(details));
  console.log("All occurrences: npm run check:design -- --all (same DS_BASE)");
}
console.log({
  base,
  checked,
  inherited,
  errors,
  reviews,
  matchedFallbacks,
  groups: Object.fromEntries(groups),
});
if (process.env.DS_REPORT)
  appendFileSync(process.env.DS_REPORT, `design=${reviews}\n`);
if (errors) process.exitCode = 1;
