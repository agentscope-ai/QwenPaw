import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  utimesSync,
  writeFileSync,
} from "node:fs";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import test from "node:test";
import {
  applyMarkdownPatches,
  parseUnifiedPatch,
  reconstructFile,
} from "./apply-markdown-patches.mjs";

const packages = {
  marked: "15.0.12",
  "@ant-design/x-markdown": "2.9.0",
  "antd-style": "3.7.1",
  "@agentscope-ai/design": "1.0.29",
};
const specs = [
  {
    path: "node_modules/marked/lib/marked.esm.js",
    before: "keep\nold\nremove\nkeep2\nmiddle\nlast\n",
    after: "keep\nnew\nkeep2\nmiddle\nlast!\n",
    hunks:
      "@@ -1,4 +1,3 @@\n keep\n-old\n+new\n-remove\n keep2\n@@ -6 +5 @@\n-last\n+last!\n",
  },
  {
    path: "node_modules/@ant-design/x-markdown/es/core/helper.js",
    before: null,
    after: "export const text = '中文';\n",
    hunks: "@@ -0,0 +1 @@\n+export const text = '中文';\n",
  },
  {
    path: "node_modules/antd-style/es/style.js",
    before: "const x = 0;\r\n",
    after: "const x = 1;\r\n",
    hunks: "@@ -1 +1 @@\n-const x = 0;\r\n+const x = 1;\r\n",
  },
  {
    path: "node_modules/@agentscope-ai/design/lib/style.js",
    before: "before",
    after: "after",
    hunks:
      "@@ -1 +1 @@\n-before\n\\ No newline at end of file\n+after\n\\ No newline at end of file\n",
  },
];
const hash = (value) => createHash("sha256").update(value).digest("hex");
const patchText = specs
  .map(
    (spec) =>
      `--- ${
        spec.before === null ? "/dev/null" : `a/console/${spec.path}`
      }\n+++ b/console/${spec.path}\n${spec.hunks}`,
  )
  .join("");

function fixture(t, applied = []) {
  const consoleDir = mkdtempSync(join(tmpdir(), "markdown-patches-"));
  t.after(() => {
    // Only remove the exact temporary directory this test created.
    assert.equal(dirname(consoleDir), resolve(tmpdir()));
    assert.ok(basename(consoleDir).startsWith("markdown-patches-"));
    rmSync(consoleDir, { recursive: true, force: true });
  });
  mkdirSync(join(consoleDir, "patches"));
  for (const [name, version] of Object.entries(packages)) {
    const directory = join(consoleDir, "node_modules", name);
    mkdirSync(directory, { recursive: true });
    writeFileSync(
      join(directory, "package.json"),
      JSON.stringify({ name, version }),
    );
  }
  for (const [index, spec] of specs.entries()) {
    mkdirSync(dirname(join(consoleDir, spec.path)), { recursive: true });
    const content = applied.includes(index) ? spec.after : spec.before;
    if (content !== null) {
      writeFileSync(join(consoleDir, spec.path), content);
      utimesSync(join(consoleDir, spec.path), 1234567890, 1234567890);
    }
  }
  const manifest = {
    format: 1,
    packages: { ...packages },
    patchFile: "markdown-v4.patch",
    patchSHA256: hash(patchText),
    files: specs.map((spec) => ({
      path: spec.path,
      beforeExists: spec.before !== null,
      beforeSHA256: hash(spec.before ?? ""),
      afterSHA256: hash(spec.after),
    })),
  };
  const saveManifest = () =>
    writeFileSync(
      join(consoleDir, "patches/markdown-v4.json"),
      JSON.stringify(manifest),
    );
  const savePatch = (text) => {
    writeFileSync(join(consoleDir, "patches/markdown-v4.patch"), text);
    manifest.patchSHA256 = hash(text);
    saveManifest();
  };
  savePatch(patchText);
  return { consoleDir, manifest, saveManifest, savePatch };
}

