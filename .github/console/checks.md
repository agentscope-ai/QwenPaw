# Design System v1.5 local checks

Use the existing Console development dependencies. Run from `console/`. Frontend Tests runs these commands in an advisory job separate from the default lint task. All compare or observe files without rewriting product code.

## Decision gates

From the repository root with Console development dependencies installed, set `DS_BASE` to the full pre-change commit (working tree) or merge base (committed change). Example for a shell with an existing local target ref:

```sh
export DS_BASE="$(git merge-base HEAD dev/uiux-console-governance)"
node .github/console/verify.mjs
```

Check the resolved hash first. On the target branch after committing, supply the earlier commit explicitly. A comparison to the candidate itself cannot establish coverage. In a shallow checkout provide the necessary history. Missing refs and failed children stop the runner. No install or build is performed.

| When | Required evidence for the stated scope | Decision |
| --- | --- | --- |
| During editing | [Fast runner](verify.mjs) runs rule tests first, then design and visible-copy deltas against the same commit. Type-check TS changes and run affected tests separately. | Fix nonzero exits. Group review findings by root cause and record a valid adjacent example. Zero inspected files means no matching input. |
| Before review | For a shared change exercise two consumers, one exception and the failed path. Run the applicable browser checks below. | Fail on wrong target, lost capability, duplicate mutation or unreachable recovery. Compare the rendered result manually for hierarchy and intent. |
| Before a baseline | Run the full suite, count expected failures separately and compare the same candidate across the route matrix. | Record omitted scenarios, owner, rollback and any explicitly accepted exceptions. A subset cannot certify full coverage. |

[Copy check](copy-check.mjs) uses the Console TypeScript parser. It checks added direct JSX text and literals, placeholder, title, aria-label, alt and direct toast/message/notification calls in source files. Common standalone English and Chinese command literals block, including attributes except alt. Other language-bearing literals require review. Keep provider names, identifiers and upstream content intact. Translate system copy through existing locale keys. The check ignores JSX pre/code examples and test files. It does not resolve aliases, arbitrary expressions, runtime strings or translations. Repeat the affected path in a second language. Findings omit literal values. [Tests](copy-check.test.mjs) include valid neighbors and duplicated occurrences.

**Advisory CI.** [Frontend Tests](../workflows/frontend-tests.yml) keeps its existing push filters, PR gates and required summary. Eligible PRs touching Console, the MCP frontend, the design contract, Console skill or contribution assets also run the trial. Inspect individual step outcomes in the summary. A skipped required stage, timeout or missing report leaves evidence outstanding. A green Frontend Summary alone says nothing about this trial.

Only changes confined to `AGENTS.md`, `design.md` and Markdown under `.github/console/` or `.agents/skills/console-uiux/` qualify for the docs trial. Both jobs use the target policy to check the complete diff. Keep static replay, self-tests and human review. Skip types and browser suites together, recording each as skipped. Mixed changes, bootstrap and older policies retain the full trial.

### Advisory priorities

| Tier | Evidence and examples | Decision |
| --- | --- | --- |
| P0 | Invalid comparison, missing trusted runner, missing or cancelled stage, failed rule tests, new static error, failed types, route matrix failure or protection delta | HOLD. Restore missing evidence or fix the error. A maintainer must review any protection change separately. |
| P1 | Completed card or existing layout suite reports failure, e.g. wrong hover, B1 state or compact layout | REVIEW. Reproduce with the same host, state and theme. Escalate lost access or unusable controls to P0. |
| P2 | New design or copy review counts, contract edits, intent, information hierarchy and appropriate reuse | Review grouped causes and a legitimate adjacent case. A zero count cannot approve visual quality. |

The mixed 22-pair matrix also checks shared search and view controls. An unclassified failure there takes the higher P0 priority until triage. A required P1 step that never ran is missing evidence. P0 takes precedence over REVIEW. AUTOMATED CHECKS CLEAR covers recorded checks only.

### Baseline and review ownership

