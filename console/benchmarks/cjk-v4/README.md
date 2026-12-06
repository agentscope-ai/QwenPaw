# CJK v4 Chrome measurement snapshot

This is a **measurement snapshot**, not a self-contained benchmark harness or a one-command remeasurement recipe. It preserves the completed 2026-12-06 Chrome run, with readable samples and an offline verifier. No measurements were rerun while assembling this directory.

## Fixed versions and scope

- **6ff**: `6ff68c0819d18a08a7858f3a003479731369989d`.
- **84915a2f**: `84915a2f2b3b7a5532876204fd315311e287ac3a`, the fixed PR #8133 HEAD captured before the v4 update. The label `latest` in the original evidence means this exact revision, **not** a moving branch or the current HEAD.
- **v4**: the accepted `safe-stream-delivery-v4` candidate, with two application files and nine dependency files. Measured source hashes and bundle identities are preserved in [build.json](./build.json).

The committed application sources subsequently received type declarations, comments, and formatting only. The separate [runtime-equivalence record](../../patches/runtime-equivalence.json) documents identical JavaScript emitted from the two measured/current application modules under its stated esbuild options, and unchanged dependency resolution. The nine patched dependency outputs remain byte-identical to measured v4; patch installation validates them separately. The offline evidence verifier below does **not** establish current-source runtime equivalence and does not rebuild these outputs.

To repeat that separate current-source check from the console root, run:

```sh
npm run verify:markdown-runtime
```

The runtime check uses the preserved measured application sources and the options in its record; its source hashes normalize line endings to LF. Dependency patch outputs are still checked byte-for-byte. This is separate from verifying the saved measurement snapshot and does not rerun the benchmark.

This comparison measures the whole candidate, not an isolated CJK algorithm: post-parse CJK recovery with less repeated scanning, demand-driven footnote handling, indexed native delimiter/start checks, gated custom-tag handling, bounded balanced-HTML caching, and theme/style work that preserves CSS ordering. The dependency targets are `marked@15.0.12`, `@ant-design/x-markdown@2.9.0`, `antd-style@3.7.1`, and `@agentscope-ai/design@1.0.29`. The validated target is the browser ESM path; the cache assumes a stateless purifier. This is not a claim of equivalent SSR, CJS, or UMD behavior, nor a cross-browser result.

## Performance results

Each unit below is repeated **1,000 times**; the native suffix in row 6 is appended **once**. Values are median milliseconds from **7 retained samples** after **3 warmups** per case/version. Full rendering is one update; streaming is the total elapsed time for twelve synchronous prefix updates.

| Input unit                        | Full 6ff | Full 84915a2f |  Full v4 | Stream 6ff | Stream 84915a2f | Stream v4 |
| --------------------------------- | -------: | ------------: | -------: | ---------: | --------------: | --------: |
| `**状态。**正常<br>`              |     33.4 |          40.4 | **14.5** |      178.1 |           205.9 |  **60.9** |
| `**状态。**正常 `                 |     21.8 |          26.5 | **10.8** |      127.7 |          1550.6 |  **54.9** |
| `**状态。**正常：`                |     21.6 |          26.2 | **10.6** |      130.8 |          1669.5 |  **54.4** |
| `**状态。**正常:`                 |     22.2 |          25.6 | **10.4** |      132.6 |          1724.2 |  **55.0** |
| `**甲。**乙<br>`                  |     29.5 |          35.6 | **11.5** |      170.1 |           193.1 |  **58.2** |
| `**甲。**乙<br>` + ` **native**`  |     29.5 |        1051.9 | **11.8** |      172.4 |          3051.5 |  **92.8** |
| `__甲。__乙<br>`                  |     29.5 |        1008.5 | **12.5** |      171.3 |          4598.5 |  **59.8** |
| `**甲。**乙 **标准**<br>`         |     48.1 |        1948.6 | **16.5** |      261.4 |          8828.5 |  **83.6** |
| `**标准** *备注* __native__ <br>` |     97.6 |          95.6 | **17.4** |      491.2 |           489.0 |  **74.2** |
| `**a😀**b `                       |    857.2 |          13.6 |  **9.7** |     3792.6 |          1336.8 |  **47.9** |