function snapshot(consoleDir) {
  return specs.map((spec) => {
    const target = join(consoleDir, spec.path);
    return existsSync(target)
      ? { bytes: readFileSync(target), mtime: statSync(target).mtimeMs }
      : null;
  });
}

function rejectsWithoutWrites(value, pattern) {
  const before = snapshot(value.consoleDir);
  assert.throws(
    () => applyMarkdownPatches({ consoleDir: value.consoleDir }),
    pattern,
  );
  assert.deepEqual(snapshot(value.consoleDir), before);
}

test("applies every target exactly and preserves CRLF and missing final LF", (t) => {
  const value = fixture(t);
  assert.deepEqual(applyMarkdownPatches({ consoleDir: value.consoleDir }), {
    checked: 4,
    applied: 4,
    alreadyApplied: 0,
    check: false,
  });
  for (const spec of specs)
    assert.equal(
      readFileSync(join(value.consoleDir, spec.path), "utf8"),
      spec.after,
    );
  const installed = snapshot(value.consoleDir);
  assert.deepEqual(applyMarkdownPatches({ consoleDir: value.consoleDir }), {
    checked: 4,
    applied: 0,
    alreadyApplied: 4,
    check: false,
  });
  assert.deepEqual(
    applyMarkdownPatches({ consoleDir: value.consoleDir, check: true }),
    { checked: 4, applied: 0, alreadyApplied: 4, check: true },
  );
  assert.deepEqual(snapshot(value.consoleDir), installed);
});

test("finishes a mixed state without rewriting already applied targets", (t) => {
  const value = fixture(t, [1, 3]);
  const before = snapshot(value.consoleDir);
  assert.equal(
    applyMarkdownPatches({ consoleDir: value.consoleDir }).applied,
    2,
  );
  const after = snapshot(value.consoleDir);
  assert.deepEqual(after[1], before[1]);
  assert.deepEqual(after[3], before[3]);
  for (const spec of specs)
    assert.equal(
      readFileSync(join(value.consoleDir, spec.path), "utf8"),
      spec.after,
    );
});

function withFsMock(t, name, replacement, run) {
  const mocked = t.mock.method(fs, name, replacement);
  syncBuiltinESMExports();
  try {
    return run();
  } finally {
    mocked.mock.restore();
    syncBuiltinESMExports();
  }
}

test("an I/O failure between files leaves a recoverable before/after mix", (t) => {
  const value = fixture(t);
  const before = snapshot(value.consoleDir);
  const originalOpen = fs.openSync;
  const target = join(value.consoleDir, specs[2].path);
  withFsMock(
    t,
    "openSync",
    (path, flags, mode) => {
      if (
        path === target &&
        typeof flags === "number" &&
        flags & fs.constants.O_RDWR
      ) {
        throw Object.assign(new Error("injected open failure"), {
          code: "EIO",
        });
      }
      return originalOpen(path, flags, mode);
    },
    () => {
      assert.throws(
        () => applyMarkdownPatches({ consoleDir: value.consoleDir }),
        { code: "EIO" },
      );
    },
  );
  const interrupted = snapshot(value.consoleDir);
  assert.equal(interrupted[0].bytes.toString(), specs[0].after);
  assert.equal(interrupted[1].bytes.toString(), specs[1].after);
  assert.deepEqual(interrupted[2], before[2]);
  assert.deepEqual(interrupted[3], before[3]);
  assert.deepEqual(applyMarkdownPatches({ consoleDir: value.consoleDir }), {
    checked: 4,
    applied: 2,
    alreadyApplied: 2,
    check: false,
  });
});

