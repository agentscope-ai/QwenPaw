---
name: qwenpaw-console-ui
description: Design, implement, or review QwenPaw Console UI and UX in console/ (Web and desktop), including layouts, components, styles, responsive behavior, gestures, and visual accessibility. Not for the website, plugin-owned UI, or changes with no user-facing impact.
---

# QwenPaw Console UI

[QwenPaw Design Language](../../../design.md) is the source of truth. Read the relevant sections and the [implementation quality gates](../../../design.md#implementation-quality-gates). Use the scoped [Console instructions](../../../console/AGENTS.md) even when starting at the repository root.

## Design and Implement

1. Identify the user task, the affected route or component, and how to reproduce the problem. For a redesign, inspect the current rendered experience and representative content before proposing a layout. Keep focused fixes local.
2. Check `console/src/components/interaction/`, the nearest existing page pattern, and `console/src/styles/tokens.css` before adding anything shared. Give the primary task a clear entry point. Use active semantic theme tokens instead of hardcoded brand colors; preserve light, dark, and custom themes. Avoid decorative containers or copy that competes with the task.
3. Use `lucide-react` for product UI icons, never emoji or hand-drawn SVG as substitute icons. Do not strip emoji from user content or remove legacy plugin-host compatibility. Give icon-only actions a contextual accessible name and help on hover and focus when needed.
4. Reuse shared controls such as `SettingsDrawer`, `BottomSheet`, and `PressFeedback`. Use installed primitives such as `motion`, `vaul`, or `@dnd-kit` when the interaction needs them; do not implement new gesture or animation engines. Show press feedback immediately without committing on press. Keep gestures attached to the pointer and start a reversed transition from its current visible state. Keep normal activation, dismissal, focus, and keyboard alternatives available without waiting for motion. The latest user intent wins when requests overlap.

## Verify the Changed Behavior

| Change                     | Check                                                                                                                                                                                                                              | Evidence                                                                                                  |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| Layout or styling          | Inspect applicable viewport and theme changes. For a page or shell redesign, use the design matrix (375, 768, and 1280 CSS px, zoom, long copy, and relevant themes). Look for clipped content, overflow, and unreachable actions. | Screenshot; before and after for a visual fix when practical.                                             |
| Form, list, or async state | Exercise applicable loading, empty, error, and retry states. Check that failed saves preserve attempted input and stale results cannot take over. For session switches, test A to B to A with B resolving last.                    | Reproduction steps and a focused regression test for deterministic state; capture visibly changed states. |
| Overlay or motion          | Open, close before settling, and immediately reopen when reversal applies. Check for jumps, leftover backdrops, swallowed input, Escape, focus restoration, and reduced-motion behavior.                                           | Recording of the affected interaction.                                                                    |
| Drag or resize             | Try slow movement, a flick where supported, reversal, and cancellation. Verify no jump on grab and a keyboard alternative for essential actions.                                                                                   | Recording plus the keyboard result.                                                                       |

For an implementation, put the route, checks run, outcomes, and unverified cases in the PR's `Evidence` section. A screenshot does not prove an interaction. For a review, repeat the applicable checks against the current diff, prioritize reproducible defects, and call out missing evidence; never present an untested state as passed.
