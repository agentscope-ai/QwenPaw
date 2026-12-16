import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";

// Offline consistency check only: no browser, dependencies, network, or writes.
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const read = (file) => readFileSync(new URL(file, import.meta.url));
const text = (bytes) => bytes.toString("utf8").replace(/^\uFEFF/, "");
const manifest = JSON.parse(text(read("evidence-manifest.json")));
assert.equal(manifest.schemaVersion, 1);
assert.equal(manifest.files.length, 11);
const evidence = new Map();
for (const item of manifest.files) {
  assert.match(item.file, /^[a-z0-9.-]+$/);
  assert(!evidence.has(item.file), `Duplicate artifact: ${item.file}`);
  assert(["identity", "gzip"].includes(item.encoding));
  const stored = read(item.file);
  assert.equal(stored.length, item.storedBytes, `${item.file}: stored bytes`);
  assert.equal(sha256(stored), item.storedSHA256, `${item.file}: stored SHA`);
  if (item.encoding === "gzip") {
    assert.equal(stored[3], 0, "Gzip must not embed filenames or extra fields");
    assert.equal(stored.readUInt32LE(4), 0, "Gzip mtime must be zero");
  }
  const original = item.encoding === "gzip" ? gunzipSync(stored) : stored;
  assert.equal(
    original.length,
    item.originalBytes,
    `${item.file}: original bytes`,
  );
  assert.equal(
    sha256(original),
    item.originalSHA256,
    `${item.file}: original SHA`,
  );
  evidence.set(item.file, original);
}
const json = (file) => JSON.parse(text(evidence.get(file)));
const report = json("report.json.gz");
const matrix = json("test-matrix.json");
const snapshots = json("dom-snapshots.json.gz");
const correctness = json("correctness.json.gz");
const audit = json("audit.json");
const build = json("build.json");
const raw = text(evidence.get("raw-samples.jsonl"))
  .trimEnd()
  .split(/\r?\n/)
  .map((line) => JSON.parse(line));
const variants = ["6ff", "latest", "v4"];
const key = (name, mode, variant, trial) =>
  JSON.stringify([name, mode, variant, trial]);
const index = (rows, getKey) => {
  const result = new Map(rows.map((row) => [getKey(row), row]));
  assert.equal(result.size, rows.length, "Duplicate record key");
  return result;
};

// This exact CSV contains only unquoted identifiers and numbers. Reject other
// dialects instead of silently interpreting them with an incomplete CSV parser.
const csvLines = text(evidence.get("comparison.csv")).trimEnd().split(/\r?\n/);
assert(
  csvLines.every((line) => !line.includes('"')),
  "Unexpected quoted CSV field",
);
const columns = csvLines.shift().split(",");
assert.deepEqual(columns, [
  "scenario",
  "mode",
  "UTF16_chars",
  "updates",
  "variant",
  "median_ms",
  "min_ms",
  "max_ms",
  ...Array.from({ length: 7 }, (_, i) => `sample_${i + 1}`),
  "v4_time_reduction_vs_variant_percent",
]);
const csv = csvLines.map((line) => {
  const values = line.split(",");
  assert.equal(values.length, columns.length);
  return Object.fromEntries(columns.map((column, i) => [column, values[i]]));
});
const csvByKey = index(csv, (row) => key(row.scenario, row.mode, row.variant));
const rawByKey = index(raw, (row) =>
  key(row.name, row.mode, row.variant, row.trial),
);
const snapshotsByKey = index(snapshots, (row) =>
  key(row.name, row.mode, row.variant),
);
const casesByKey = index(report.cases, (row) => key(row.name, row.mode));
const retainedCount = raw.filter((row) => row.retained === true).length;
assert.equal(raw.length, 600);
assert.equal(retainedCount, 420);
assert.equal(raw.filter((row) => row.retained === false).length, 180);
assert.equal(csv.length, 60);
assert.equal(snapshots.length, 60);
assert.equal(matrix.cases.length, 20);
assert.equal(casesByKey.size, 20);
assert.equal(matrix.definitions.length, 10);
assert.deepEqual(report.definitions, matrix.definitions);
assert.deepEqual(report.variants, variants);
assert.equal(
  report.revisions.sixff,
  "6ff68c0819d18a08a7858f3a003479731369989d",
);
assert.equal(
  report.revisions.latest,
  "84915a2f2b3b7a5532876204fd315311e287ac3a",
);
assert.equal(report.protocol.warmups, 3);
assert.equal(report.protocol.retainedTrials, 7);
assert.equal(report.protocol.streamUpdates, 12);
assert(
  report.completed &&
    report.infrastructurePassed &&
    report.protectedInputsUnchanged,
);
assert.deepEqual(report.protectedBefore, report.protectedAfter);
assert.deepEqual(report.pageErrors, []);
assert.deepEqual(report.consoleErrors, []);
assert.deepEqual(report.requestFailures, []);
assert(build.acceptedV4BundleReproduced.exact);
assert.equal(build.variants.v4.sourceLoads.length, 11);
assert.equal(
  build.variants.v4.sourceLoads.filter((entry) =>
    entry.target.includes("/node_modules/"),
  ).length,
  9,
);
assert.deepEqual(report.remoteVerification, json("source-verification.json"));
assert.equal(report.browser, json("environment.json").Chrome.ProductVersion);
assert.equal(
  sha256(evidence.get("report.json.gz")),
  "b334331370e65809aaf9f9b256a8040992c21a542507ace27d8bc15a5bff8f21",
);