test("a partial write produces unknown bytes and requires restoring the target", (t) => {
  const value = fixture(t);
  const originalWrite = fs.writeSync;
  withFsMock(
    t,
    "writeSync",
    (descriptor, bytes, offset, length, position) => {
      if (bytes.toString() === specs[3].after && position === 0) {
        originalWrite(descriptor, bytes, offset, 2, position);
        throw Object.assign(new Error("injected partial write failure"), {
          code: "EIO",
        });
      }
      return originalWrite(descriptor, bytes, offset, length, position);
    },
    () => {
      assert.throws(
        () => applyMarkdownPatches({ consoleDir: value.consoleDir }),
        { code: "EIO" },
      );
    },
  );
  const interrupted = snapshot(value.consoleDir);
  for (let index = 0; index < 3; index += 1) {
    assert.equal(interrupted[index].bytes.toString(), specs[index].after);
  }
  assert.equal(interrupted[3].bytes.toString(), "affore");
  rejectsWithoutWrites(value, /Unknown installed file state/);
  // Model restoring the original installed bytes; do not invoke a real npm install.
  writeFileSync(join(value.consoleDir, specs[3].path), specs[3].before);
  assert.deepEqual(applyMarkdownPatches({ consoleDir: value.consoleDir }), {
    checked: 4,
    applied: 1,
    alreadyApplied: 3,
    check: false,
  });
  for (const spec of specs) {
    assert.equal(
      readFileSync(join(value.consoleDir, spec.path), "utf8"),
      spec.after,
    );
  }
});

test("check rejects an unapplied tree without creating or changing files", (t) => {
  const value = fixture(t, [0]);
  const before = snapshot(value.consoleDir);
  assert.throws(
    () => applyMarkdownPatches({ consoleDir: value.consoleDir, check: true }),
    /not applied/,
  );
  assert.deepEqual(snapshot(value.consoleDir), before);
});

test("a corrupt late target prevents writes to earlier valid targets", (t) => {
  const value = fixture(t);
  writeFileSync(join(value.consoleDir, specs[3].path), "unknown");
  rejectsWithoutWrites(value, /Unknown installed file state/);
});

test("an existing empty new-file target is an unknown state", (t) => {
  const value = fixture(t);
  writeFileSync(join(value.consoleDir, specs[1].path), "");
  rejectsWithoutWrites(value, /Unknown installed file state/);
});

test("missing existing targets fail preflight", (t) => {
  const value = fixture(t);
  const target = resolve(value.consoleDir, specs[3].path);
  assert.ok(
    target.startsWith(`${value.consoleDir}\\`) ||
      target.startsWith(`${value.consoleDir}/`),
  );
  rmSync(target);
  rejectsWithoutWrites(value, /ENOENT/);
});

test("version mismatch in the final package prevents all writes", (t) => {
  const value = fixture(t);
  writeFileSync(
    join(value.consoleDir, "node_modules/@agentscope-ai/design/package.json"),
    JSON.stringify({ name: "@agentscope-ai/design", version: "1.0.30" }),
  );
  rejectsWithoutWrites(value, /Package version mismatch/);
});

test("package identity must match as well as version", (t) => {
  const value = fixture(t);
  writeFileSync(
    join(value.consoleDir, "node_modules/marked/package.json"),
    JSON.stringify({ name: "another-package", version: "15.0.12" }),
  );
  rejectsWithoutWrites(value, /Package version mismatch/);
});

test("patch hash mismatch prevents all writes", (t) => {
  const value = fixture(t);
  writeFileSync(
    join(value.consoleDir, "patches/markdown-v4.patch"),
    `${patchText}\n`,
  );
  rejectsWithoutWrites(value, /Patch SHA256 mismatch/);
});

test("late after-hash mismatch prevents all writes", (t) => {
  const value = fixture(t);
  value.manifest.files[3].afterSHA256 = hash("wrong after");
  value.saveManifest();
  rejectsWithoutWrites(value, /Reconstructed after SHA256 mismatch/);
});

test("already applied bytes do not bypass reverse reconstruction", (t) => {
  const value = fixture(t, [0, 1, 2, 3]);
  value.savePatch(patchText.replace("-before\n", "-invented-before\n"));
  rejectsWithoutWrites(value, /Reconstructed before SHA256 mismatch/);
});