1. [Comparison policy](baseline.mjs) measures a PR from its merge base. Load policy, static runner, lockfile and probes from the event target SHA, even when the branch forked earlier. For pushes use the before-SHA. Reject missing, zero, self and substituted comparisons. Only a reviewed target with compatible evidence can supply the next comparison.
   - **BOOTSTRAP** applies only when the readable target and merge base lack the policy, the target workflow has no design verdict, the candidate introduces the policy and the full candidate-only trial succeeds. The advisory job records a warning and summary without failing. There is no independent decision. Maintainer review is required.
   - An unreadable revision, missing policy after adoption, incomplete trial evidence or invalid target decision still fails the advisory job. A target policy's P0 HOLD remains a failure.
2. Replay static checks against candidate source using a disposable Git index. Run the candidate checks separately. Report target review counts. Render candidate pages and plugin assets with target probes. Exercise proposed probe changes separately, including a negative and a valid neighbor.
3. A fresh runner reads the target decision script and examines the Git diff and stage outputs. It runs no candidate scripts. Protected changes include checks, workflow, test setup, dependencies, TypeScript config, ownership rules and selected test exemptions or removed assertions. Detection is heuristic. Inspect aliases, indirect test changes and deleted coverage manually.
4. For a protection change record why it is necessary, the exact target and candidate, old and new outcomes, counterexample, affected consumers and reviewer. Prefer a separate guard change. No inline exception or baseline regeneration clears HOLD. A legitimate change keeps its advisory notice for that revision.
5. The same repository still supplies the workflow, and the trial runner executes candidate code. A modified workflow can omit a job or misreport outputs. Before enforcement require independent ownership review of workflow, guard and policy paths and a required check controlled outside the candidate branch. No remote protections, owner identities or approval bypasses are configured here.

## Coverage and gaps

| Reproducible from console/ | What is actually asserted | Still needs evidence |
| --- | --- | --- |
| `npm run check:layout -- --matrix-only` | [22 route pairs](../../console/scripts/design-system/matrix.cjs) at 390 (touch), 1440, 1920 and 2560. Final path, unique accessible H1, visible title, content marker, overflow and paired geometry. At 390px in Settings, Security and Scheduled Tasks show the selected page name in the mobile picker. Verify that label and the content inset separately. Search in Skills, Skill Pool, Tools and Market checks name, height and 16px glyph with 2px stroke. First three check view selection and compact visibility. | Additional aliases, real keyboard and search behavior, dates and asynchronous feedback |
| `npm run check:layout -- --cards-only` | [Card targets](../../console/scripts/design-system/card-states.cjs) in eight pairs at 1440. Light, dark and custom accent. Check all four hover edges against resolved theme color and cursor on actionable targets. Keep passive plugin body distinct. | Other surfaces, keyboard order, high contrast and non-pointer use |
| `npm run check:layout -- --entries-only` | [Entry pairs](../../console/scripts/design-system/entry-layout.cjs) for Import, Backup, Voice and Environments. URL, unique accessible heading equal to current title, geometry at 390/1440/1920/2560. | Other aliases, deep links and secondary dialogs |
| `npm run check:layout` | [Wide probe](../../console/scripts/design-system/layout.cjs) includes both Channel groups, checking cursor and resolved accent border after hover. | Non-clickable bodies, nested controls and other card families under custom accents |
| `--runtime-only`, `--tasks-only`, `--mobile-only`, `--states-only` passed individually to the same command after `--` | [Runtime](../../console/scripts/design-system/runtime-layout.cjs), [tasks](../../console/scripts/design-system/tasks.cjs), [mobile](../../console/scripts/design-system/mobile.cjs), [states](../../console/scripts/design-system/states.cjs) | Real screen readers, persistence, network failure and external side effects |

Run both dedicated commands alongside the original layout suite. General uses two paths into one host. At 390 the direct rail reserves 56px, so compare insets within each host. Keep distinct compact control sizes where required. The probes inject a second H1, an oversized search box, a black right edge and a missing pointer, then restore the original states. Update the pair list and count when registering destinations. Keep secrets, private captures and machine paths out of fixtures.

