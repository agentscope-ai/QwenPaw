# Console community pilot

Start with the [worksheet](contributing.md). These are practice cases. Check the target branch and ask the maintainer about open work before claiming one. Reproduce first. If already covered, report the test or evidence and stop. Use synthetic data and the existing test runner in console. No account or private design reference is needed.

## Reproduce the baseline

Record the exact revision containing this guide or the revision and documentation patch supplied by the maintainer. Check the linked source and existing tests there. If any prerequisite is missing, report it before editing. With repository dependencies installed, run the baseline from `console/` using `npm run test:run -- src/components/InlineHelp/index.test.tsx src/components/PageShell/PageShell.test.tsx`. This baseline does not verify new scenarios.

## Nested headings · test only

In [PageShell tests](../../console/src/components/PageShell/PageShell.test.tsx), compare the single compatibility shell and the nested shell cases. Render two nested compatibility shells with distinct titles and a focusable child. Check a single accessible level-one heading with the outer name, preserved child content and reachable child action. Run the existing cases too. Keep changes in the test file. If the behavior differs, attach the failing observation and seek a decision before changing shared layout.

## Help on focus · test only

In [InlineHelp tests](../../console/src/components/InlineHelp/index.test.tsx), reach a labelled help trigger by keyboard without pressing Enter or clicking. Check that the explanation is available and the associated field stays inactive. Move focus away, allow the dismissal delay and check the explanation closes. Tab back in reverse order and check reopening. Compare the inline trigger and the existing parent Escape case. Verify the first Escape dismisses help and the next reaches the parent. Record any difference between simulated focus and a real keyboard. Keep production behavior unchanged.

## Search intent · evidence only

Compare [installed plugins](../../console/src/pages/Settings/PluginManager/components/InstalledPluginList.tsx) and [market search](../../console/src/pages/Settings/PluginManager/components/MarketPluginList.tsx). With mocked data, type a term, submit, edit it, then clear it. Record the visible term, applied query, results and requests at each step. Distinguish local filtering from remote submission. Include narrow keyboard use, failure and retry. Propose copy only if the active query is unclear. Do not change the search contract.

For each case, report the target revision, steps, expected and observed results, adjacent regression, untested states and rollback in the [review worksheet](contributing.md). No implementation approval is implied.

## Starter tasks

These are unassigned exercises. Pick one after checking current work. Use public repository assets and synthetic data. Do not require a private prototype, service account or live mutation. Use [one review record](contributing.md#one-task-through-review).

| Task | Reproduce and limit | Done when | Deliberate counterexample |
| --- | --- | --- | --- |
| Entry parity · tests | Extend the [entry probe](../../console/scripts/design-system/entry-layout.cjs) to one uncovered settings pair such as Skills and its agent-skills alias. Use fake data. | Check final URL, visible title, one accessible H1 and reachable first control at 390 and 1440. | A second heading must fail even if its text matches. |
| Theme reaction · browser tests | Extend [layout checks](../../console/scripts/design-system/layout.cjs) from Channels to one skill card. Include its menu. | In light, dark and custom accent, compare the computed border against a probe inside the card. Restore the theme and verify menu isolation. | Pinning black should fail. A passive body can keep its default cursor. |
| Copy recovery · component tests | Start from [CopyableValue](../../console/src/components/interaction/CopyableValue.test.tsx). Use a deferred clipboard mock with two public fixture IDs. | Changing the target before resolution cannot transfer success or error to the next value. Check the full copied string. | Keep the visible label identical and change only the value. |
| Visible language · locale tests | Inspect one localized system control including its label, placeholder and error. Switch locale with isolated data. | The accessible name and recovery action use the selected locale, including at narrow width. | Preserve a provider's English name or a user-authored description. |

If the example already passes, submit a missing regression assertion only when it would detect a demonstrated mutation. Otherwise mark it covered. Revert a trial by removing its isolated test or caller change, preserving existing coverage.
