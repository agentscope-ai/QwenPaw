# Console contribution worksheets

Use the existing [issue types](../ISSUE_TEMPLATE/) and [pull request template](../PULL_REQUEST_TEMPLATE.md). Copy the relevant fields into the existing sections. Follow [CONTRIBUTING](../../CONTRIBUTING.md) for claim, checks, title and commit conventions.

For changed controls, use the [control guide](../../design.md#control-choice-and-feedback). Add one line to the relevant section with a comparable page, the commit point, a justified difference and recovery after failure. For a removed action include the replacement path. For numeric values include bounds, unit, step, reset and special values. Skip unrelated checks.

## Issue or design brief

- **Task and baseline** — user, object, intended outcome, revision, direct and embedded entry, role, locale and safe sample data.
- **Scope** — current obstacle and reproduction, retained capabilities, exclusions, dependencies, owner, overlapping files and contribution path.
- **A. Experience** — describe what stays visible, moves or disappears and how to find it again. For each affected action name the trigger, feedback, exit, focus target and recovery. Supply a walkthrough or interactive mockup for changed behavior. Include a narrow layout and a non-happy path.
- **B. Engineering** — identify existing components and real callers by path. State who owns selection, drafts, persisted values, requests and permissions. Give a concrete reason for any new primitive, plus a counterexample where sharing would break behavior.
- **Acceptance** — give observable outcomes for success, cancellation, failure and retry. Identify adjacent entries, tests, evidence gaps and a bounded rollback.
- **Decision** — reviewer, date, baseline, accepted scope, changes requested or blocked condition. Record any approved exception. A design decision alone grants no write or release permission.

## Example of a bounded task

**Keyboard access to help.** Check the current InlineHelp tests first. Reproduce using only Tab, focus departure and Escape in both trigger variants. Verify the parent action never fires while invoking help. Record the actual dismissal and focus behavior. If already covered, report the evidence and stop. Otherwise propose a focused test. Leave page-specific popovers and global styles unchanged. A component behavior change needs its own impact review.

## Pull request supplement

Keep the exact headings `## Description` and `## Evidence` from the template.

- Under **Description**, link the issue and decision, explain user impact and exclusions, name affected consumers and identify the smallest safe rollback.
- Under **Evidence**, distinguish static inspection, mock demonstrations and product tests. Give commands, outcomes and omitted checks with reasons. Compare the same entry, dataset, role, viewport, theme and locale. Include keyboard and touch observations when relevant. For a test-only change provide the actual test result.
- Use sanitized fixtures. Remove credentials, private conversations, internal URLs and local paths from public artifacts. Intercept writes or use an isolated disposable environment.

## Review record

| Check | Pass, changes requested, blocked or N/A | Evidence, owner and next action |
| --- | --- | --- |
| A. Task completion and visual fidelity | | |
| B. State integrity and consumer regressions | | |
| Outstanding risk and rollback | | |

An untested case stays unverified. Explain every N/A. A reviewer should be able to repeat the decisive case without contacting the author.

## What the task owner supplies before handoff

Give the contributor a repeatable starting state. For each relevant capability identify the actor, object, permitted action, source of truth and behavior when authority is unknown. Point to a test or API contract for rejected requests and ambiguous results. Name the target revision, route, sanitized fixture, viewport and theme for the comparison. If a fact is missing, state who must confirm it and what decision it blocks. Proceed with independent layout work when possible.

For an example, see the [model configuration exercise](model-exercise.md). It separates verified source behavior, a suggested walkthrough and unverified product evidence.

## Accepting a collection design

For layout changes, identify the [existing owner](components.md#layout-integration) and compare an adjacent consumer in the same host. Attach [cross-page evidence](visual-review.md#cross-page-checks) for affected paths.

Use the [review cases](visual-review.md) for affected controls. Supply matching card and list states with the same fixtures, a normal item beside a failure, a narrow view and an open menu. Show what appears on the first scan, what moved into details, how to leave and where focus returns. State which alternative was rejected and why. Record separate outcomes for visual quality, task completion and implementation readiness. A working prototype may still need visual revision.

## Comparing independent design proposals

Freeze a small task fixture and a realistic scale fixture separately. Specify what a count means, which items can be selected, and what happens when an action affects an existing reference. Distinguish a known rule from an open decision. Exercise at least one group with multiple variants, long labels and a partially configured state where applicable.

Use the same host width, data, locale and starting state. Keep original proposals separate from later refinements. Score visual hierarchy, density, theme clarity, compact layout and action discovery from anonymized captures. Include failure and modal states. Check for raw icon placeholders, wrapped action labels and weak selected states. Verify behavior independently by replaying tasks and checking persisted or simulated outcomes. A visual preference cannot resolve an authority, destructive action or data integrity question.

## Local design evidence

For affected Console changes include [check results](checks.md) in the existing PR evidence section. Use one line per shared cause or exception.

| Base and routes | Check or observed action | Result and intentional differences | Missing evidence and owner |
| --- | --- | --- | --- |
| Revision, host, width, state | Dependency, visual token, interaction or recovery | Before and after, selector and reason for an exception | Next reproducible action |

For an editor show the deepest changed state and a failure or exit. Redact real identifiers, credentials and private content. Report synthetic requests separately from persistence.

## Whole-page coverage

Reuse the inventory. Add a row per user path in the existing brief, including secondary views and recovery. For a local fix include only affected paths. Update these same rows during review.

| Path and state | Change, retain or defer with reason | [Current caller](components.md#verified-controls) and exception | Owner, commit point and recovery | Evidence or gap |
| --- | --- | --- | --- | --- |
| Example · delete from a compact row | Change confirmation only | Management row, no execute action | Caller restores order on rejection | Cancel sends zero writes. Check neighbor focus on success. |

Separate visual comparison, keyboard and touch evidence, intercepted requests and real persistence. Name deferred paths and avoid claiming whole-page completion for a partial delivery. A new contributor should be able to replay the case from the repository and safe example data alone.

## One task through review

A maintainer names the user task, affected hosts, baseline and out-of-scope behavior in the existing brief. Check ownership before starting. Use a [starter task](pilot.md#starter-tasks) or provide a synthetic reproduction with expected and prohibited outcomes. One owner consolidates feedback for the same revision.

In the existing evidence section record the A result (target, action, outcome, recovery), B boundary (source, consumer, counterexample), baseline and candidate, commands and outcomes, missing checks and rollback. State whether the component catalog needs an update and why. Never attach user records, secrets or personal paths.

Reviewers reproduce one negative case and one valid neighbor. Verify the actual diff against the stated scope. Return one list of blocking defects and separate suggestions. After corrections repeat the affected checks and adjacent controls. A changed shared contract needs both consumers checked again. Record first-pass acceptance, avoidable correction rounds, product decisions and any lost capability separately. A successful example does not authorize merging.
