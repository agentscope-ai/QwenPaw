# Console UI Policy Rollout

The [Console instructions](../../AGENTS.md) and [UI Skill](../../../.agents/skills/qwenpaw-console-ui/SKILL.md) turn the existing [Design Language](../../../design.md) into a contribution and review workflow. This rollout does not modify any existing page or migrate legacy icon references.

- [x] Publish the repository Skill and link it from the Console instructions, contributor guides, and PR workflow.
- [x] Verify locally that the icon gate rejects new known non-Lucide imports without blocking unchanged production references, formatting, tests, or pure renames.
- [ ] Have a repository maintainer require `Frontend Summary` on the protected target branches, require Console and policy-owner review, and check bypass settings.
- [ ] Use a passing PR and a PR with a new prohibited Console import to confirm that the required check actually prevents the failing PR from merging. Verify that missing UI evidence is handled in review.
- [ ] Run a separate `SettingsDrawer` pilot for narrow layouts, focus restoration, and interrupted opening and closing. Record the baseline before choosing a fix.

The automated rule covers known prohibited package references in changed production files under `console/src/` on ready PRs. After committing your changes locally, run `npm run verify:ui-icons -- <base> [<target>]` from `console/`; the target defaults to `HEAD`. The check compares Git commits, not uncommitted files. In CI its result is included in `Frontend Summary`.

For string-literal `import()` and `require()` calls, the check counts calls by module specifier and call kind. It does not track which members are used from an existing call.

Review still owns design quality and cases an import check cannot identify, such as emoji used as icons, inline glyphs, or misuse of existing wrappers. A green check does not replace that review.

When configuring required review, include both Console changes and policy changes: `design.md`, the repository Skill, the PR template, and the frontend workflow and verifier. Use the actual repository team's ownership and restrict bypasses before calling the policy enforced.