for (const item of matrix.cases) {
  const recorded = casesByKey.get(key(item.name, item.mode));
  for (const field of [
    "name",
    "mode",
    "unit",
    "suffix",
    "repeats",
    "chars",
    "inputSHA256",
    "updates",
  ]) {
    assert.equal(recorded[field], item[field]);
  }
  const input = item.unit.repeat(item.repeats) + item.suffix;
  assert.equal(input.length, item.chars, "UTF-16 input length");
  assert.equal(sha256(input), item.inputSHA256);
  assert.equal(item.updates, item.mode === "full" ? 1 : 12);
  const prefixes = Array.from({ length: item.updates }, (_, i) =>
    Math.floor((input.length * (i + 1)) / item.updates),
  );
  for (const variant of variants) {
    const group = raw.filter(
      (row) =>
        row.name === item.name &&
        row.mode === item.mode &&
        row.variant === variant,
    );
    assert.deepEqual(
      group.map((row) => row.trial),
      [-3, -2, -1, 0, 1, 2, 3, 4, 5, 6],
    );
    for (const sample of group) {
      assert.equal(sample.retained, sample.trial >= 0);
      assert(Number.isFinite(sample.ms) && sample.ms >= 0);
      assert(
        Number.isFinite(Date.parse(sample.start)) &&
          Date.parse(sample.finish) >= Date.parse(sample.start),
      );
      assert.deepEqual(sample.prefixLengths, prefixes);
      assert.equal(sample.htmlSHA256.length, item.updates);
      for (const hash of sample.htmlSHA256)
        assert.match(hash, /^[a-f0-9]{64}$/);
      const reference = rawByKey.get(
        key(item.name, item.mode, "latest", sample.trial),
      );
      assert.equal(
        sample.htmlSHA256.at(-1),
        reference.htmlSHA256.at(-1),
        "Final DOM across variants",
      );
    }
    const samples = group.filter((row) => row.retained).map((row) => row.ms);
    assert.equal(samples.length, 7);
    const sorted = [...samples].sort((a, b) => a - b);
    const stats = recorded.variants[variant];
    assert.deepEqual(samples, stats.samplesMs);
    assert.equal(sorted[3], stats.medianMs);
    assert.equal(sorted[0], stats.minMs);
    assert.equal(sorted.at(-1), stats.maxMs);
    const row = csvByKey.get(key(item.name, item.mode, variant));
    assert(row, "Missing CSV group");
    assert.equal(Number(row.UTF16_chars), item.chars);
    assert.equal(Number(row.updates), item.updates);
    assert.equal(Number(row.median_ms), sorted[3]);
    assert.equal(Number(row.min_ms), sorted[0]);
    assert.equal(Number(row.max_ms), sorted.at(-1));
    assert.deepEqual(
      Array.from({ length: 7 }, (_, i) => Number(row[`sample_${i + 1}`])),
      samples,
    );
    const reduction = 100 * (1 - recorded.variants.v4.medianMs / sorted[3]);
    assert(
      Math.abs(Number(row.v4_time_reduction_vs_variant_percent) - reduction) <
        1e-10,
    );
    const snapshot = snapshotsByKey.get(key(item.name, item.mode, variant));
    assert.equal(snapshot.ms, group.at(-1).ms);
    assert.equal(snapshot.synchronousCommits, item.updates);
    assert.equal(snapshot.domSnapshotReads, item.updates);
    assert.deepEqual(snapshot.prefixLengths, prefixes);
    assert.deepEqual(
      snapshot.htmlPerUpdate.map(sha256),
      group.at(-1).htmlSHA256,
    );
  }
}

