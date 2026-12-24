# Reproducible browser Markdown v4 patches

The performance candidate includes two application modules **and nine dependency
ESM files**. Installing only the application changes does not reproduce it.
The reviewed dependency diff and exact before/after hashes live in
[markdown-v4.patch](markdown-v4.patch) and [markdown-v4.json](markdown-v4.json).

## Install and verify

From `console/`, with Node.js and npm available:

```sh
npm ci
npm run verify:markdown-patches
npm run test:markdown-patches
npm run verify:markdown-runtime
npm run verify:markdown-evidence
npm run build:prod
npm run test:run -- src/utils/markdownCjkStrong.test.tsx
```

`npm ci` runs the built-in-Node `postinstall` patcher automatically. No Git,
additional patch package, network download by the patcher, or fuzzy matching is
required. If installation scripts are intentionally disabled, explicitly run
`npm run postinstall` before building. `--check` verifies without applying changes.
This integration targets the regular `node_modules` layout produced by npm; linked
package trees, including symlinks/junctions, are rejected rather than followed.

The patcher validates the exact package versions, patch hash, every original or
already-patched file, all hunk positions/context, and all reconstructed after hashes
**before the first write**. Re-running it is idempotent. Mixed known-before and
known-after states are accepted; unknown changes are not. Even an already-applied
file must reverse to the expected before bytes and round-trip exactly. Version or
content mismatches fail installation instead of silently applying a partial upgrade.
Do not edit the manifest to suppress a mismatch: review and regenerate the patch
against the new package release and rerun correctness/performance validation.

The writes are not a filesystem-wide transaction. A process interruption or disk
error during a file write may leave an unknown file state; reinstall with `npm ci`
if verification rejects it. A known before/after mixed state can be completed by
rerunning the patcher. Do not run installers or edit dependencies concurrently.

## Exact package versions and purpose

| Package                  | Version   | Patched browser path                                       |
| ------------------------ | --------- | ---------------------------------------------------------- |
| `marked`                 | `15.0.12` | Native delimiter and extension-start indexing              |
| `@ant-design/x-markdown` | `2.9.0`   | Gated custom-tag detection and bounded balanced-HTML cache |
| `antd-style`             | `3.7.1`   | Theme assembly and stable global-style generation metadata |
| `@agentscope-ai/design`  | `1.0.29`  | Stable style wrappers preserving tested insertion order    |

The root versions are pinned without globally overriding other consumers of
Marked (e.g. Mermaid and Monaco). The existing resolved dependency tree is unchanged.
The application recovery runs after lexing via `processAllTokens`, so native
emphasis pairs are structurally protected. Footnotes are enabled when the content
contains `[^` or animation is requested; the extension-start hints retain their
fallback when no safe index applies.

## Scope and contracts

- This is the **production browser ESM** path. CJS/UMD are not patched; SSR
  equivalence is not claimed. A real production build must consume one ESM
  `createGlobalStyle` factory; its WeakMap identity must be shared by the style
  wrappers, not duplicated in a CJS copy.
- The balanced-HTML cache operates on already-parsed HTML, never on Markdown
  delimiter pairing. It accepts only the checked balanced native `p/strong/em/br`
  grammar and compatible ordinary options. Other content, overridden native tags,
  or animation takes the regular renderer path. The FIFO is bounded to 256 entries
  and 1,048,576 source-key characters per purifier/configuration generation.
- The renderer explicitly attests to a **stateless purifier**: no DOMPurify hooks,
  persistent `setConfig`, observable Trusted Types policy, or changing shared
  sanitizer state. The cache cannot detect arbitrary external mutation. Consumers
  adding such behavior must disable this optimization and revalidate it; matching
  HTML alone is not evidence that sanitizer-hook call counts are preserved.
- Cached chunks are sanitized through DOMPurify and parsed to React children.
  This patch does **not** enable a new native HTML sink.
- Theme spreading assumes ordinary theme data, not getters/proxies whose evaluation
  count or order is an observable contract.
- The tested equivalence is committed HTML and CSS ordering/computed style. It is
  **not** a guarantee about DOM identity, selection, mutation history, lifecycle
  instrumentation, or behavior outside these contracts.

See the [Chrome measurement snapshot](../benchmarks/cjk-v4/README.md) for the fixed
pre-update HEAD, complete timing table, all samples, and intermediate-DOM caveats.
Application source differs from measured v4 only by type declarations, comments and
formatting. The [runtime-equivalence record](runtime-equivalence.json) documents
exact emitted-JavaScript equality with identifier minification disabled (type text
can affect the minifier's short-name choices), not a whole-app bundle hash claim.
The dependency patch outputs remain byte-identical to measured v4.

## Integration validation

The prepared change passed a clean `npm ci` with automatic application of all nine
patch files, exact after-byte checks, idempotent reapplication, 50 patcher tests
(with no skips), all 104 existing tests in `markdownCjkStrong.test.tsx`, targeted
ESLint for the two application modules, and Prettier for the changed source and
newly authored tooling/documentation. The saved evidence verifier and the separate
application-runtime verifier also passed.

`npm run build:prod` passed in the real Console: TypeScript, the production Vite
build (19,875 transformed modules), Monaco CSS verification, precompression of 557
assets, and the initial-bundle check (9.98 MiB raw / 2.58 MiB Brotli across 11
initial assets). An earlier local attempt failed deleting an esbuild temporary
file on Windows; the unchanged build succeeded using an isolated `TEMP`/`TMP`
directory. These are targeted integration results, not a claim that every
repository test or every browser/rendering mode has been exercised.

The saved [production module audit](production-module-audit.json) additionally
observes the real production Vite configuration with read-only `load` and
pre-transform hooks. It uses `configLoader: "runner"`, an isolated cache/TEMP,
`build.write: false`, and an audit-process `__dirname` matching the config directory;
it does not rewrite sources or add resolution aliases. All nine patched modules
load exactly once, their load/pre-transform/post-build bytes match the patch
manifest, and all contribute rendered code. Both design style layers and the
regular `antd-style` root/createInstance chain reach the same single ESM
`createGlobalStyle` factory, without an `antd-style` CommonJS copy or Vitest mock.
All 602 final JavaScript chunks returned by Vite match the same-named persisted
production `dist` files by SHA256. The early observer hashes are also retained;
Vite can subsequently rewrite preload markers, so those early hashes are not the
final-output comparison. The report retains existing CommonJS language-resource
wrappers in design and does not claim that every dependency is ESM. This graph
and byte audit is not a separate React/browser behavioral test or benchmark rerun.