**Regression coverage.** [Skills import](../../console/src/pages/Agent/Skills/useSkills.paths.test.ts) covers empty task IDs and cancellation while starting with normal assertions. Keep cross-device idempotency, global timezone write ordering and identical-ID recreation without a generation key as API risks. Treat real installation, import, restore and native-language review as distinct checks.

## During development

1. Choose a revision that precedes the work. For uncommitted work the default is HEAD. For committed changes set `DS_BASE` to the merge base with the target branch. Record the resolved revision printed by the command. Use the same revision before and after, especially in a shared workspace.
2. Run `npm run check:types` before and after TS changes. This checks both TypeScript projects without emitting files. Record inherited diagnostics by file, code and affected expression. Fix new diagnostics, including those in other consumers. Report unresolved baseline failures separately and never claim a clean check while they remain. Run `npm run check:design`. See `npm run check:design -- --all` for every location. Fix errors first. Group review prompts by consumer and intended behavior. Provide one example and reason per shared cause.
3. For changes affecting the layouts below run `npm run check:layout`. For other hosts or visual states use the [rendered matrix](../../design.md#rendered-experience-matrix). Include comparable captures from the actual application.
4. When changing a rule run `npm run test:design`. Keep a failing example and a legitimate adjacent example. Include the [evidence record](contributing.md#local-design-evidence).

## What the result means

| Result | Coverage | Response |
| --- | --- | --- |
| Error | New dependencies on page modules from interaction, PageHeader, PageShell or InlineHelp. Pages may import shared controls. New references from one page to another page's private CSS or LESS module. Parse errors. | Correct ownership or fix the parser problem. A missing baseline also fails the command. |
| Review | Literal spacing, radii, shadows and color forms in CSS or LESS. Selected JSX controls including numeric inputs, tooltips, drawers and modals. | Compare with the [catalog](components.md#editor-and-control-defaults). Use a semantic token where appropriate. For a difference record file, selector or field, rationale and verification. |
| Inherited | A matching finding still exists in the same changed file at the chosen revision. | Inspect it if the task touches that behavior. Keep unrelated cleanup separate. |
| Manual | Intent, permissions, long content, nested editors, keyboard and pointer access, errors, persistence and visual hierarchy. | Demonstrate the affected states. Record gaps and the next check. |

The standalone ESLint pass and LESS parser inspect changed and untracked source files under `console/src` (JS, JSX, TS, TSX, CSS and LESS). Tests, deleted files and non-regular files are excluded. Renames are assessed at the new path. Under Agent, Control and Settings each immediate subfolder is a page. Elsewhere the first folder under pages owns the page. Paths resolve relative and `@/` literal references. Computed paths, transitive re-exports, JS style objects, generated CSS, indirect component aliases and identical findings moved within the same file need human review. A diagnostic is matched by file, rule and target, control name or selector/declaration, counting duplicates. No blanket ignores or baseline regeneration. Review exceptions with the next affected change.

The summary groups review occurrences by property family, with file counts, distinct declarations and a frequent example. `--all` keeps every location, including `matched-fallback` for spacing values composed solely of zero and existing scale tokens with exact default fallbacks. Raw groups include these matches. Review totals exclude them. A literal equal to a token, a different fallback, arithmetic or an unknown variable still needs review. Errors always print individually.

## On-demand regression

The four shared directories in the error table must not import a page in scripts or styles. Local literal LESS/CSS imports include relative paths, `@/`, `(reference)` and `url(...)`. Parsing loads no dependencies. In these directories and the settings and management page groups listed in [the rule](../../console/scripts/design-system/rules.mjs), new runtime imports of `@ant-design/icons` or its subpaths are errors. Named imports and re-exports count by original symbol. Literal dynamic imports (including template strings without expressions), unshadowed require calls and namespace imports count by module. Pure types, antd controls and Lucide remain valid. Check other libraries, computed sources, brand assets and wrapper ownership manually. See the [positive and negative cases](../../console/scripts/design-system/rules.cases.mjs). Guard changes still need maintainer review.

For nested-title changes run [drafts](../../console/scripts/design-system/drafts.cjs) separately from the matrix. From console/ point the probe at an isolated matching Vite revision with synthetic responses. Use the same Chrome, locale and fonts on both revisions. Choose a fresh directory under an existing parent each time. With no DS_SNAPSHOTS the probe only checks behavior.

```sh
DS_ORIGIN=http://127.0.0.1:5432 DS_CHANNEL=chrome DS_SNAPSHOTS=./drafts-after npm run check:layout -- --drafts-only
```

This optional run checks direct and settings entries in Chinese at 1440 light and 390 dark, link actionability, horizontal overflow, a single accessible H1 and a descriptive H2 in drafts, questions and articles. It injects and removes a duplicate H1 and verifies recovery. Inspect the local images for title hierarchy. This does not test publication, account authorization, real touch or other subviews. Record the route, revision, fixture, result and any missing comparison.

## Wide layout probe

Use a running Vite development server. The default is `http://localhost:5175`. Set `DS_ORIGIN` to a loopback HTTP origin with an explicit port if needed. Use Playwright with Chromium, or set `DS_CHANNEL=chrome` for installed Chrome. If Playwright is already available, set `DS_PLAYWRIGHT` to its absolute package directory or use normal Node resolution. An optional isolated setup from `console/` on POSIX with installed Chrome is:

```sh
npm install --prefix ../.tmp/ds-browser --no-save --no-package-lock playwright@1.56.1
DS_PLAYWRIGHT="$PWD/../.tmp/ds-browser/node_modules/playwright" DS_CHANNEL=chrome npm run check:layout
```

On PowerShell set the same variables with `$env:DS_PLAYWRIGHT = (Resolve-Path ../.tmp/ds-browser/node_modules/playwright).Path` and `$env:DS_CHANNEL = "chrome"`. Use a compatible installed package if the example version is unavailable.

The probe uses a fresh context, synthetic API responses and a local asset allowlist. It blocks writes, unknown APIs, external traffic, service workers and WebSockets. A missing fixture or changed development class name requires investigation. Never disable interception to obtain a pass.

| Page | Routes | Content cap |
| --- | --- | --- |
| ACP | /acp and /settings/acp | 1200 CSS px |
| Channels | /channels and /settings/channels | 1200 CSS px |
| General | /settings and /settings/general (same host, default and explicit) | 1040 CSS px |

At 1920 × 1080 and 2560 × 1440 the output records horizontal bounds as left coordinate and width. Check host centering, header and section alignment, toolbar or first card, trailing control containment, paired entry alignment and horizontal overflow. A temporary 2174px minimum on the embedded ACP toolbar must fail at 2560 and recover on removal. The script only changes the isolated browser DOM. Keyboard behavior, real saves and other unmeasured states require separate evidence.

## Task layouts

`npm run check:layout` also covers Heartbeat and Cron Jobs. Run `npm run check:layout -- --tasks-only` for that subset. Use the same Playwright settings as above. Both direct and settings routes run at widths 375, 767, 768, 769, 1024, 1440, 1920 and 2560. Check for inner table, preset and page overflow, visible targets, wide centering across hosts and the compact time control on the page and in the editor. The layout cap is 1040 for Heartbeat and 1200 for the task toolbar. Maintain a failing example by testing an oversized time wheel and an 840px table in a narrower frame when extending the probe. Manually inspect disabled, advanced, error and calendar views. A synthetic schedule does not demonstrate delivery.

## Control state probe

Run `npm run check:layout -- --states-only` with the same local Playwright and development origin settings as the wide probe. The full layout run includes this check. It uses intercepted fixtures and ephemeral browser storage. It checks the [state contract](../../design.md#control-state-colors) across light, dark, a high-luminance accent and a return to defaults. A temporary white track must fail the pixel check and pass after removal. Report keyboard focus, adjacent boundaries and any untested states separately. Run `npm run test:design` when changing the static rule for page-level state overrides.
