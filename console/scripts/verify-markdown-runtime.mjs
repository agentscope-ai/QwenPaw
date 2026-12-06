import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { transform, version } from "esbuild";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const report = JSON.parse(
  await readFile(resolve(root, "patches/runtime-equivalence.json"), "utf8"),
);
assert.equal(version, report.esbuild, "Use the locked esbuild version");
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
for (const record of report.applicationFiles) {
  const name = record.path.split("/").at(-1);
  const measured = await readFile(
    resolve(root, "patches/measured-source", `${name}.txt`),
  );
  // Git's platform line-ending conversion is not a runtime change.
  const current = (await readFile(resolve(root, record.path), "utf8")).replace(
    /\r\n/g,
    "\n",
  );
  assert.equal(
    hash(measured),
    record.measuredSourceSHA256,
    `Measured source hash: ${name}`,
  );
  assert.equal(
    hash(current),
    record.committedSourceSHA256,
    `Current normalized source hash: ${name}`,
  );
  const options = {
    ...report.options,
    loader: name.endsWith(".tsx") ? "tsx" : "ts",
  };
  const originalJS = (await transform(measured.toString("utf8"), options)).code;
  const currentJS = (await transform(current, options)).code;
  assert.equal(currentJS, originalJS, `Emitted runtime changed: ${name}`);
  assert.equal(hash(currentJS), record.emittedJSSHA256);
  assert.equal(Buffer.byteLength(currentJS), record.emittedBytes);
  console.log(`[markdown-v4] runtime equivalent: ${record.path}`);
}
