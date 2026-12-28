# Console governance and community contributions

Start with the [contribution guide](../../CONTRIBUTING.md), [design language](../../design.md#console-change-decisions) and [component catalog](components.md). These files and the target revision's source and tests are sufficient. No private design archive, AI account, local instructions or installed skill is required.

For [Console Design System v1.5](../../design.md#console-design-system-v15), run the applicable [local checks](checks.md), check [component ownership](components.md#pattern-ownership) and carry the applicable [review cases](visual-review.md) into the contribution. Link the relevant call site and describe the difference in the existing issue or PR.

[Start a bounded contribution](pilot.md#starter-tasks) · [Run local checks](checks.md#decision-gates) · [Find verified consumers](components.md#verified-controls) · [Check combined states](../../design.md#card-state-combinations)

## Two workstreams, one acceptance decision

| Workstream | Question | Evidence and owner |
| --- | --- | --- |
| A. Experience | Can the user identify the target, finish the task and recover? | The contributor maps every affected entry and retained action, then demonstrates the changed path. A design reviewer checks hierarchy, feedback, accessibility and fidelity. |
| B. Engineering | Which behavior is safe to share? | The contributor lists actual consumers, state owners and failure boundaries. A component reviewer checks contracts, adjacent consumers, tests and rollback. |

The maintainer records a decision and unresolved gaps for each applicable stream. For a small fix, one reviewer may cover both. A screenshot cannot establish scope or permissions. A test passing cannot establish legibility.

## Participation and decision rights

1. Check existing issues and plans. Claim one bounded task following the contribution guide. Name the owner, dependencies, target revision and overlapping files. Coordinate shared edits with their maintainer.
2. Pick a contribution path below. Record the decision on the issue. Keep a design proposal and its implementation traceable to each other.
3. Use the [task and review worksheets](contributing.md). Demonstrate the relevant cases in the [quality gates](../../design.md#implementation-quality-gates). Describe evidence gaps honestly. Never use a real account for mutation tests.
4. Review A and B together. When a reviewer finds a regression, return the failed case to its owner, then repeat that case and the affected adjacent checks. A maintainer decides readiness under repository policy.
5. After acceptance, update affected component documentation and tests alongside the change. Promote only proven cross-page behavior into the design language. Keep local exceptions documented with their owner, reason and removal condition.

| Path | Contributor scope | Decision before implementation |
| --- | --- | --- |
| Evidence or bounded fix | Reproduce a gap, improve a test or restore established behavior | Existing expected behavior and a reproducible case suffice. No new mockup for an unchanged interaction. |
| Implement an accepted design | Build a named flow against the agreed states | Link the accepted version. Reopen only the decisions affected by a discrepancy. |
| Design and implement a page | Propose the task flow and visual hierarchy independently | Get a maintainer decision on the interaction, retained capabilities and recovery path before coding. |
| Change a shared pattern | Propose a component contract or system rule | Review at least two actual consumers, differences, migration and rollback with the owning maintainer. Escalate any change to permissions, defaults, data scope or API separately. |

## Visual baseline

Use the applicable [review cases](visual-review.md) on the target revision with its actual permissions and data contract.

## First contributions

Use the [pilot cases](pilot.md) to practice a bounded change. Check the [control guide](../../design.md#control-choice-and-feedback) and the target revision before claiming a case. A maintainer confirms availability and overlap.

## Rollout and stewardship

- **Foundation.** Keep an entry and asset inventory. Refresh changed routes and consumers only. Rank blocked tasks, unsafe scope and failed recovery ahead of polish.
- **Component documentation.** Verify actual callers and record where reuse stops applying.
- **Community pilot.** Offer independent, reproducible tasks. Try the worksheet from a fresh checkout. A contributor should be able to locate the entry, preserve capabilities, explain state ownership and propose observable checks without private context.
- **Expansion.** Open additional tasks only when their prerequisites are available on the target branch. At each milestone review critical task failures, regressions in shared consumers, duplicate implementations, unresolved exceptions and reverts. Record the tested revision and denominator for counts.

Possible first tasks include testing one accessible title under nested shells, keyboard-only help and the difference between empty and filtered service lists. Reproduce first. Close duplicates and already-covered cases. These examples are not open assignments.

Try the [model configuration exercise](model-exercise.md) before taking on a live page. It includes a synthetic dataset and reviewer probes. The example is a training aid, not a required layout.