The space in rows 2 and 10 is part of the repeated unit. Row 1 uses the reviewer's published exact input, distinct from the shorter row 5. The space and colon generators were not published; rows 2–4 are explicitly **normalized retests**, covering both fullwidth and ASCII colon, not claimed reproductions of an unpublished generator or historical screenshot. Full-precision medians, min/max, all seven samples, and v4 time reductions are in [comparison.csv](./comparison.csv).

## Correctness and intermediate DOM

| Variant  | Parser fixtures | Actual component fixtures | Failed fixture IDs                      |
| -------- | --------------: | ------------------------: | --------------------------------------- |
| 6ff      |           13/15 |                     13/15 | `native-overlap`, `native-overlap-x500` |
| 84915a2f |           15/15 |                     15/15 | None                                    |
| v4       |           15/15 |                     15/15 | None                                    |

Fixture-category wording was checked against all **15** definitions in [test-matrix.json](./test-matrix.json):

| Category                                                                     | Fixture IDs                                                                                                   | Count |
| ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- | ----: |
| Basic CJK recovery, both delimiters                                          | `basic-star`, `basic-underscore`                                                                              |     2 |
| Native overlap, once and repeated 500 times                                  | `native-overlap`, `native-overlap-x500`                                                                       |     2 |
| Independent CJK recovery next to native spans, repetition, and across `<br>` | `independent-native-left`, `independent-native-right`, `independent-native-left-x20`, `independent-across-br` |     4 |
| Native-only content and non-CJK astral character                             | `native-only`, `astral-not-cjk`                                                                               |     2 |
| Two/three independent CJK spans                                              | `independent-two-cjk`, `independent-three-cjk`                                                                |     2 |
| Partial-to-full updates for space/br/colon                                   | `focused-space-partial-to-full`, `focused-br-partial-to-full`, `focused-colon-partial-to-full`                |     3 |

The stock Marked oracle bypasses the patched alias. For `**甲。**乙**丙，**丁`, the expected paragraph content is `**甲。<strong>乙</strong>丙，**丁`; 6ff instead makes two CJK strong spans. The two native-overlap failures are preserved, not reclassified as successes.

There are **3,900 per-update DOM checks**, including **1,300 84915a2f self-checks** and **2,600 actual cross-version checks**. These compare the complete serialized contents of the host (`host.innerHTML`), not merely strong-element counts:

- **v4/84915a2f: 1,300/1,300 equal**.
- **6ff/84915a2f: 1,280/1,300 equal**. The only intermediate differences are `star-br-plus-native-tail`, streaming updates **3 and 10** (one-based), prefix lengths **2752 and 9175**. Every round has those differences: **20 total, including 14 retained**. Consequently, 6ff's streaming timing for that case corresponds to different intermediate DOM.
- Every performance case has equal **final** DOM across versions. All **30** same-version full-versus-stream final snapshot comparisons also match.

## Measurement protocol and environment

- Formal batch: `chrome-three-version-run-2026-12-06T11-37-42-915Z`; run window **2026-12-06 19:37:52–19:44:12 Asia/Shanghai** (11:37:52–11:44:12 UTC).
- Actual headless **Google Chrome 158.0.8127.89**, not Edge. Windows 11 `10.0.26300`; Intel Core i9-14900HX, 24 physical / 32 logical cores; approximately 31.7 GiB RAM; Balanced power plan. Machine-specific paths in the original evidence are intentionally preserved.
- React `18.3.1`, Marked `15.0.12`, esbuild `0.25.12`, Node `24.21.0`; actual production/minified `ChatMarkdown` + `ConfigProvider` bundles, without React Profiler.
- Separate isolated contexts/pages per version; measurements run **serially**, not concurrently. Variant order rotates and reverses; the first six retained rounds cover all six permutations.
- **20 cases × 3 variants × (3 warmups + 7 retained) = 600 measurements**, of which 420 are retained and 180 are warmups. Seven samples characterize this run, not a population-wide confidence interval.
- Full mode uses one update. Streaming uses **12 prefixes**, with prefix length `Math.floor(input.length * i / 12)` in JavaScript UTF-16 code units, `i = 1..12`.
- `performance.now()` surrounds prefix slicing, synchronous React `flushSync` rendering, and reading/storing `host.innerHTML` on every update. Unmounting happens before the timer. Transport, hashing, and file writes happen outside it. There is **no forced layout or paint**, and these numbers are not frame times or pure parser times.
- Exact measured timer/oracle code is available for inspection as [measurement-entry.tsx.txt](./measurement-entry.tsx.txt). It is deliberately plain text, not an executable standalone harness.