const badPatches = [
  [
    "old path",
    (text) =>
      text.replace(
        "a/console/node_modules/marked",
        "a/console/node_modules/other",
      ),
    /old-file header/,
  ],
  [
    "new path",
    (text) =>
      text.replace(
        "b/console/node_modules/marked",
        "b/console/node_modules/other",
      ),
    /new-file header/,
  ],
  [
    "old offset",
    (text) => text.replace("@@ -6 +5 @@", "@@ -7 +5 @@"),
    /offset mismatch|context mismatch/,
  ],
  [
    "new offset",
    (text) => text.replace("@@ -6 +5 @@", "@@ -6 +6 @@"),
    /offset mismatch/,
  ],
  [
    "old context",
    (text) => text.replace(" keep\n", " wrong\n"),
    /context mismatch/,
  ],
  [
    "count overflow",
    (text) => text.replace("@@ -1,4 +1,3 @@", "@@ -1,3 +1,3 @@"),
    /count overflow/,
  ],
  [
    "truncated hunk",
    (text) => text.replace("@@ -1,4 +1,3 @@", "@@ -1,8 +1,8 @@"),
    /Invalid or truncated hunk/,
  ],
  [
    "overlap",
    (text) => text.replace("@@ -6 +5 @@", "@@ -3 +2 @@"),
    /offset out of range/,
  ],
  [
    "out of range",
    (text) => text.replace("@@ -6 +5 @@", "@@ -99 +98 @@"),
    /offset out of range/,
  ],
  [
    "unsafe integer",
    (text) => text.replace("@@ -6 +5 @@", "@@ -9007199254740993 +5 @@"),
    /Invalid hunk range/,
  ],
  [
    "zero line with content",
    (text) => text.replace("@@ -6 +5 @@", "@@ -0 +5 @@"),
    /Invalid hunk range/,
  ],
  [
    "empty hunk",
    (text) => text.replace("@@ -6 +5 @@", "@@ -0,0 +0,0 @@"),
    /Invalid hunk range/,
  ],
  [
    "header suffix",
    (text) => text.replace("@@ -6 +5 @@", "@@ -6 +5 @@ suffix"),
    /Invalid hunk header/,
  ],
  ["extra record", (text) => `${text}+unexpected\n`, /Unexpected trailing/],
  ["duplicate file", (text) => text + text, /Unexpected trailing/],
  ["missing final LF", (text) => text.slice(0, -1), /end with LF/],
  [
    "duplicate newline marker",
    (text) =>
      text.replace(
        "\\ No newline at end of file\n",
        "\\ No newline at end of file\n\\ No newline at end of file\n",
      ),
    /Invalid or truncated hunk/,
  ],
  [
    "non-final unterminated addition",
    (text) => text.replace("+new\n", "+new\n\\ No newline at end of file\n"),
    /Non-final unterminated/,
  ],
  [
    "invalid UTF-8",
    (text) => Buffer.concat([Buffer.from(text), Buffer.from([0xff, 10])]),
    /Invalid UTF-8/,
  ],
];
for (const [name, mutate, expected] of badPatches) {
  test(`rejects ${name} even when the patch checksum is updated`, (t) => {
    const value = fixture(t);
    value.savePatch(mutate(patchText));
    rejectsWithoutWrites(value, expected);
  });
}