// Check the recorded comparisons against each raw measurement's hashes. Full
// HTML is retained for the final retained round only (60 groups / 390 strings).
const checks = report.htmlChecks;
assert.equal(checks.length, 3900);
assert.equal(report.allSnapshotsCount, checks.length);
index(checks, (check) =>
  JSON.stringify([
    check.name,
    check.mode,
    check.variant,
    check.trial,
    check.update,
  ]),
);
let mismatches = 0;
let retainedMismatches = 0;
const checksPerVariant = Object.fromEntries(
  variants.map((variant) => [variant, 0]),
);
for (const check of checks) {
  const actual = rawByKey.get(
    key(check.name, check.mode, check.variant, check.trial),
  );
  const expected = rawByKey.get(
    key(check.name, check.mode, "latest", check.trial),
  );
  assert(actual && expected, "Unknown DOM comparison sample");
  assert(
    Number.isInteger(check.update) &&
      check.update >= 1 &&
      check.update <= actual.htmlSHA256.length,
  );
  assert.equal(check.actualSHA256, actual.htmlSHA256[check.update - 1]);
  assert.equal(check.expectedSHA256, expected.htmlSHA256[check.update - 1]);
  assert.equal(check.equal, check.actualSHA256 === check.expectedSHA256);
  checksPerVariant[check.variant]++;
  const knownMismatch =
    check.variant === "6ff" &&
    check.name === "star-br-plus-native-tail" &&
    check.mode === "stream" &&
    [3, 10].includes(check.update);
  assert.equal(
    !check.equal,
    knownMismatch,
    "Unexpected or missing known DOM difference",
  );
  if (!check.equal) {
    mismatches++;
    if (actual.retained) retainedMismatches++;
  }
  if (check.trial === 6) {
    const actualHTML = snapshotsByKey.get(
      key(check.name, check.mode, check.variant),
    ).htmlPerUpdate[check.update - 1];
    const expectedHTML = snapshotsByKey.get(
      key(check.name, check.mode, "latest"),
    ).htmlPerUpdate[check.update - 1];
    assert.equal(check.actualLength, actualHTML.length);
    assert.equal(check.expectedLength, expectedHTML.length);
    assert.equal(check.equal, actualHTML === expectedHTML);
  }
}
assert.deepEqual(checksPerVariant, { "6ff": 1300, latest: 1300, v4: 1300 });
assert.equal(mismatches, 20);
assert.equal(retainedMismatches, 14);
const crossVersionChecks = checks.filter(
  (check) => check.variant !== "latest",
).length;
assert.equal(crossVersionChecks, 2600);
let fullStreamChecks = 0;
for (const item of matrix.definitions) {
  for (const variant of variants) {
    const full = snapshotsByKey.get(key(item.name, "full", variant));
    const stream = snapshotsByKey.get(key(item.name, "stream", variant));
    assert.equal(full.htmlPerUpdate.at(-1), stream.htmlPerUpdate.at(-1));
    fullStreamChecks++;
  }
}
assert.equal(fullStreamChecks, 30);