## Verify the saved evidence

From the repository root, using Node.js (no installed npm dependencies needed):

```sh
node console/benchmarks/cjk-v4/verify-evidence.mjs
```

[verify-evidence.mjs](./verify-evidence.mjs) uses only Node built-ins and performs no network access or file writes. It checks:

1. Exact stored-byte SHA-256/size for all 11 artifacts; gzip metadata and decompressed-byte SHA-256/size; the pinned formal-report SHA.
2. All 600 raw records, 420 retained / 180 warmups, 60 groups with seven retained samples, each CSV sample/median/min/max, and input hashes/UTF-16 prefix lengths.
3. All 3,900 recorded DOM-check hashes against the corresponding raw measurements, including all 2,600 cross-version checks and the **expected 20 6ff differences**.
4. The retained full-HTML snapshots (60 case/version records, 390 per-update strings, from retained trial 6), their raw-sample hashes, all final cross-version hashes, and the 30 full/stream final comparisons.
5. All 45 saved correctness records and the 13/15, 15/15, 15/15 result totals, cross-checked with the original audit.

This validates consistency and integrity of the committed evidence; hashes are not an independent authenticity certificate. It does **not** rerun Chrome, establish fresh performance measurements, validate a newly edited source tree, or guarantee that arbitrary environments reproduce these timings.

## Artifact inventory and preservation

[evidence-manifest.json](./evidence-manifest.json) records the original source location, original-byte hash/size, and stored-byte hash/size for every evidence artifact. Original files are copied byte-for-byte, not reserialized. Large originals are stored as deterministic level-9 gzip with zero mtime and no filename; both archive bytes and decompressed bytes are verified.

| Artifact                                                 | Purpose                                                               |
| -------------------------------------------------------- | --------------------------------------------------------------------- |
| [comparison.csv](./comparison.csv)                       | 60 case/version rows, full-precision samples and statistics           |
| [raw-samples.jsonl](./raw-samples.jsonl)                 | All 600 measurements, timestamps, prefixes, and per-update hashes     |
| [test-matrix.json](./test-matrix.json)                   | 10 input definitions, 20 performance cases, 15 correctness fixtures   |
| [environment.json](./environment.json)                   | Captured machine/browser/power-plan details                           |
| [source-verification.json](./source-verification.json)   | Fixed remote revisions, source URLs and SHA-256 records               |
| [build.json](./build.json)                               | Measured bundle/source identities and protected input hashes          |
| [audit.json](./audit.json)                               | Original post-run audit, including known DOM and correctness failures |
| [measurement-entry.tsx.txt](./measurement-entry.tsx.txt) | Original timer and correctness-oracle entry for inspection            |
| [dom-snapshots.json.gz](./dom-snapshots.json.gz)         | 8,179,631 original bytes → 44,548 stored bytes                        |
| [correctness.json.gz](./correctness.json.gz)             | 558,889 original bytes → 3,998 stored bytes                           |
| [report.json.gz](./report.json.gz)                       | 2,216,037 original bytes → 41,129 stored bytes                        |

The 11 evidence artifacts total **565,829 stored bytes**, excluding this documentation, manifest, and verifier. Approximately 30 MB of build metafiles, 20 MB of bundles, and complete historical PR HTML are intentionally **not included**. Some historical paths and hashes therefore identify artifacts outside this compact snapshot; they are provenance references, not promised locally available inputs.

[.gitattributes](./.gitattributes) disables text/EOL conversion for evidence extensions. [.prettierignore](./.prettierignore) excludes preserved evidence, but **not** this README or the newly authored verifier. To format/check this directory from the console root, explicitly select that ignore file (Prettier does not automatically merge nested ignore files):

```sh
npx prettier --check --ignore-path benchmarks/cjk-v4/.prettierignore benchmarks/cjk-v4
```

Do not rewrite the original JSON, CSV, JSONL, or measurement entry, and do not replace the frozen `latest` baseline with a future HEAD.