const badManifests = [
  [
    "format",
    (manifest) => {
      manifest.format = 2;
    },
    /Unsupported/,
  ],
  [
    "unknown field",
    (manifest) => {
      manifest.extra = true;
    },
    /Unexpected or missing/,
  ],
  [
    "package range",
    (manifest) => {
      manifest.packages.marked = "^15.0.12";
    },
    /exact package/,
  ],
  [
    "empty packages",
    (manifest) => {
      manifest.packages = {};
    },
    /exact package versions/,
  ],
  [
    "patch traversal",
    (manifest) => {
      manifest.patchFile = "../outside.patch";
    },
    /Unsafe relative path/,
  ],
  [
    "target traversal",
    (manifest) => {
      manifest.files[0].path = "node_modules/marked/../outside.js";
    },
    /Unsafe relative path/,
  ],
  [
    "backslash target",
    (manifest) => {
      manifest.files[0].path = "node_modules\\marked\\outside.js";
    },
    /Unsafe relative path/,
  ],
  [
    "drive target",
    (manifest) => {
      manifest.files[0].path = "C:/outside.js";
    },
    /Unsafe relative path/,
  ],
  [
    "undeclared package",
    (manifest) => {
      manifest.files[0].path = "node_modules/other/index.js";
    },
    /outside declared/,
  ],
  [
    "package metadata target",
    (manifest) => {
      manifest.files[0].path = "node_modules/marked/package.json";
    },
    /cannot be patched/,
  ],
  [
    "duplicate target",
    (manifest) => {
      manifest.files.push({ ...manifest.files[0] });
    },
    /Duplicate patch target/,
  ],
  [
    "case collision",
    (manifest) => {
      manifest.files.push({
        ...manifest.files[0],
        path: "node_modules/marked/lib/MARKED.esm.js",
      });
    },
    /Duplicate patch target/,
  ],
  [
    "nonempty missing-file hash",
    (manifest) => {
      manifest.files[1].beforeSHA256 = hash("not empty");
    },
    /empty bytes/,
  ],
  [
    "nonboolean existence",
    (manifest) => {
      manifest.files[0].beforeExists = "true";
    },
    /existence flag/,
  ],
];
for (const [name, mutate, expected] of badManifests) {
  test(`rejects manifest ${name} before writing`, (t) => {
    const value = fixture(t);
    mutate(value.manifest);
    value.saveManifest();
    rejectsWithoutWrites(value, expected);
  });
}

test("rejects a target directory junction before writing", (t) => {
  const value = fixture(t);
  const original = resolve(value.consoleDir, "node_modules/antd-style/es");
  assert.equal(
    original,
    join(value.consoleDir, "node_modules", "antd-style", "es"),
  );
  const outside = join(value.consoleDir, "linked-destination");
  mkdirSync(outside);
  writeFileSync(join(outside, "style.js"), specs[2].before);
  rmSync(original, { recursive: true });
  try {
    symlinkSync(
      outside,
      original,
      process.platform === "win32" ? "junction" : "dir",
    );
  } catch (error) {
    if (error.code !== "EPERM" && error.code !== "ENOTSUP") throw error;
    t.skip(`Directory links unavailable: ${error.code}`);
    return;
  }
  rejectsWithoutWrites(value, /Linked path is unsupported/);
  assert.equal(
    readFileSync(join(outside, "style.js"), "utf8"),
    specs[2].before,
  );
});

for (const [name, before, after, hunk] of [
  ["insertion", "a\nb\n", "a\nx\nb\n", "@@ -1,0 +2 @@\n+x\n"],
  ["deletion", "a\nx\nb\n", "a\nb\n", "@@ -2 +1,0 @@\n-x\n"],
  ["empty existing file", "", "x\n", "@@ -0,0 +1 @@\n+x\n"],
]) {
  test(`reconstructs ${name} with exact zero-count coordinates`, () => {
    const path = "node_modules/marked/lib/example.js";
    const bytes = Buffer.from(
      `--- a/console/${path}\n+++ b/console/${path}\n${hunk}`,
    );
    const [patch] = parseUnifiedPatch(bytes, [{ path, beforeExists: true }]);
    assert.equal(reconstructFile(Buffer.from(before), patch).toString(), after);
    assert.equal(
      reconstructFile(Buffer.from(after), patch, true).toString(),
      before,
    );
  });
}
