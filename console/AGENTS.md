# QwenPaw Console Instructions

Before designing, changing, or reviewing Console UI, read the [Console UI Skill](../.agents/skills/qwenpaw-console-ui/SKILL.md) and the relevant sections of the [QwenPaw Design Language](../design.md). In Codex, use `$qwenpaw-console-ui` explicitly if it was not selected. These instructions cover Console Web and shared desktop UI, not the website or plugin-owned UI.

- Reuse the Console's semantic theme tokens and existing accessible components. Use `lucide-react` for product UI icons; do not use emoji or custom SVG as substitute icons. Preserve user content and existing plugin-host compatibility.
- Reuse existing packages for gestures and animation. Feedback must be immediate, applicable transitions interruptible, and essential actions available by keyboard and with reduced motion.
- Put the actual validation in the PR's `Evidence` section. Provide screenshots for visual changes, recordings for interaction or motion changes, and focused tests for deterministic regressions. List applicable cases that were not verified. Reviewers should request missing evidence before approving.
