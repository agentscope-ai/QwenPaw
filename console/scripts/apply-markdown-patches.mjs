import { createHash } from "node:crypto";
import {
  closeSync,
  constants,
  fstatSync,
  ftruncateSync,
  lstatSync,
  openSync,
  readFileSync,
  realpathSync,
  writeSync,
} from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HASH = /^[a-f0-9]{64}$/;
const EMPTY_HASH = sha256(Buffer.alloc(0));
const NO_NEWLINE = "\\ No newline at end of file\n";
const DEFAULT_CONSOLE = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function requireCondition(condition, message) {
  if (!condition) throw new Error(message);
}

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function utf8(bytes, label) {
  try {
    // Preserve a BOM instead of silently removing bytes from a hashed input.
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(
      bytes,
    );
  } catch {
    throw new Error(`Invalid UTF-8: ${label}`);
  }
}

function exactKeys(value, keys, label) {
  requireCondition(
    value !== null && typeof value === "object" && !Array.isArray(value),
    `Expected an object: ${label}`,
  );
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  requireCondition(
    actual.length === expected.length &&
      actual.every((key, index) => key === expected[index]),
    `Unexpected or missing fields: ${label}`,
  );
}

function portablePath(value, label) {
  requireCondition(
    typeof value === "string" &&
      /^[A-Za-z0-9@_./+-]+$/.test(value) &&
      value
        .split("/")
        .every(
          (part) =>
            part !== "" &&
            part !== "." &&
            part !== ".." &&
            !part.endsWith(".") &&
            !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part),
        ),
    `Unsafe relative path: ${label}`,
  );
  return value;
}

// Reject installed package links/junctions as well as linked target files. This
// installer supports the regular node_modules tree produced by npm ci.
function checkedPath(root, relative, allowMissing = false) {
  const parts = portablePath(relative, relative).split("/");
  let target = root;
  for (let index = 0; index < parts.length; index += 1) {
    target = join(target, parts[index]);
    let stat;
    try {
      stat = lstatSync(target);
    } catch (error) {
      if (error.code === "ENOENT" && allowMissing && index === parts.length - 1)
        return { path: target, exists: false };
      throw error;
    }
    requireCondition(
      !stat.isSymbolicLink(),
      `Linked path is unsupported: ${relative}`,
    );
    requireCondition(
      index === parts.length - 1 ? stat.isFile() : stat.isDirectory(),
      `Unexpected file type: ${relative}`,
    );
  }
  return { path: target, exists: true };
}

function readJSON(root, relative) {
  return JSON.parse(
    utf8(readFileSync(checkedPath(root, relative).path), relative),
  );
}