assert.equal(matrix.fixtures.length, 15);
assert.equal(correctness.length, 45);
assert.deepEqual(report.correctness, correctness);
const fixtures = index(matrix.fixtures, (fixture) => fixture.name);
index(correctness, (result) => JSON.stringify([result.name, result.variant]));
const failures = {};
for (const variant of variants) {
  const results = correctness.filter((result) => result.variant === variant);
  assert.equal(results.length, 15);
  failures[variant] = [];
  for (const result of results) {
    const fixture = fixtures.get(result.name);
    assert(fixture, "Unknown correctness fixture");
    assert.equal(result.input, fixture.input);
    assert.equal(
      result.expectedHTML,
      fixture.nativeOracle ? result.stockHTML : fixture.expectedHTML,
    );
    assert.equal(result.parserPass, result.parsedHTML === result.expectedHTML);
    assert.equal(result.browserPass, result.actualDOM === result.expectedDOM);
    assert.equal(result.partialHTML !== null, fixture.partialThenFull === true);
    if (!result.parserPass || !result.browserPass)
      failures[variant].push(result.name);
  }
  const summary = report.correctnessSummary[variant];
  assert.equal(summary.total, 15);
  assert.equal(
    summary.parserPassed,
    results.filter((result) => result.parserPass).length,
  );
  assert.equal(
    summary.browserPassed,
    results.filter((result) => result.browserPass).length,
  );
}
assert.deepEqual(failures, {
  "6ff": ["native-overlap", "native-overlap-x500"],
  latest: [],
  v4: [],
});
assert(audit.auditPassed);
assert.equal(audit.rawMeasurements, raw.length);
assert.equal(audit.retainedMeasurements, retainedCount);
assert.equal(audit.warmupMeasurements, raw.length - retainedCount);
assert.equal(audit.exactHTMLComparisonsIncludingLatestSelf, checks.length);
assert.equal(
  audit.crossVersionComparisonsExcludingLatestSelf,
  crossVersionChecks,
);
assert.equal(audit.formalReportSHA256, sha256(evidence.get("report.json.gz")));
assert.deepEqual(audit.correctnessFailures, failures);
assert.deepEqual(audit.correctnessSummary, report.correctnessSummary);
assert.deepEqual(audit.allStepDOMEqualToLatest, {
  "6ff": false,
  latest: true,
  v4: true,
});
assert.equal(audit.performanceDOMMismatchGroups.length, 1);
assert.equal(audit.performanceDOMMismatchGroups[0].comparisonCount, mismatches);
assert.equal(
  audit.performanceDOMMismatchGroups[0].retainedComparisonCount,
  retainedMismatches,
);
assert.deepEqual(audit.performanceDOMMismatchGroups[0].updates, [3, 10]);
assert.deepEqual(
  audit.performanceDOMMismatchGroups[0].prefixLengths,
  [2752, 9175],
);

console.log(
  "PASS: 11 artifact byte hashes; gzip decompression hashes; fixed 84915a2f baseline.",
);
console.log(
  "PASS: 600 measurements = 420 retained + 180 warmups; 60 groups of 7 samples match CSV medians/ranges.",
);
console.log(
  "PASS: 3900 DOM hash checks = 2600 cross-version + 1300 reference self-checks.",
);
console.log(
  "PASS: known 6ff differences preserved: 20 total / 14 retained, native-tail stream updates 3 and 10.",
);
console.log(
  "PASS: v4/84915a2f 1300/1300 equal; all final DOM hashes equal; 30 full/stream final snapshots equal.",
);
console.log(
  "PASS: 15 correctness fixtures per variant; 6ff 13/15, 84915a2f and v4 15/15.",
);
console.log(
  "This verifies the saved measurement snapshot, not a benchmark rerun or current-source runtime equivalence.",
);