function validateManifest(manifest) {
  exactKeys(
    manifest,
    ["format", "packages", "patchFile", "patchSHA256", "files"],
    "manifest",
  );
  requireCondition(
    manifest.format === 1,
    "Unsupported markdown patch manifest format",
  );
  requireCondition(
    manifest.packages !== null &&
      typeof manifest.packages === "object" &&
      !Array.isArray(manifest.packages) &&
      Object.keys(manifest.packages).length > 0,
    "The manifest must declare exact package versions",
  );
  const packageNames = Object.keys(manifest.packages);
  for (const name of packageNames) {
    portablePath(name, "package name");
    requireCondition(
      /^(?:@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/.test(name) &&
        typeof manifest.packages[name] === "string" &&
        /^\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?$/.test(manifest.packages[name]),
      `Expected an exact package name/version: ${name}`,
    );
  }
  portablePath(manifest.patchFile, "patchFile");
  requireCondition(
    !manifest.patchFile.includes("/"),
    "patchFile must be a filename in patches/",
  );
  requireCondition(
    typeof manifest.patchSHA256 === "string" && HASH.test(manifest.patchSHA256),
    "Invalid patch SHA256",
  );
  requireCondition(
    Array.isArray(manifest.files) && manifest.files.length > 0,
    "No patch targets",
  );
  const seen = new Set();
  for (const file of manifest.files) {
    exactKeys(
      file,
      ["path", "beforeExists", "beforeSHA256", "afterSHA256"],
      "file record",
    );
    portablePath(file.path, "file.path");
    const packageName = packageNames.find((name) =>
      file.path.startsWith(`node_modules/${name}/`),
    );
    requireCondition(
      packageName !== undefined,
      `Target is outside declared packages: ${file.path}`,
    );
    requireCondition(
      file.path !== `node_modules/${packageName}/package.json`,
      "Package version manifests cannot be patched",
    );
    requireCondition(
      !seen.has(file.path.toLowerCase()),
      `Duplicate patch target: ${file.path}`,
    );
    seen.add(file.path.toLowerCase());
    requireCondition(
      typeof file.beforeExists === "boolean" &&
        typeof file.beforeSHA256 === "string" &&
        typeof file.afterSHA256 === "string" &&
        HASH.test(file.beforeSHA256) &&
        HASH.test(file.afterSHA256) &&
        file.beforeSHA256 !== file.afterSHA256,
      `Invalid file hashes or existence flag: ${file.path}`,
    );
    requireCondition(
      file.beforeExists || file.beforeSHA256 === EMPTY_HASH,
      `New-file before hash must describe empty bytes: ${file.path}`,
    );
  }
}

function splitLines(text) {
  const lines = text.split("\n");
  const last = lines.pop();
  const result = lines.map((line) => `${line}\n`);
  if (last !== "") result.push(last);
  return result;
}

// The reviewed patch format has only exact file headers, numeric hunk headers,
// and ordinary unified-diff records. There is no offset search or fuzzy apply.
export function parseUnifiedPatch(bytes, files) {
  const text = utf8(bytes, "patch");
  requireCondition(text.endsWith("\n"), "Patch must end with LF");
  const lines = splitLines(text);
  const patches = [];
  let cursor = 0;
  for (const file of files) {
    const oldHeader = file.beforeExists
      ? `a/console/${file.path}`
      : "/dev/null";
    requireCondition(
      lines[cursor++] === `--- ${oldHeader}\n`,
      `Wrong old-file header: ${file.path}`,
    );
    requireCondition(
      lines[cursor++] === `+++ b/console/${file.path}\n`,
      `Wrong new-file header: ${file.path}`,
    );
    const hunks = [];
    while (lines[cursor]?.startsWith("@@")) {
      const match = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@\n$/.exec(
        lines[cursor++],
      );
      requireCondition(match, `Invalid hunk header: ${file.path}`);
      const [oldStart, oldCount, newStart, newCount] = [
        match[1],
        match[2] ?? "1",
        match[3],
        match[4] ?? "1",
      ].map(Number);
      requireCondition(
        [
          oldStart,
          oldCount,
          newStart,
          newCount,
          oldStart + oldCount,
          newStart + newCount,
        ].every(Number.isSafeInteger) &&
          (oldCount === 0 || oldStart > 0) &&
          (newCount === 0 || newStart > 0) &&
          oldCount + newCount > 0,
        `Invalid hunk range: ${file.path}`,
      );
      const records = [];
      let oldUsed = 0;
      let newUsed = 0;
      while (oldUsed < oldCount || newUsed < newCount) {
        const line = lines[cursor++];
        requireCondition(
          line && [" ", "+", "-"].includes(line[0]),
          `Invalid or truncated hunk: ${file.path}`,
        );
        const kind = line[0];
        let content = line.slice(1);
        if (lines[cursor] === NO_NEWLINE) {
          content = content.slice(0, -1);
          cursor += 1;
        }
        if (kind !== "+") oldUsed += 1;
        if (kind !== "-") newUsed += 1;
        requireCondition(
          oldUsed <= oldCount && newUsed <= newCount,
          `Hunk count overflow: ${file.path}`,
        );
        records.push({ kind, content });
      }
      hunks.push({ oldStart, oldCount, newStart, newCount, records });
    }
    requireCondition(hunks.length > 0, `No hunks for target: ${file.path}`);
    patches.push({ path: file.path, hunks });
  }
  requireCondition(
    cursor === lines.length,
    "Unexpected trailing patch content or duplicate file",
  );
  return patches;
}

export function reconstructFile(bytes, patch, reverse = false) {
  const source = splitLines(utf8(bytes, patch.path));
  const output = [];
  let consumed = 0;
  for (const hunk of patch.hunks) {
    const sourceStart = reverse ? hunk.newStart : hunk.oldStart;
    const sourceCount = reverse ? hunk.newCount : hunk.oldCount;
    const targetStart = reverse ? hunk.oldStart : hunk.newStart;
    const targetCount = reverse ? hunk.oldCount : hunk.newCount;
    const sourceIndex = sourceCount === 0 ? sourceStart : sourceStart - 1;
    const targetIndex = targetCount === 0 ? targetStart : targetStart - 1;
    requireCondition(
      sourceIndex >= consumed && sourceIndex <= source.length,
      `Hunk offset out of range: ${patch.path}`,
    );
    output.push(...source.slice(consumed, sourceIndex));
    consumed = sourceIndex;
    requireCondition(
      output.length === targetIndex,
      `New hunk offset mismatch: ${patch.path}`,
    );
    for (const record of hunk.records) {
      const kind =
        reverse && record.kind !== " "
          ? record.kind === "+"
            ? "-"
            : "+"
          : record.kind;
      if (kind !== "+") {
        requireCondition(
          source[consumed] === record.content,
          `Hunk context mismatch: ${patch.path}`,
        );
        consumed += 1;
      }
      if (kind !== "-") output.push(record.content);
    }
  }
  output.push(...source.slice(consumed));
  requireCondition(
    output.every(
      (line, index) => index === output.length - 1 || line.endsWith("\n"),
    ),
    `Non-final unterminated line: ${patch.path}`,
  );
  return Buffer.from(output.join(""), "utf8");
}

/**
 * Validate all versions, bytes and reconstructed outputs before the first write.
 * Existing before/after states may be mixed; any other state is rejected.
 * Writes are not a multi-file transaction. An I/O failure can leave incomplete
 * bytes; reruns accept intact before/after states, while unknown bytes require
 * restoring the installation (for example, npm ci).
 * Run this after npm installation, without another installer changing the tree.
 */
export function applyMarkdownPatches({
  consoleDir = DEFAULT_CONSOLE,
  check = false,
} = {}) {
  const root = realpathSync(consoleDir);
  const manifest = readJSON(root, "patches/markdown-v4.json");
  validateManifest(manifest);
  const patchBytes = readFileSync(
    checkedPath(root, `patches/${manifest.patchFile}`).path,
  );
  requireCondition(
    sha256(patchBytes) === manifest.patchSHA256,
    "Patch SHA256 mismatch",
  );
  const patches = parseUnifiedPatch(patchBytes, manifest.files);
  for (const [name, version] of Object.entries(manifest.packages)) {
    const installed = readJSON(root, `node_modules/${name}/package.json`);
    requireCondition(
      installed.name === name && installed.version === version,
      `Package version mismatch: expected ${name}@${version}`,
    );
  }
  const plans = manifest.files.map((file, index) => {
    const target = checkedPath(root, file.path, !file.beforeExists);
    const current = target.exists ? readFileSync(target.path) : Buffer.alloc(0);
    const currentHash = sha256(current);
    const applied = target.exists && currentHash === file.afterSHA256;
    requireCondition(
      applied ||
        (target.exists === file.beforeExists &&
          currentHash === file.beforeSHA256),
      `Unknown installed file state: ${file.path}`,
    );
    const before = applied
      ? reconstructFile(current, patches[index], true)
      : current;
    requireCondition(
      sha256(before) === file.beforeSHA256,
      `Reconstructed before SHA256 mismatch: ${file.path}`,
    );
    const after = reconstructFile(before, patches[index]);
    requireCondition(
      sha256(after) === file.afterSHA256,
      `Reconstructed after SHA256 mismatch: ${file.path}`,
    );
    if (applied)
      requireCondition(
        after.equals(current),
        `Patch round-trip mismatch: ${file.path}`,
      );
    return { file, target, current, after, applied };
  });
  const pending = plans.filter((plan) => !plan.applied);
  requireCondition(
    !check || pending.length === 0,
    `Markdown patches are not applied to ${pending.length} file(s); run npm run postinstall`,
  );
  // Recheck every snapshot before writing anything, including existing after files.
  for (const plan of plans) {
    const target = checkedPath(root, plan.file.path, !plan.file.beforeExists);
    requireCondition(
      target.exists === plan.target.exists &&
        (!target.exists || readFileSync(target.path).equals(plan.current)),
      `File changed during patch validation: ${plan.file.path}`,
    );
  }
  for (const plan of pending) {
    checkedPath(root, plan.file.path, !plan.file.beforeExists);
    const flags =
      constants.O_RDWR |
      (constants.O_NOFOLLOW ?? 0) |
      (plan.target.exists ? 0 : constants.O_CREAT | constants.O_EXCL);
    const descriptor = openSync(plan.target.path, flags, 0o666);
    try {
      requireCondition(
        fstatSync(descriptor).isFile(),
        `Target is not a regular file: ${plan.file.path}`,
      );
      requireCondition(
        readFileSync(descriptor).equals(plan.current),
        `File changed before patch write: ${plan.file.path}`,
      );
      let written = 0;
      while (written < plan.after.length) {
        const count = writeSync(
          descriptor,
          plan.after,
          written,
          plan.after.length - written,
          written,
        );
        requireCondition(
          count > 0,
          `Incomplete patch write: ${plan.file.path}`,
        );
        written += count;
      }
      ftruncateSync(descriptor, plan.after.length);
    } finally {
      closeSync(descriptor);
    }
  }
  for (const plan of plans) {
    requireCondition(
      sha256(readFileSync(checkedPath(root, plan.file.path).path)) ===
        plan.file.afterSHA256,
      `Installed after SHA256 mismatch: ${plan.file.path}`,
    );
  }
  return {
    checked: plans.length,
    applied: pending.length,
    alreadyApplied: plans.length - pending.length,
    check,
  };
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  try {
    const args = process.argv.slice(2);
    requireCondition(
      args.length === 0 || (args.length === 1 && args[0] === "--check"),
      "Usage: node scripts/apply-markdown-patches.mjs [--check]",
    );
    const result = applyMarkdownPatches({ check: args[0] === "--check" });
    console.log(
      `[markdown-v4] verified ${result.checked} files; applied ${result.applied}; already applied ${result.alreadyApplied}`,
    );
  } catch (error) {
    console.error(`[markdown-v4] ${error.message}`);
    process.exitCode = 1;
  }
}
