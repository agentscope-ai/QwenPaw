# QwenPaw Design Language

> Quiet surfaces. Precise structure. Orange with purpose. Motion that follows intent.

This document defines QwenPaw's visual identity, interaction language, and implementation quality gates across the product. It guides reusable components and future design decisions; feature requirements, page layouts, and implementation progress belong in their respective workspace documents. Complete the [implementation quality gates](#implementation-quality-gates) to verify that an implementation preserves this language in real states and interactions.

## Character and principles

QwenPaw should feel calm, capable, and carefully made, with the clarity of a professional instrument and the responsiveness of an object in your hand. Its identity comes from warm neutral surfaces, deliberate typography, and a recognizable orange accent.

- **Clarity:** make content, available actions, and current state immediately understandable.
- **Precision:** align edges, baselines, spacing, and optical centers. Every visible layer needs a purpose.
- **Restraint:** concentrate emphasis on the current task. Quiet surroundings make a meaningful detail more effective.
- **Continuity:** preserve the relationship between an action, its source, and its result.
- **Agency:** respond immediately, allow interruption, and keep navigation and dismissal predictable.
- **Consistency:** reuse the same visual and physical behavior for the same meaning.
- **Proportionality:** match visual weight and implementation scope to the user impact. A routine recoverable state should not become a new focal surface.

Apple informs hierarchy, materials, typography, and direct manipulation. Rare UI informs the craft of individual interactions. QwenPaw translates these references into its own orange identity and shared component vocabulary.

### Context-specific expression

QwenPaw should be recognizable without turning every page into the same template. Begin with the page's primary user task, information shape, and risk; then express those needs through the shared language above.

- Give each page one dominant task and one clear visual entry point. Supporting regions stay quieter unless their state requires attention.
- Spend distinctiveness on one meaningful composition or interaction. Repeating glow, tilt, stagger, oversized type, or identical cards across a page weakens hierarchy.
- Do not add an eyebrow, badge, metric, illustration, gradient, or container unless it communicates structure, state, or affordance.
- Prefer the product's real terminology and representative content. Placeholder marketing language and fabricated metrics make an operational interface less trustworthy.
- Adapt shared patterns to the content while preserving tokens, control behavior, and accessibility. A page may be distinctive; it must not create a parallel design system.
- When an established QwenPaw pattern already solves the task, reuse it. Novelty must improve comprehension, continuity, or control rather than merely make the page look different.

## Color and brand identity

**QwenPaw's default brand orange is `#FF7F16` (RGB 255, 127, 22).** QwenPaw supports custom themes: this color defines the built-in identity, not a mandatory runtime UI color. Use the active theme's accent consistently for primary emphasis, selected states, active controls, and restrained interaction highlights. Do not introduce a competing decorative accent palette.

The following values reflect the built-in theme in the active workspace's `console/src/styles/tokens.css`. Components must consume semantic tokens instead of repeating literal hex values. Theme overrides remain authoritative at runtime.

| Role            | Token                  | Light theme              | Dark theme           |
| --------------- | ---------------------- | ------------------------ | -------------------- |
| Primary accent  | `--app-accent`         | `#FF7F16`                | `#FF9D4D`            |
| Hover accent    | `--app-accent-hover`   | `#FF9D4D`                | `#FF9D4D`            |
| Canvas          | `--app-bg`             | `#F9F8F4`                | `#141414`            |
| Content surface | `--app-surface`        | `#FFFFFF`                | `#1F1F1F`            |
| Subtle surface  | `--app-surface-subtle` | `#FAF9F7`                | `#1A1A1A`            |
| Raised surface  | `--app-surface-raised` | `#FFFFFF`                | `#262626`            |
| Default border  | `--app-border`         | `#EAE8E7`                | White at 12% opacity |
| Primary text    | `--app-text`           | `#141413` at 88% opacity | White at 85% opacity |
| Secondary text  | `--app-text-secondary` | `#141413` at 58% opacity | White at 65% opacity |

`#FF9D4D` (RGB 255, 157, 77) is the lighter orange variant for hover and dark surfaces; it does not replace the canonical brand color.

Derived accent tokens keep the family coherent:

| Role           | Token                 | Definition                                                            |
| -------------- | --------------------- | --------------------------------------------------------------------- |
| Pressed accent | `--app-accent-active` | 80% current accent mixed with black                                   |
| Accent text    | `--app-accent-text`   | Light: 72% accent mixed with black; dark: 60% accent mixed with white |
| Selected fill  | `--app-accent-soft`   | Light: accent at 10% opacity; dark: accent at 16% opacity             |
| Accent outline | `--app-accent-border` | Light: accent at 42% opacity; dark: accent at 50% opacity             |
| Keyboard focus | `--app-focus-ring`    | Uses `--app-accent-text`                                              |

These are sRGB mixes or transparent overlays, not additional independent brand colors. Their rendered appearance depends on the theme and underlying surface.

### Custom themes and token precedence

All literal colors and color-mix recipes in this document describe the built-in theme defaults. User-selected custom theme values take precedence for the properties they customize; unspecified properties use the existing theme system's defaults. Light and dark variants must resolve through that same system.

- Consume the active semantic tokens for accents, surfaces, text, borders, focus, and interaction states. Do not hardcode the default orange or neutral palette inside components.
- Derive rail gradients, glows, reflections, selected fills, and animated highlights from the resolved theme tokens. They must follow a theme change just like static controls, including while a panel is open or an animation is running.
- References to “orange” elsewhere in this document describe the default visual treatment. Under a custom theme, apply the same hierarchy and behavior using that theme's accent family.
- Preserve theme-defined state colors and contrast adjustments. Built-in mix percentages are defaults, not a reason to overwrite customized semantic tokens or assume every accent has sufficient contrast.
- Reuse the existing custom-theme mechanism. This design language does not introduce a second palette configuration, a compatibility layer, or per-component theme overrides.

### Color discipline

- Keep most of the interface neutral. Orange should reveal priority and state rather than cover large areas by default.
- Use soft orange fills and clear labels for selection. Use a solid orange fill when an action needs stronger emphasis.
- Use the contrast-adjusted accent text token for small orange text. Do not assume white text is readable on `#FF7F16`; choose a tested foreground/background pair.
- Preserve semantic success, warning, error, and information colors when they carry distinct meaning. Pair them with text or icons; orange must not blur those distinctions.
- Keep decorative reflections and glows within the active accent family, orange by default. Avoid rainbow borders and unrelated gradients in everyday work surfaces.
- Dark mode uses its own material hierarchy and lighter accent. Do not invert a light theme mechanically.

### Control state colors

**B1 scope.** Test the rendered role, including selected text on a tinted surface and its keyboard focus ring. For compact and expanded variants of the same control, use the shared readable control ink and measure it against each actual background. A brand swatch or a passing switch does not establish text contrast.

Disabled controls retain their value cue and a distinct unavailable state. Keep explanatory text readable. Pair warnings with meaningful text, give links a non-color cue and use shared semantic ink and focus tokens on the actual surface.

Use the control role and its rendered state to choose colors. Keep the brand accent as the user's input. Derive an opaque control fill and readable ink in the shared theme layer. When preview ends or the theme resets, restore the active defaults. Keep the switch thumb, track and focus indicator distinguishable against their actual neighbors (3∶1 minimum). Normal text needs 4.5∶1. Measure composited surfaces after transitions settle.

| Role | Contract | Preserve |
| --- | --- | --- |
| Switch | Use the shared `console-switches` adapter on the owning Console surface. Map checked, unchecked and thumb to `--app-switch-on`, `--app-switch-off` and `--app-switch-thumb`. Off uses a neutral track in both themes. | Thumb position, disabled and loading behavior, keyboard focus and touch target. Avoid global selectors reaching plugins. |
| View choice | Share `console-view-choice` with a raised selected surface and `--app-control-ink` for its icon. | One pressed choice, current filters and preference. A compact target-only button keeps its destination label. |
| Collection selection | Use a check mark with contrasting foreground on the selected fill. | An unchecked skill glyph can carry its own category color. Do not classify all `aria-checked` buttons as switches. |
| Navigation and fields | Selected navigation keeps its indicator when focus moves. A borderless field stays borderless at rest in light and dark modes. | Hover, keyboard focus, open and error affordances remain distinct. Framed inputs keep their boundaries. |

Page styles own spacing and sizing. Put state paint in the shared adapters and palette. Verify the same objects in both themes, repeat with a bright accent and return to the built-in theme. Check both view choices, keyboard focus and adjacent controls before removing a local contrast safeguard.

### Collapsed navigation

- Resolve the current item against the registered route and visible entries after permissions, capabilities and pin preferences. Prefer one direct target with `aria-current="page"`. If a supported settings page has no direct button, identify its existing Settings trigger with `aria-current="location"` and an accessible description of the current page. Preserve the trigger's name, menu, keyboard behavior and focus return. Never imply ownership for unknown or unavailable routes.
- Keep exactly one current indicator in the active navigation surface for these destinations. Use `--app-nav-selected-bg`, `--app-nav-selected-text` and the selected hover token. Keep the active target visible after route, pin and viewport changes. Scroll only the rail by the minimum distance. Preserve manual scrolling, focus, page position and saved pin order. Settings Center owns its own navigation.
- Check direct, nested, pinned and unpinned paths at narrow widths, including the last target above the fixed footer. Compare rendered colors with theme roles after transitions settle. A matching class alone does not establish visibility.

## Typography and iconography

Use the platform system font stack: `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`, with appropriate system fallbacks for other scripts. This gives QwenPaw familiar, readable text on macOS, Windows, and Linux.

| Role              | Starting size | Weight  | Line height | Tracking        |
| ----------------- | ------------- | ------- | ----------- | --------------- |
| Display           | 32–48px       | 600     | 1.10–1.15   | Around -0.02em  |
| Heading           | 22–28px       | 600     | 1.20–1.30   | Around -0.015em |
| Section title     | 16–18px       | 600     | 1.35–1.45   | Near 0          |
| Body and controls | 14–16px       | 400–500 | 1.45–1.60   | 0               |
| Supporting text   | 12–13px       | 400–500 | 1.40–1.50   | 0               |

These are QwenPaw starting values, not fixed dimensions or Apple specifications. Express text sizes in relative units, support user scaling, and adjust tracking for the script. Keep long prose around 60–75 characters per line. Use tabular numerals for changing numeric values; reserve monospace for code and identifiers.

Use sentence case and concise action labels. Keep essential state and errors visible. Secondary explanations may appear on demand, accessible through focus and touch as well as hover.

### Identifiers in compact collections

Give configuration keys the first line. Align the value, source and trailing actions below, keeping source alignment stable across different action counts. Let long values reflow and keep secrets masked. Only an overflowing key needs a touch and keyboard expansion affordance. Reveal the exact copyable text in place and let Escape collapse it without moving focus. Keep help, reveal and edit independent.

Prefer natural breaks after separators such as underscores, hyphens and slashes for skill names. Allow up to two balanced lines in compact market cards. Preserve the full accessible name and the original detail target. Never change the underlying identifier or insert invisible characters into copied values. Verify larger text, localized labels and the remaining action width in the actual host.

### Minimal visible copy

Keep copy easy to scan. Identify the control, its state and the next action. Use nouns for section headings and column labels. Label action buttons with a verb and the object when needed to distinguish the target. For example, use “Rules” for the section and “Add rule” for its action. Keep mode names and switch labels stable as their state changes.

Show each explanation once, where it informs the decision. Omit persistent instructions for familiar interactions and descriptions that repeat the heading or control. Choose the least intrusive help that still lets the user decide safely.

| User need | Treatment |
| --- | --- |
| The label, unit or current state already answers the question | Omit the explanation and help icon. |
| A particular value changes cost or behavior | Show a short note with the label only while relevant. |
| A choice can overwrite data, reload an agent or expose content | Show the consequence before the action. |
| A technical term or threshold direction affects the decision | Use one accessible help trigger beside the label. Use the existing `lucide-react` question mark for icon help. |
| A longer procedure is needed | Put instructions in the relevant editor or link to the guide. |
| The current input is invalid | Show the correction next to the editor. |

- Use a short tooltip for brief, noninteractive help. Show it on hover and keyboard focus, not hover alone. Give its trigger an accessible name that identifies the subject.
- Use a click/tap-accessible popover for longer explanations or content with links and actions. A question-mark control must work on touch devices; interactive content must not live inside a hover-only tooltip.
- Keep help open long enough to read, support predictable dismissal, and preserve keyboard focus. Reuse existing accessible tooltip and popover primitives instead of building custom hover behavior.
- Keep essential labels, selected values, actionable errors, pending or failed save states, and consequential action details visible. Do not hide information required to make a safe, informed decision behind a question mark.
- Prefer one concise label over a title plus a sentence that repeats it. Use icon-only actions only when their meaning is familiar, with accessible names and hover/focus help; minimal copy must not make controls ambiguous.

Review visible copy by asking: does this text identify something, show meaningful state, or enable the next action? If it only explains how or why, move it into contextual help unless it is essential at that moment.

**Use `lucide-react` for interface icons.** Do not use emoji as controls or introduce another icon library. Start with 16px icons in compact controls, 20px for standard controls, and 24px for larger actions; use a consistent stroke weight, typically 1.75–2. Match optical alignment to the text rather than relying only on bounding boxes. Icon-only controls need accessible names and hover/focus help.

A nested collection keeps the host page title as the only accessible H1. Give the visible subview its own descriptive H2 without changing its visual weight. The [draft check](.github/console/checks.md#on-demand-regression) exercises both entries.

## Spacing, geometry, and composition

Use a 4px spacing unit with a restrained scale: **4, 8, 12, 16, 24, 32, 48**. Default to 16px horizontal gaps and 16px or 24px vertical gaps. Use 24px content padding on standard surfaces, reducing toward 16px when space is limited.

These values guide new or intentionally redesigned surfaces. A localized bug fix must preserve established spacing and geometry unless they cause the defect or block its minimum accessible fix. Do not use a nearby change as an opportunity to normalize unrelated values.

- Align related surfaces and controls to shared edges and baselines.
- Use proximity to establish relationships before adding borders or containers.
- Let importance determine area. Bento composition can combine a dominant surface with smaller supporting surfaces while preserving a common grid.
- Use cards for meaningful grouping, not as a wrapper around every line of content.
- Give each group one clear visual entry point. Avoid equal-weight tiles competing for attention.
- Keep empty space intentional: enough to distinguish groups, without distancing controls from the content they affect.

### Corners

Use a small hierarchy of radii: approximately 8–12px for compact controls, 16px for small surfaces, and 24px for larger cards or panels. On a compact collection or report panel, use the [shared canvas treatment](.github/console/components.md#compact-canvas) where applicable. Respect smaller theme corners. Keep capsules for controls whose shape conveys identity.

Nested contours should feel concentric. Start an inner radius near the outer radius minus its inset, then adjust optically. Avoid a tiny inner corner floating inside an excessively rounded shell.

The supplied image's “short edge × 18%” rule is a proportional study for small forms, **not an Apple-wide formula**. Do not apply it mechanically to large panels, editors, or wide rectangles.

### Responsive composition

Reflow according to content, not device labels. Reduce columns before compressing controls, preserve reading order, and retain useful alignment when groups stack. Scale outer padding with available width. Account for safe areas, zoom, long translations, and the software keyboard.

No essential interaction may depend on hover, a precision pointer, or a drag gesture alone. For controls expected to be used by touch, aim for a 44 × 44 CSS px target through the control, a local hit-area wrapper, or sufficient spacing. This is not permission to resize every descendant button: target the specific control, avoid broad selectors, and leave unrelated geometry unchanged.

## Surfaces, light, and depth

The reference images suggest coherent rounded geometry, varied but aligned card proportions, subtle surface separation, and soft directional light. Translate those qualities into working UI with lower contrast and less theatrical shadow than a presentation collage.

- Separate the canvas and content through a small tonal difference, supported by a fine border or quiet shadow when needed.
- Keep normal content surfaces largely opaque. Reserve translucency for floating layers where seeing context underneath helps orientation.
- Use stronger depth for genuinely raised surfaces. Static content should not appear to hover as strongly as a temporary panel.
- Keep light direction consistent. A restrained upper-edge highlight and soft shadow can suggest material without adding visual noise.
- Protect text from glare, blur, and moving light. Decorative layers must not intercept input.
- Avoid stacking translucent layers; provide solid alternatives for contrast and reduced-transparency preferences.

The screenshot's `#F5F5F7` canvas and white card illustrate tonal separation. QwenPaw retains its actual `#F9F8F4` canvas token. The stated “1% gray difference” is visual shorthand, not a measured requirement or a guarantee of accessible contrast.

## Interaction grammar

Controls should express what can be done and provide a clear response when it happens. Define default, hover, focus, pressed, selected, disabled, pending, and error states wherever applicable. Keep geometry stable between them.

Use switches for standalone binary settings, segmented controls for a few short exclusive choices, and searchable selection for long lists. When enabling a capability and adjusting its amount form one natural action, consider the integrated magnetic rail described below. Use free text when the content actually requires it. These are reusable selection principles, not mandates for particular product modules.

Pending feedback must reflect real work; completion feedback must reflect a confirmed result. Failures should explain the next useful action and preserve recoverable input. Prefer inline status to disruptive announcements for routine changes.

### Control choice and feedback

Keep field guidance with its label and units with the editable value. Conditional notes must preserve the editor’s horizontal alignment. Use disclosure only when it reveals meaningful actions or settings. Keep essential consequences visible when a section is collapsed. Verify the displayed value, edit operation, form state, serialized request and persisted readback against the same contract.

Choose by user intent and commit timing. Compare the nearest working example on another page. Reuse the interaction when scope and recovery match. Preserve differences that reflect a real task.

| Intent | Default choice | Check before shipping |
| --- | --- | --- |
| Enable one capability | A switch with a stable accessible name. A list action can also live in an overflow menu when infrequent. | Show pending work for immediate writes. In a saved form identify deferred changes near the group. Cancel leaves the stored value intact. Confirm consequential changes at the commit boundary, once. |
| Select items or combine filters | Checkboxes in the relevant selection context | Changing membership alone must never execute the selected action. Preserve hidden selections where the collection contract requires it. |
| Choose one value or invoke an action | Direct choices for a short set, a labelled picker for values, a menu for commands | Keep routine actions at their source. Open a dialog for a bounded edit or a consequential decision. Restore focus to the caller or a useful successor. |
| Adjust a small count | Editable value with decrease and increase controls. In compact settings rows reveal secondary buttons on focus within the field, keeping the value and unit stable | Accessible button names include the field. Respect bounds and expose the increment when it is surprising. Avoid duplicate spinner controls. |
| Enter a precise quantity | Direct entry with a unit and suitable mobile keyboard | Preserve precision, intermediate drafts and keyboard steps. Distinguish the allowed increment from a larger convenience step. |
| Explore a known range | Linked slider and precise entry for the same value | Update both from one draft. A suggested slider range does not limit exact entry. Preserve valid values beyond that range on load, blur, save and reload. Enforce confirmed field limits across controls. If bounds conflict, keep exact entry available and explain the constraint. |
| Use presets, automatic or unlimited values | One editable picker or an explicit reset within the field | Map named states to the actual data contract. Empty, zero, off and automatic may differ. Arrow keys navigate options in an open picker. |

For routine edits inside a dialog, use an inline field or a subview in the same panel before considering a second dialog. Preserve the parent draft and return focus on exit. Keep necessary confirmations for discarding changes, deletion, conflicts, permission changes and irreversible actions.

Display the fact that changes the next decision. A nearby switch already conveys its own on/off state. Retain accessible state, exceptions, unmet prerequisites and relevant usage warnings. Configuration, enablement, the last connection check and available item count are independent. A successful check cannot promise ongoing availability. Switching variants must preserve the identity of the target of each operation.

Keep page headers focused on the primary task. Before removing a refresh action, document initial read, post-write reconciliation, external changes, partial failure and recovery after an uncertain write. Keep manual synchronization where users need it, at the narrowest useful scope. Retry a failed read locally, preserve usable data and label stale results. Background updates must preserve unsaved drafts, focus and current filters.

### Page state contract

Design each data-backed surface as a state system, not only as an ideal screenshot. Identify which of the following states apply before implementation and keep the primary action, layout, and recovery path coherent between them.

Cover each applicable state without adding a separate surface for each one. Prefer the smallest existing inline pattern that communicates the condition and next action. Keep routine status quiet. Reserve prominent badges and stronger emphasis for exceptions that block a primary task, carry material risk or require sustained attention. Keep selection and keyboard focus distinct and easy to see in every state.

| State     | Required behavior                                                                                                            |
| --------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Initial   | Avoid flashing an empty or error state before the first request resolves.                                                    |
| Loading   | Preserve useful structure, identify real progress, and keep unrelated controls available.                                    |
| Empty     | Explain what is absent and offer the next relevant action when one exists.                                                   |
| Partial   | Show usable results and identify only the region that is incomplete or unavailable.                                          |
| Stale     | Keep readable cached content while making refresh state and data age understandable.                                         |
| Pending   | Acknowledge the accepted action immediately without presenting an unconfirmed result as complete.                            |
| Success   | Reflect the confirmed state in place; avoid redundant celebration for routine work.                                          |
| Error     | Preserve recoverable input and provide a useful retry or alternative with the least visual weight appropriate to the impact. |
| Offline   | Distinguish lost connectivity from server rejection and explain what remains available.                                      |
| Forbidden | Explain the unavailable capability without presenting a control that appears broken.                                         |

Not every surface needs a unique visual for every row in this table. It must, however, define all applicable states and avoid treating missing data, loading, permission failure, and request failure as the same condition.

### Route loading and recovery

For a resolved settings page, expose exactly one level-one heading named for the destination. Resolve aliases from the navigation registry. The compatibility shell owns this heading even when an embedded page supplies its visible label.

A navigation target has three independent readiness checks: URL, destination frame and usable content. A tooltip or an active sidebar item does not establish success. For a known slow collection route, keep one localized page title and an announced loading state at the final content edges while the module loads. Do not enable actions before capabilities resolve. Keep route failures visible and retryable without marking a fallback as healthy. API failures keep the frame, a localized explanation and a recovery action. Put raw diagnostics behind disclosure. Keep useful content available during independent retries. A stable heading and local progress can suffice. Avoid duplicating the finished layout to simulate a pending response.

### Time and reporting

For alternate breakdowns of one metric, start with the primary view and keep comparison available where supported. A presentation change preserves detail context and reuses loaded data. Retry a failed source independently.

- Interpret an offset-bearing timestamp as an instant. Interpret a local schedule time in the schedule's zone. Convert to the labeled display zone before formatting a date, including the last occurrence. Compare calendar and detail views by instant when their zones differ.
- A range summary starts with that range's aggregate. Label a selected sample and provide a return to the aggregate. Keep the calendar axis continuous and distinguish an absent bucket from an observed zero unless the source contract defines them as equivalent. Preserve filters when changing only the presentation. Keep unlike units identifiable when comparing series.

### Asynchronous interaction stability

Report saved only after all required writes for the current owner and edit succeed. A routine poll without a newer outcome cannot dismiss an actionable failure or its retry. Clear obsolete feedback when the subject changes.

- The latest user intent wins. An older request or animation must not overwrite a newer selection, navigation, or edit.
- Prevent accidental duplicate submission while preserving intentional repeated actions. A disabled control alone is insufficient when another input path can trigger the same operation.
- Cancellation, dismissal, route changes, and unmounting must stop or safely detach work whose result no longer has a valid destination.
- Optimistic changes need an explicit confirmation boundary and a recoverable rollback path. Keep attempted input available when persistence fails.
- Separate draft, pending, confirmed, stale, and failed state when the distinction affects what the user can trust or do next.
- Keep geometry stable while status changes. Loading labels, validation text, and retry controls should not unexpectedly move the control the user is operating.
- Announce consequential asynchronous changes at a useful cadence. Do not expose decorative frames, streaming fragments, or every progress tick to assistive technology.

## Console change decisions

Use the [contribution guide](.github/console/README.md) and [review worksheet](.github/console/contributing.md) for pages, embedded views and visible plugin surfaces. Start with the actor, active scope, decision and result. Prioritize composing and sending in chat, discovery and safe actions in collections, and precise edits in forms. Preserve each affected capability, its context and return path unless a change is approved.

Distinguish drafts, validation and persistence. Preserve safe input on failure. Reconcile uncertain writes before repeating them. Never expose credentials in feedback or evidence. See [action consequences](#action-consequences) and [quality gates](#implementation-quality-gates).

<a id="console-design-system-v10"></a>

<a id="console-design-system-v11"></a>

<a id="console-design-system-v13"></a>

<a id="console-design-system-v14"></a>

## Console Design System v1.5

### Decisions to verify

Find [actual callers](.github/console/components.md#verified-controls) and a case that would disprove the proposed change. Apply [card states](#card-state-combinations) only to real click targets. Verify [identity and actions](#management-list-decisions), [control choice](#control-decisions) and [usable width](#page-layout-and-shared-controls).

Translate system labels, accessible names, actions and recovery messages. Preserve user and upstream text. Distinguish a daily sample from a range total and a missing value from zero. Restore drafts only for the same target and compatible saved version. Polling must not overwrite newer feedback.

### Card state combinations

- Use a real link or button for the primary action and sibling controls for independent actions. Pointer and `--app-accent-border` indicate an actionable surface. Keep informational bodies neutral. Menus, switches, copy and text selection never activate a parent.
- Keep keyboard focus, selection and error recovery independently visible through hover and transitions. A colored edge alone cannot explain failure. Disable only incompatible actions and retain readable names and reasons.
- Check pointer, touch and keyboard, including geometry after transitions, custom accent and return to defaults.

### Choose by task

Trace affected actions, menus, views, editors and failure paths. Record retained, changed and deferred behavior. A local fix needs the affected paths and shared consumers. A page review covers [each level reached](#inspect-the-complete-task).

[Choose a pattern](#choose-a-pattern) per section. Preserve selection scope and authority in collections, credential ownership for services, defaults and save timing for settings. Keep independent fields usable when a capability is off. Verify payloads and delivery together, and preserve permissions, side effects and recovery in task history.

### Compare collection surfaces

Compare matched normal and exceptional objects in equivalent hosts before and after. Check [layout](#page-layout-and-shared-controls), [cards and rows](#collection-cards-and-rows), long names, control order, failed actions and return focus. Keep grid before list when both exist. Preserve section navigation in the extension header, reading order in feeds and editing space in workspaces. Do not invent view switches or rows for generic icons.

Only multiple real groups need visible group headings. Keep a page heading and accessible results name. Put a single collection’s count beside its scope. Show a separate match count only to resolve ambiguity. Do not repeat the active tab as a heading.

### Control decisions

Prefer an inline control or anchored popover for low-risk, reversible filters that take effect immediately. Close a single-choice menu after selection. Keep a multi-select open for further changes, show the selection, and dismiss with Escape or an outside click without undoing applied filters. Do not add Apply or Cancel to immediate filters. Reserve modal dialogs for focused tasks such as installation, review of changes and destructive confirmation.

Use [control choice and feedback](#control-choice-and-feedback) for switches, selection, exact values and nested edits. Tabs switch workspaces, segmented controls compare a few peers, and selects handle longer lists. For weekdays use named toggles with selected state, local order and valid empty-set behavior. Separate clock time and timezone from durations that can exceed a day.

Keep long content primary with delivery controls alongside, stacking in reading order when needed. Keep the target and next action visible without switching tabs.

### Management list decisions

In execution details, derive status from structured results. Label message and task identifiers separately and keep permitted values available for inspection and copying. A missing trace must leave the original message readable.

Keep identity, distinguishing context, the primary value or time, and a frequent action visible. Match time labels and values to the sort key. Disambiguate duplicate names even after filtering. Show restrictions, failures and pending work when relevant. Secondary times, full identifiers, paths and copy actions may live in details unless needed for editing, diagnosis or comparison. Keep explicit access where a title does not visibly open details or already navigates elsewhere.

Anchor short read-only details in the content pane, flip at the last row and use a compact sheet when needed. Preserve copying and focus return. Inline rename needs explicit submit and cancel, composition handling, empty and blur rules and draft recovery for the right owner. Use dialogs for bounded decisions and drawers for sustained contextual editing. Even one high-risk field can need confirmation.

Choose scope first. Use a [menu and impact review](#batch-action-menus-and-confirmation) for global commands. For explicit subsets show a count and direct actions when they fit. Distribution still requires destinations, conflict handling and review.

**Direct selection pattern.** On pointer desktops keep page select-all discoverable. Reserve space so hover or keyboard focus reveals the checkbox without moving text. Provide visible access when hover is unavailable. In browse mode the name opens detail. During selection the name and row toggle once, nested controls do not double-toggle, and conflicting writes are unavailable. Keep direct commands and exit reachable while scrolling. On phones offer a visible selection entry and an optional long press. Scrolling, pointer cancellation or releasing after a long press must not cause a second action. Pin the bar inside its host and clear the last row and safe area.

Use stable IDs. State whether select-all affects the current page, loaded items or all matches. Preserve deliberate choices through paging and filtering, including zero matches. Show hidden counts and make the full target set reviewable. A single target is visible without expansion. Clear selection on explicit exit, last deselection or owner/scope change. Escape dismisses the top layer first. Cancelling review preserves selection and returns focus. On partial completion reconcile by ID. Retry only failed targets from that operation, even after a new selection. Block stale writes until refreshed. Check [interaction cases](.github/console/visual-review.md#direct-selection) on desktop and touch.

### Action consequences

| Operation | Required behavior |
| --- | --- |
| Execute | Name task and destination. Never run on row click, review or cancellation. Guard repeats. Missing history cannot prove non-execution. Require explicit review and explain duplicate risk before replaying an uncertain command. |
| Toggle | Isolate pending work by object. Keep confirmed values separate from unknowns. Count unresolved items only in totals and keep them discoverable. Preserve filters on refresh. Never display raw responses. |
| Delete | Name target and impact. Favor cancellation. Preserve order on failure. On success focus a neighbor or empty-state action. |
| Migrate or overwrite | Lead with blockers and remedies. Keep technical detail available behind a readable summary. |

<a id="console-design-system-v12"></a>

### Acceptance across surfaces

Verify [control variants](.github/console/components.md#control-variants) in context, including actual size, defaults, units, help, disabled state and keyboard use. Exercise the [deepest affected state](#inspect-the-complete-task) with long or invalid values, failed requests, dismissal and return focus on desktop and compact hosts. Compare the first viewport and expanded state. Test host breakpoints at −1, exact and +1, plus content transitions. Keep routine actions reachable without horizontal panning. Scrolling analytical tables must preserve context and signal additional columns.

### Scope of a design change

Fix isolated inconsistencies in place. Redesign a section when repeated navigation, an unreachable action or an unclear dependency blocks the task. Revisit the whole page only when its primary task or grouping changes. [Agree on behavior changes](#adapt-an-existing-flow) before implementation.

### Reuse and local checks

- Start from the [component contracts](.github/console/components.md#editor-and-control-defaults). Pages may compose shared surfaces. Keep page-private CSS modules within their page. Keep interaction primitives, PageShell, PageHeader and InlineHelp independent of pages. A repeated layout can move to a shared owner after checking two consumers and a counterexample.
- Use semantic foreground, surface, border and elevation tokens. Prefer `--app-radius` for controls, `--app-radius-card` for cards and `--app-radius-panel` for panels. Choose the nearest existing `--app-space-*` for rhythm. Preserve the shared wrapper’s theme response. A swatch, logo or optical correction can vary with a documented reason. Review raw values.
- Reveal invalid fields before moving focus. Retain inactive values unless explicitly cleared by contract. See [copy and help](#minimal-visible-copy).
- Run [applicable checks](.github/console/checks.md). Verify [rendering](#rendered-experience-matrix) and [editor states](#inspect-the-complete-task) separately. Report gaps beyond [probe coverage](.github/console/checks.md#task-layouts).

### Pattern selection

A page may combine a directory, chooser and editor. Respect [component ownership](.github/console/components.md#pattern-ownership) and approved task-specific decisions. Resolve conflicting consequences before changing them.

### Choose a pattern

| Task | Preserve |
| --- | --- |
| Compare records | Align names, identifiers, optional variants and actions in rows. Collapse by task. |
| Discover options | Show identity and entry in a grid. Omit management commands before configuration. |
| Manage a collection | Offer two views only for complementary tasks. See [cards and rows](#collection-cards-and-rows). |
| Evaluate capabilities | Show full ID on its own line, limits and warnings. Center trailing actions or move below. Keep paid confirmation. |
| Connect a service | Separate configured, enabled, connected and provider-managed states. |
| Edit settings | Group labelled values with units. Keep the focused field visible after expansion. |
| Edit one object | Preserve identity, validation, dirty exit and focus. Distinguish test, save and effective state. |
| Read reports or logs | Share date controls or reading panes where appropriate. Keep exact values, independent retry and the report interval. |

### Adapt an existing flow

- **Same task and contract.** Within approved scope, cite the current caller and the behavior to preserve. Use a representative object and an exception for one consolidated review. A new full-page proposal adds no evidence here.
- **Local difference.** Show the affected interaction in context, including compact layout, cancellation and failure. Settle only the changed decision. Reuse the rest.
- **New flow.** Agree on an inspectable design covering entry, action, result and recovery. Changes to scope, permission, persistence, defaults or public contracts require their own decision regardless of visual similarity.
- **Verify transfer.** Compare the accepted design, original and candidate under equivalent conditions. Explain differences and missing evidence. Check shared changes against two callers and one counterexample. Document the reason for a new component and how to undo it.

## Console collection management

### Layout and ownership

Identify workspace, agent and collection. Keep permissions, requests, target identity and recovery in the feature. Verify direct, embedded and adjacent callers. Keep counts with their scope and the total stable while searching. Distinguish enabled, loaded and healthy through text, icons or position as well as color.

Match settings shell and row behavior through 768 CSS px. Use available width for grids. [Matrix widths](#rendered-experience-matrix) are test points, not required media queries.

### Page layout and shared controls

Measure visible controls after navigation, gutters and gaps. Align the title group, first toolbar and body to one frame. Compare adjacent pages at equal width, zoom and sidebar state. Add columns only when counts, long translations and actions fit. Check a partial final row without stretching it.

| Owner | Shared behavior | Keep local |
| --- | --- | --- |
| PageShell | Establish one accessible page title, the content frame and scroll boundary. Account for the host gutter once. | Direct and embedded routes may have different available widths. Preserve the host navigation, return position and existing scroll owner. |
| PageHeader | Place the page identity first, short scope beside it, then page actions at the trailing edge. Move secondary navigation or context to another row before overlap. | Retain a necessary workspace selector or extension navigation. Omit empty slots. Keep a section action with its section. |
| Collection toolbar | Put scope or status filters first. For resource collections, follow search with the optional action slot and then the view switch. Keep active filter chips with their controls. When space runs out, move the search and actions together below the filters. | Preserve immediate versus submitted queries, permissions, batch scope and view preferences. A provider section or a form need not have collection controls. |
| Card grid | Use equal column widths and consistent gaps across comparable collections. Keep the normal item, exception and next action scannable. | Choose grouping by browsing task. Do not create empty metadata or footer rows just to match another page. |
| List | Align identity, secondary copy and trailing controls across comparable rows. Keep low-frequency commands last. | Allow distinct service status or version selection columns when the task depends on them. Preserve a reachable full description and recovery action. |

| Layout decision | Contract at default zoom |
| --- | --- |
| Frame | Use `CollectionPageShell` for managed collections and `data-settings-frame` for standalone settings. Apply the host gutter once (24px desktop, 16px compact). Center capped frames. Count inner padding inside `--settings-page-max-width`. |
| Width | Cap ACP and Channels at 1200px, General at 1040px. Center compact flows and reading panels. Allow analytics, discovery and logs wider space. Preserve uncapped and self-framed siblings, extension layout and scroll ownership. |
| Heading | Transparent, without decorative rule or blur. Retain functional separators. Reserve 76px with a 22px title at weight 600, or 68px with 18px compact. Keep the first baseline when wrapping. Detached toolbars use 16px start spacing (12px compact). Attached tabs own their spacing. |
| Fields | Align switches and complete numeric controls including units within 1 CSS px of the same trailing edge. Measure ranges and segmented choices as a unit. Use caption text at 1.45 line height. Let long labels, errors and controls wrap without shrinking targets. |
| Actions | Distinguish primary actions from dense 36px desktop toolbar controls. Measure interactive boxes separately from painted content. Keep identity through loading, empty, failure and retry. Gate writes on known prerequisites. Restore lost focus without interrupting a newer interaction. |

At 390, 1440, 1920 × 1080 and 2560 × 1440 compare [both entries](.github/console/visual-review.md#cross-page-checks) at 100% zoom. Discount collapsed rails. At equal usable widths, corresponding title, toolbar and content edges and single-line title offsets agree within 1 CSS px. Record host and collection bounds, first group, last action and token mismatches. Include sparse and dense data, expanded controls, lower sections, overlays and an uncapped and self-framed sibling for host changes. See [layout integration](.github/console/components.md#layout-integration).

**Updates.** Show the action once for a known newer version. Offer the target version on focus or hover. Keep the install picker in context. Review all targets including hidden items, installed and proposed versions, available release information and consequences. Surface incompatibility and recovery before details. Never fabricate release notes or hide risk behind hover.

### Collection cards and rows

Design both presentations against the same tasks and objects. Check the [visual review cases](.github/console/visual-review.md) when changing a collection. Treat the following as defaults for management pages. Document exceptions when a task, a host or accessibility requires different behavior.

| Decision | Default | Reason to depart |
| --- | --- | --- |
| Information | Lead with identity, the primary comparison value and the next action. Use a description when it helps recognition. Keep secondary IDs, authors, timestamps and routine versions in reachable details. | Surface distinguishing IDs for ambiguous names, an actionable update, incompatibility, conflict or a risk before acting. |
| Actions | Align the common action and any toggle at the trailing edge. Keep overflow last unless a frequent per-item switch forms a stable end column. In that case put the menu or mode immediately before the switch. Prefer a named item menu for infrequent removal. Confirm the specific target before a destructive write. | Keep repair or an urgent recovery visible. A direct link can replace a menu with no secondary commands. |
| Cards | Keep icon, title, description and action positions stable in a mixed grid. Use a quiet normal state. | Retain the cause and a way to recover when a failed item requires attention. |
| Rows | Use a stable identity column, flexible supporting copy and a predictable action area. Keep comparable normal rows on the same rhythm. Let secondary copy give way before controls. | Wrap essential names, warnings and enlarged text. Full secondary text must remain reachable without hover. |
| Activation | When inspection is the primary task, open read-only details from the name or unoccupied surface. Give the name a keyboard trigger. Exclude controls and text selection from parent activation. | Explicit selection mode selects. Navigation and editing require a clear contract. A switch never changes focus to an unrelated dialog. |
| Changing view | Keep item identity, filters, selection and pending changes. Carry the presentation between sibling sources of one collection. Restore it after a compact fallback. | Query drafts, version choices, permissions and pagination belong to their source. Keep independent view choices if the tasks or available views differ. |

#### Switch placement and collection scope

- Align frequent item switches with the same content edge in cards and rows. For compact services and tools use 16px end padding and a 12px gap, reduced to 12px and 8px on narrow surfaces. Preserve a separate 44 × 44px switch target. Do not overlap adjacent hit areas. Follow visual order with the keyboard. Keep recovery actions reachable when names wrap.
- A workspace switch stays with its label in the header, separate from refresh and creation. Read-only records expose status and permitted details only. Never imply that a managed filter also limits another provider.
- Hide all-zero filters only for a successfully loaded empty collection. Explain unavailable creation prerequisites. Keep the query and reset action on zero matches and offer retry on failure. When an item leaves a filter, recover lost focus locally without interrupting a newer interaction.

Evaluate the list independently from the grid. Compare adjacent rows with and without an update. Confirm the overflow target stays aligned, the warning is actionable, and closing a menu or dialog restores its trigger or a sensible successor. Check the widths on both sides of a layout transition, localized names, keyboard operation and zoom. Preserve operability over exact pixel matching.

### Batch action menus and confirmation

Use an anchored menu for global commands or a selection bar for [subsets](#management-list-decisions). Show scope and count per action. Dismiss the menu before one consequence review.

- Keep owner, action, affected count, nonzero hidden count and impact visible. Show one target directly. For several, offer a collapsed, keyboard and touch accessible list grouped by filter match.
- Label commit with verb and count. Use danger treatment for disable or delete. Focus Cancel first. Escape dismisses the active layer without writing. Restore focus to the trigger or a useful successor.

### Tools: full collection actions

**Enable all** and **Disable all** affect every authorized tool needing that change for the active agent, even at zero matches. Disable empty actions. Compute hidden targets against all matches including off-screen rows. Invalidate [review](#batch-action-menus-and-confirmation) on owner, permission or target changes.

Block duplicate submissions. Reconcile by tool and agent. After partial or uncertain results, retry only original targets still short of the goal after a successful read. Block another toggle if the read fails.

### Skills: selection across filters

Within one agent and workspace, track stable IDs across filters, pages and searches. Show total selected and hidden counts. Apply the same feedback to Skill Pool without sharing authority.

- **Select all matching items** adds eligible matches. **Invert matching items** flips only eligible matches. Preserve hidden selections. Name the scope and disable both at zero eligible matches. Keep legacy union and replacement semantics distinct.
- **Deselect hidden** only removes hidden selections. Clearing filters retains selection. Clear it on explicit exit, clear selection or owner change.
- Before deletion or distribution revalidate all targets, mark hidden ones and identify destinations. Invalidate stale reviews and stop on revoked access. Separate eligible rejections from completed, [unconfirmed](#report-graphics-and-uncertain-results) and unattempted items. Only eligible rejections can be retried.

For a workspace download, validate the receipt against the requested workspace and skill. An empty or mismatched success response leaves the result unknown. Check the original workspace without replaying the command. A same-name entry alone cannot prove which write created it. Explain what remains unverified.

### MCP: management boundaries

Label search, filters and counts as applying to self-managed clients. Show authorized provider-managed entries in a separate read-only section even when the managed section is empty, filtered out or unavailable. Check provider access independently. If provider access is denied, hide those entries immediately, including cached results. Offer setup only for a genuinely empty collection with creation permission. When existing clients are filtered out, offer a keyboard-accessible reset that clears both search and status. Distinguish missing dependencies, denied access and failed requests using the [page state contract](#page-state-contract).

Verify these behaviors through the [implementation quality gates](#implementation-quality-gates). Exercise zero matches, off-screen matches, interrupted writes, changes of owner and focus recovery where applicable. Record evidence for actual product behavior separately from prototype demonstrations.

## Interaction craft

QwenPaw should contain small, thoughtful interactions that make a control easier to understand and more satisfying to use. Craft comes from connecting shape, state, movement, and feedback around one intention. A well-designed control can feel distinctive without adding visual decoration or extra steps.

### Compose around one intention

- **Combine related decisions:** enabling a capability and choosing its intensity can occupy one continuous control when their relationship is clear. Keep unrelated actions separate.
- **Make boundaries tangible:** a detent, a small gap, or a change in resistance can distinguish a discrete mode change from continuous adjustment. Pair the physical cue with a readable state.
- **Keep feedback coupled:** the handle, rail, label, and number should describe the same target state. They may move differently, but must feel like one response.
- **Reveal precision on demand:** direct manipulation supports exploration; an editable value supports exact input. Both operate on the same state.
- **Make reversal easy:** an accessible reset action and predictable cancellation reduce the cost of exploration.
- **Use a signature detail selectively:** one magnetic stop or coordinated digit roll can give a control character. Repeating every flourish across every component dilutes the effect.

Combining effects is appropriate when each explains a different part of the same action. Magnetic settling explains a boundary; rolling digits explain a changing quantity. Their combination is a coherent interaction, not a stack of unrelated animations.

### MAGNETIC ENABLE RAIL

**Reference:** the user-supplied thinking-budget visual combines a separate low-end stop, an orange rail, a raised circular thumb, and a numeric readout. The requested behavior adds magnetic Off/On transitions and rolling digits. This specification translates that reference into a reusable pattern; exact GIF timing has not been measured.

**Use when:** a capability has a supported Off state and a meaningful adjustable amount when enabled. The intended gesture is “turn it on and set how much.” Examples may include an effort or intensity budget, but the pattern does not prescribe a product module or an API format.

**Do not use when:** the setting is only binary, its choices are unrelated categories, or the underlying capability cannot be disabled. A minimum positive amount is not automatically equivalent to Off. Inheritance or automatic behavior also remains distinct from explicit Off.

#### Anatomy and visual behavior

| Part        | Design purpose                                                | Behavior                                                                                                       |
| ----------- | ------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Off detent  | A small, visibly distinct stop before the active range        | Holds the thumb at the disabled state; exposes a readable Off label                                            |
| On detent   | The beginning of the supported active range                   | Marks the minimum enabled amount and the transition into adjustment                                            |
| Active rail | A continuous, rounded orange track                            | Encodes increasing amount through position; a restrained light-to-deep orange gradient may reinforce direction |
| Thumb       | A raised circular surface with a fine outline and soft shadow | Tracks input directly and settles into meaningful stops without changing its hit area                          |
| Readout     | Stable-width number plus stationary unit                      | Rolls toward the selected amount; displays Off as text in the disabled state                                   |
| Reset       | A quiet Lucide icon action with an accessible name            | Restores the declared default or inheritance policy and updates the entire control together                    |

Use `--app-accent` (`#FF7F16` in the built-in light theme) as the rail's anchor. Derive lighter and deeper stops from the same accent token. Keep the surface and thumb readable in both themes; do not copy the reference's exact shadows or assume its endpoint colors are brand tokens. A gap between Off and the active rail should communicate a mode boundary while retaining a continuous touch hit region.

The 0/1 relationship describes disabled/enabled semantics. **It does not imply that one token is the minimum budget, that a model accepts numeric 0/1 flags, or that a new wire format is required.** Use supported bounds, increments, and the existing domain representation.

#### Interaction sequence

1. **At rest:** show the current mode and amount honestly. Off parks the thumb at the separate detent; an enabled value positions it on the active rail. Inherited state remains identifiable rather than silently becoming an explicit value.
2. **Engage:** pointer-down gives immediate thumb feedback without changing the value merely because the thumb was touched. Preserve the grab offset. Clicking or tapping another position on the rail selects its corresponding valid target.
3. **Leave Off:** dragging past the activation boundary crosses a short magnetic transition and enters at the minimum valid amount. Continuing the same gesture adjusts the amount; no second activation is required.
4. **Adjust:** the thumb follows the pointer with minimal lag. The rail, optional intensity label, and readout all derive from the same quantized target value. Large changes must not queue outdated digit animations.
5. **Approach Off:** entry into the Off capture zone snaps to the detached stop and changes the label to Off. The thumb remains there until the pointer clears a wider exit zone. Crossing back and forth near a single pixel must not toggle repeatedly.
6. **Release:** settle at the valid selected value or detent using a short, highly damped spring. Velocity can influence the visual settle, but must not fling the setting into Off or change the chosen amount after release.
7. **Cancel or reset:** cancellation restores the pre-gesture draft. Reset resolves the actual default or inherited value and moves the thumb, label, and readout together. It must not merely move the thumb to the middle of the rail.

#### Magnetic geometry and hysteresis

Use explicit input zones, not a slow spring across the whole rail. A conceptual ordered domain is `Off → minimum enabled amount → … → maximum amount`; the Off stop occupies a small dedicated part of the track. Map only the remaining active region to the numeric range.

For a prototype, start with an Off capture distance around 8 CSS px and an exit distance around 14 CSS px, measured from the Off detent along the rail. These are tuning suggestions: keep both zones small relative to the control and separated from the On detent. Adapt them for narrow rails and coarse input. Preserve a large touch target without enlarging the semantic Off zone until it swallows low positive values.

While enabled, enter Off only inside the capture zone. While Off, remain there until input crosses the larger exit distance toward the active rail. This difference is hysteresis: it prevents mode flicker from hand jitter. Apply a similarly bounded attraction to the On detent if needed; do not add arbitrary magnets throughout the range. Magnetic resolution must determine the selected state, not just the thumb's appearance.

Within the active region, map position to the supported numeric range and quantize to its valid increment. Linear mapping is the default. Use a nonlinear mapping only when it improves access to meaningful values and its scale is communicated. Recompute geometry after resize; respect the interface's directional conventions.

#### Implementation recipe

1. **Reuse the foundation:** extend an appropriate shared slider using the existing accessible slider primitive. `NumberSlider` already combines the project's slider with `@number-flow/react` and optional exact input; it is a starting point, not an implementation of magnetic endpoints. Keep this behavior in a shared interaction component rather than duplicating it in feature pages.
2. **Separate semantic state from animation:** use the existing domain model to represent mode and amount. Keep draft selection, the pre-gesture value, and any persistence status distinct. Derive position, label, and displayed target from one resolved selection. A motion value must never become the source of truth for saving.
3. **Resolve input once:** translate the slider primitive's change events into the ordered logical domain, applying bounds, quantization, and detent hysteresis. Keep any logical Off index inside the control; translate back to the existing domain model before committing. Do not infer state from CSS transforms or introduce a second drag engine over the primitive.
4. **Animate the presentation:** use `motion/react` for detent settling and small thumb feedback. Let direct dragging remain responsive. Do not run a catch-up spring that leaves the thumb trailing the finger. Input arriving during settling retargets from the visible position.
5. **Coordinate the digits:** pass the resolved numeric target to `@number-flow/react`; keep units and surrounding layout still. Start with a short transition around 120–180ms and retarget immediately. The readout represents the selected target even while its glyphs roll. Crossfade or directly replace the number with Off; do not roll through fabricated token values to express a mode change.
6. **Support precision and persistence:** allow click or keyboard activation of the readout to edit a valid exact value when useful. Invalid input retains the last valid selection and explains the constraint. Follow the product's established commit policy; do not send a request for each animation frame. Where a setting is persisted, a failed commit keeps the attempted value recoverable and clearly distinguishes it from the confirmed value.

If a last enabled amount is retained, keep it separate from Off. Continuous dragging out of Off always enters the active range at its beginning, avoiding a surprise jump. Restoring a remembered amount requires an explicitly defined re-enable action; do not invent a second hidden gesture.

#### Keyboard, assistive technology, and reduced motion

- Expose one understandable ordered control. Give it a name, valid bounds, and a value description such as “Off” or “36,542 tokens.” The example number is illustrative, not a default budget.
- Arrow keys move by valid increments; moving below the minimum enabled value reaches Off only when supported. From Off, the forward arrow enters the minimum enabled amount. Home selects Off when available, otherwise the minimum; End selects the maximum. Define larger keyboard steps only when useful for the range.
- Keep a clear focus indicator on the stable control. The reset action and exact-value editor must also be keyboard accessible; tooltips cannot be the only way to discover their meaning.
- Offer readable mode text alongside position and color. A visual 0/1 boundary alone is insufficient. Keep the accessible value synchronized with the semantic target, not individual rolling frames.
- Under reduced motion, retain logical snapping and hysteresis but update the thumb and number directly. Remove decorative rebound and digit rolling. The control must remain equally understandable when nothing animates.

#### Review criteria

- [ ] Off, minimum enabled amount, inherited state, and unsupported disabling remain distinct.
- [ ] Slow movement and jitter around the boundary do not chatter between modes.
- [ ] One uninterrupted gesture can enable, adjust, reverse, and disable predictably.
- [ ] Rail, thumb, state label, numeric target, and committed value remain consistent.
- [ ] Fast input does not accumulate digit animations or cause a delayed mode change.
- [ ] Cancellation, reset, exact input, and keyboard navigation have predictable outcomes.
- [ ] Resize, touch scrolling, theme changes, and reduced motion preserve the interaction.

### Carry the lesson into other controls

The reusable idea is to make a meaningful boundary tangible and coordinate its feedback. A segmented selection can move one shared indicator between positions; an adjustable value can reveal exact input in place; a reset can visibly return a control to its resolved default. Each detail should reduce effort, clarify state, or explain a relationship. Do not add detents, morphs, rolling counters, or hidden gestures where they have no semantic job.

## Motion language

Motion explains cause, continuity, and physical response. A still frame should remain clear without it. QwenPaw uses restrained springs, anchored transformations, and immediate press feedback as its baseline; expressive light effects are optional accents.

Apple's _Designing Fluid Interfaces_ informs four core behaviors: respond on contact, follow direct manipulation continuously, preserve motion when gestures end, and allow the user to redirect an interaction. See the [Apple reference](https://developer.apple.com/videos/play/wwdc2018/803/).

### Shared motion rules

- Show press feedback on pointer-down; commit the action on release or the appropriate keyboard activation.
- Keep gesture-driven motion attached to the pointer. Hand release velocity into the settling behavior where supported.
- Start a redirected animation from its current visible state. Never block input until an animation finishes.
- Keep enter and exit paths spatially related and anchor expansion to its source when that relationship is meaningful.
- Default to high damping with little or no overshoot. Reserve a small rebound for tangible press or momentum feedback.
- Treat roughly 100–180ms for small state transitions and 250–400ms for larger visual transitions as tuning ranges. Spring settling is not a guaranteed fixed duration.
- Prefer transform and opacity. Bound and profile size, blur, gradient, and shadow effects; avoid continuous expensive repainting.
- Give each interaction one dominant effect. Do not combine tilt, glow, morphing, and stagger simply because they are available.

The following eight patterns are a reusable vocabulary. Their numeric ranges are proposed QwenPaw tuning guidance, not claims about existing implementation or external library defaults.

### TILT GLARE

An interactive surface gently tilts in perspective while a soft radial reflection follows pointer or touch position. Release, pointer exit, and cancellation return it to rest with a damped spring.

Start with rotation capped around 2–4 degrees and a low-opacity highlight. Keep the hit area stable. Use this for occasional tactile preview surfaces; reading, editing, and dense controls should remain steady. Touch behavior must preserve scrolling and must not activate accidentally during a scroll.

**Interaction contract:** idle → pointer tracking or intentional touch contact → damped return. Keyboard focus receives an equivalent static highlight. Leaving, releasing, losing capture, or cancelling always clears the effect; a new contact can interrupt the return.

**Implementation recipe:** begin with the existing `InteractiveCard` wrapper. Use `motion/react` motion values for normalized pointer coordinates and springs for rotation. Measure against a stable outer hit area; map horizontal position to Y rotation and vertical position to inverse X rotation. Apply perspective to the parent and rotation to an inner visual layer. Bind the same coordinates to the center of a radial highlight, clipped to the surface and marked `pointer-events: none`. Update motion values rather than React state on every pointer frame. Keep geometry measurements current after resize and scroll. On touch, abandon the decorative effect when scrolling wins gesture arbitration.

**Verify:** center and edge tracking, rapid re-entry, touch scrolling, pointer cancellation, and text legibility. The surface must return to zero rotation without a snap or a stuck highlight.

**Reduced motion:** use a static border or tonal highlight without perspective or tracking glare.

### FLUID MORPH

A capsule trigger grows into a related panel through a continuous change in position, size, and corner radius. Use a highly damped spring with no obvious wobble. Closing restores the relationship to the trigger.

Preserve the perceived shell while introducing the panel's content at a readable size. Avoid stretching text and icons. Opening a modal still requires correct dialog semantics, focus placement, dismissal, and focus restoration.

**Interaction contract:** activate capsule → expand shell → reveal panel content; dismiss → retract shell → restore trigger. An interruption retargets from the visible geometry. The opening action executes once, and closing never activates the trigger underneath.

**Implementation recipe:** use the existing `SharedModal` foundation where applicable, retaining the accessible dialog layer. Give the trigger shell and panel shell a stable, instance-specific `layoutId`; use `AnimatePresence` to retain the departing visual during closure. Set final dimensions through layout styles and animate numeric corner radii from half the trigger height to the panel radius. Start near the existing wrapper's spring settings (`stiffness: 360`, `damping: 38`, default mass), then tune for a smooth settle. Fade content separately and use child layout correction where needed. Keep the source footprint in the layout, and remove any visually duplicated shell from keyboard and accessibility navigation. Coordinate fixed portals and scroll offsets explicitly. See [Motion layout animation](https://motion.dev/docs/react-layout-animations).

**Verify:** open-close-open during travel, viewport resize, long panel content, Escape dismissal, and focus restoration. No intermediate frame should expose two actionable copies or visibly stretch labels.

**Reduced motion:** switch directly to the final geometry, optionally using a brief crossfade.

### SHARED ELEMENT

A compact surface expands into a detailed surface while retaining recognizable container, background, and content anchors. Returning retraces that spatial relationship.

Coordinate container and contextual background scaling only where it helps explain the transition. Keep moving text legible, preserve scroll context, and avoid full-screen zoom as routine decoration. If the origin no longer exists, use a simple fade instead of inventing a destination.

**Interaction contract:** activate a compact object → expand that same object's identity → interact with detail → return to its origin. Unlike Fluid Morph, the continuity here belongs to an object and its content, not simply an action trigger.

**Implementation recipe:** use `motion/react` shared layout with stable entity-based IDs for the shell and any genuine shared visual anchors. Coordinate related participants with `LayoutGroup`; retain exiting content with `AnimatePresence`. Preserve the source's space and scroll position until the return completes. Give scroll containers `layoutScroll` and fixed motion roots `layoutRoot` when required by their structure. Keep asynchronous detail loading inside the destination shell so data arrival does not restart expansion. Any background scale should be slight, around 1 → 0.98, and isolated from fixed controls. Route transitions must retain the necessary animation participants; never delay navigation solely to play an effect.

**Verify:** return after scrolling, slow detail loading, rapid reversal, browser Back, and disappearance of the original item. Restore focus to the source or a meaningful surviving control.

**Reduced motion:** preserve content and focus continuity with a static replacement or crossfade.

### SNAP ODOMETER

A chart cursor follows horizontal input and settles onto a real data point; its associated numeric readout rolls smoothly to the same selected value.

The cursor, label, and value must share one selection state. Use tabular numerals, stable number widths, consistent precision, and units. Rapid scrubbing should retarget the latest value without a queue of stale animations. Provide keyboard navigation and readable text equivalents without announcing every animation frame.

**Interaction contract:** hover or drag across a chart → select the nearest valid sample → move the marker and roll the readout together. Left/Right selects adjacent samples, and Home/End selects the endpoints when the chart control has focus. Touch release leaves the selected sample inspectable.

**Implementation recipe:** start with `SnapTrend` and `@number-flow/react`. Convert the pointer into the chart's plot coordinates, excluding margins, and choose the nearest sample by rendered X position; do not assume evenly spaced timestamps. Store one selected sample ID or index and derive the marker, tooltip, and target number from it. Feed the actual numeric value into NumberFlow rather than implementing digit columns. Use Motion only for marker settling; during fast dragging, prioritize proximity to the finger over spring lag. Reserve readout width, keep units stable, and show missing values as missing rather than zero. Expose the selected value as accessible text; announce only useful selection changes.

**Verify:** irregular sample spacing, negative values, decimal and digit-count changes, empty data, rapid direction changes, and keyboard access. Marker and readout must never describe different samples.

**Reduced motion:** update the cursor and number directly with no rolling digits.

### BOTTOM SHEET

A sheet tracks vertical dragging, resists progressively at its bounds, and settles at a valid snap point using release position and velocity. The gesture should flow into the settling spring without a visible stop.

Provide explicit dismissal and keyboard access alongside dragging. Coordinate content scrolling with sheet dragging; account for safe areas and the software keyboard. Modal sheets manage focus and background interaction consistently, and restore focus on close.

**Interaction contract:** open → settle at an initial anchor → drag with direct tracking → release toward a valid anchor or permitted dismissal. Pulling beyond a bound produces increasing resistance. A slow release favors the nearby anchor; a deliberate flick may reach the next anchor based on velocity.

**Implementation recipe:** reuse `BottomSheet`, built on `vaul`, with controlled open state and content-appropriate `snapPoints`. The current wrapper exposes 0.5 and 0.9 viewport fractions in its tall configuration; these are existing examples, not universal anchors. Keep the active snap state synchronized with opening and viewport changes. Let Vaul own gesture recognition, scroll coordination, and settling; do not attach a competing Motion drag controller to the same sheet. Keep `Drawer.Title`, the explicit close control, overlay behavior, and focus restoration in the shared wrapper. Verify the installed package's velocity and resistance behavior before adding any wrapper-level adjustment. Constrain content height to the visible sheet and account for dynamic viewport height and safe-area insets.

**Verify:** slow drags, fast flicks, dragging at content scroll boundaries, interrupted settling, keyboard opening, and mobile keyboard appearance. No unreachable anchor, hidden close action, or accidental dismissal during content scrolling is acceptable.

**Reduced motion:** retain direct user control, remove decorative elasticity, and settle without a travel animation.

### CONIC GLOW

A fine conic-gradient outline and a diffuse glow beneath a surface create a restrained moment of emphasis. Use the QwenPaw orange family, a thin edge, and low-intensity light.

Reserve this for a focal interaction or meaningful temporary state. Keep it out of routine text surfaces and dense collections. Prefer a short activation over an indefinite breathing loop; stop when inactive or offscreen. The effect cannot be the only indication of progress or state.

**Interaction contract:** an explicit focal state activates the outline → a controlled sweep or gentle pulse acknowledges it → the surface returns to rest when the state ends. Routine hovering over a dense collection should not light up the entire collection.

**Implementation recipe:** start with `RunningGlow` and use Motion for playback and opacity. Place a rotating conic-gradient layer behind a fixed rounded mask or inset surface so only a roughly 1px edge remains visible. Keep the mask stationary as the gradient rotates. Add a separate orange glow beneath the lower edge, with a fixed blur; animate its opacity rather than its blur radius. Derive every stop from accent tokens and transparency. Keep both layers noninteractive and hidden from assistive technology. Start with one 1.5–2.5 second sweep and a low-opacity glow. If a persistent state requires repetition, provide a way to stop the decorative animation and pause it when hidden or offscreen; static status remains visible.

**Verify:** clipping at corners, neighboring content, dark-theme brightness, scrolling cost, offscreen suspension, and state termination. A fallback solid outline must retain the same meaning.

**Reduced motion:** use a static orange outline without rotation or breathing.

### STAGGER CASCADE

A small group enters with a short stagger and a subtle upward spring, helping the eye follow a coherent arrival.

Start around 20–40ms between items and 4–8px of travel. Cap total stagger delay around 200ms; long or virtualized collections must not make people wait. Do not replay the entrance after routine edits or every scroll. Keep overshoot barely perceptible.

**Interaction contract:** reveal a new group → establish its first item immediately → let nearby items settle in reading order. Adding one item animates that item; updating or reordering an existing group must not replay its entrance.

**Implementation recipe:** reuse `Cascade` with Motion variants or per-item transitions. Animate opacity and Y translation using stable item keys. Bound each delay with `min(index × stagger, 0.2 seconds)` and animate only the newly introduced visible group. Keep entry state separate from filtering, selection, and background refresh state. Use a strongly damped spring; do not add a second bounce to nested children. The layout should occupy its final space from the beginning. If keyboard focus enters an item before its reveal finishes, make that item fully visible immediately.

**Verify:** large collections, insertion, filtering, virtualized scrolling, repeated opening, and early keyboard input. The effect must not defer data availability, hide focused controls, or cause layout shifts.

**Reduced motion:** display the group together without travel or stagger.

### PRESS SCALE

A button compresses immediately toward `scale(0.96)` with a restrained inset shadow, then releases with a short spring and a slight overshoot where appropriate.

Keep the hit target stable and the label legible. Small or dense controls may use a milder scale or tonal feedback. Support cancellation and keyboard input; do not apply spring feedback to disabled controls. Visual tactility does not require sound or device vibration.

**Interaction contract:** contact → immediate compression and inset depth → release inside commits once and settles → release outside cancels and settles. Keyboard activation follows native button semantics, including Space cancellation and Enter activation as applicable.

**Implementation recipe:** reuse `PressFeedback` with a semantic button and Motion press handling such as `whileTap`. Transform an inner visual layer when needed to preserve a stable outer hit target. Start at scale 1, compress toward 0.96, and spring back to 1; tune damping for at most one very small overshoot, visually below about 1.01. Use a subtle inset-shadow state instead of animating a large shadow blur. Let native click handling own activation rather than executing the action in both pointer and keyboard handlers. Keep focus rings outside clipped visual layers, reset on cancellation and disabled-state changes, and allow repeated presses to retarget the spring immediately.

**Verify:** pointer down/up, drag-away cancellation, rapid repeated presses, Space/Enter, loss of focus, and a control becoming disabled mid-press. One completed activation must produce one action.

**Reduced motion:** use an immediate fill or inset-shadow change without scaling or rebound.

## Implementation discipline

Use established packages and existing shared components for animation, gestures, accessible interaction, and assets. Do not write a custom spring solver, drag engine, number ticker, or icon set for these effects.

The current dependency set in the active workspace's `console/package.json` already includes:

| Need                                        | Existing package                      |
| ------------------------------------------- | ------------------------------------- |
| Springs, presence, and shared layout motion | `motion`                              |
| Drawer and sheet foundation                 | `vaul`                                |
| Animated numeric values                     | `@number-flow/react`                  |
| Dragging and sortable interactions          | `@dnd-kit/core`, `@dnd-kit/sortable`  |
| Wheel selection                             | Native CSS scroll snap and `scrollTo` |
| Interface icons                             | `lucide-react`                        |

Duration wheels use native scrolling for momentum and snapping, commit on `scrollend`, and use instant external positioning under reduced motion. Keep dependency distributions unmodified; application-specific transitions belong in the host UI.

Reuse the project's wrappers before adding a dependency. Apply QwenPaw tokens and behavior to package primitives rather than copying a showcase's entire appearance. Rare UI is a reference for interaction craft; adopting its code is a separate implementation decision that requires checking suitability and license terms.

## Perceived and runtime performance

Performance is part of interaction quality. Optimize the delay the user experiences and verify the bottleneck before changing architecture or removing useful behavior.

- Respond to input on contact, but reserve success treatment for confirmed completion. When work takes time, keep the source action and its status visibly connected.
- Preserve a useful shell during navigation and refresh. Prefer local pending feedback over replacing an entire usable page with a spinner.
- Load editors, visualizations, large media, and infrequently used panels when their capability is requested when doing so improves measured startup or interaction cost.
- For long or expensive collections, measure rendering and interaction cost before choosing pagination, virtualization, incremental rendering, or simpler row content. Do not virtualize small lists by default.
- Keep multi-megabyte parsing, serialization, recursive traversal, syntax highlighting, image decoding, and deep cloning out of synchronous interaction paths. Bound or defer unavoidable work and preserve cancellation where practical.
- Avoid broad subscriptions and unstable object identities that redraw unrelated regions. Memoization must address measured or structurally evident repeated work, not decorate every component.
- Prevent layout shift by reserving stable space for asynchronous content and by keeping fonts, media dimensions, and temporary states predictable.
- Treat bundle size, network waterfalls, long tasks, interaction latency, and memory growth as measured signals. A performance claim requires before-and-after evidence from an appropriate build or browser profile.

Feature documents may define tighter budgets for a critical flow. Do not invent universal numeric limits without a measurement environment, representative data, and an owner for the resulting gate.

## Accessibility and quality floor

Accessibility is part of the material and interaction design, not a separate visual mode.

- Provide semantic controls, a logical focus order, visible focus, and keyboard equivalents for gestures.
- Use a minimum contrast target of 4.5:1 for normal text and 3:1 for large text, essential control boundaries and visible keyboard focus indicators against adjacent colors. Test the actual composited colors, especially orange, translucent surfaces, and secondary text.
- Honor reduced motion throughout the component hierarchy. Provide solid materials for reduced transparency and stronger boundaries for increased contrast.
- Preserve legibility with zoom, enlarged text, long content, and narrow viewports.
- Keep decorative motion out of assistive-technology announcements. Communicate meaningful state changes at a useful cadence.
- Review interrupted motion, rapid repeated input, pointer cancellation, and scroll performance as carefully as the ideal animation.

## Design review checklist

Use this checklist for each design or implementation review. It is a reusable quality gate, not a record that the current application has passed these checks. Complete the applicable [rendered and interaction checks](#implementation-quality-gates) before claiming implementation completion.

- [ ] The built-in theme uses QwenPaw Orange `#FF7F16` and its `#FF9D4D` variant; custom themes take precedence through semantic tokens.
- [ ] Static controls, gradients, glows, and in-progress interactions follow the active custom theme in light and dark modes without reverting to hardcoded defaults.
- [ ] Colors come from semantic tokens, with tested foreground contrast and clear status meaning.
- [ ] Type, icons, baselines, spacing, and corners form a coherent hierarchy.
- [ ] Visible copy is concise; secondary explanations use contextual help accessible by hover, focus, and touch, while essential labels, states, and errors remain visible.
- [ ] Make a final pass to remove redundant labels, decoration and containers. Keep related content together without excess nesting or empty space. Preserve units, scope, risks and recovery actions.
- [ ] Routine loading, empty, and recoverable error states use the least visual weight that keeps the next action clear.
- [ ] The page has one dominant task and does not rely on generic or decorative template patterns.
- [ ] Light and dark themes preserve readable material separation.
- [ ] Responsive layouts preserve reading order, touch access, and useful density.
- [ ] Applicable loading, empty, partial, stale, pending, error, offline, and permission states have coherent actions and recovery.
- [ ] Rapid repetition, interruption, cancellation, and late asynchronous results preserve the latest user intent.
- [ ] Motion explains an interaction, remains interruptible, and uses one clear focal effect.
- [ ] Thoughtful control combinations simplify one intention; related visual feedback shares one semantic state.
- [ ] Magnetic boundaries are discoverable, stable under jitter, and equivalent through keyboard input.
- [ ] Reduced motion, keyboard, touch, focus restoration, and screen-reader behavior are considered.
- [ ] Existing packages and shared primitives are reused before introducing new machinery.
- [ ] Selectors and layout changes stay local to the affected component; unrelated spacing and controls remain unchanged.
- [ ] Performance recommendations are supported by bundle, network, rendering, or interaction evidence rather than intuition alone.
- [ ] Actual visual and interaction checks support any claim of implementation completion.

## References and interpretation

- [Apple: Designing Fluid Interfaces](https://developer.apple.com/videos/play/wwdc2018/803/) — direct manipulation and continuity of interaction.
- [Rare UI](https://www.rareui.com/) and its [notification bell reference](https://www.rareui.com/components/notificationbell) — small, state-linked interactions and coordinated numeric feedback. Its official component description was reviewed; the live showcase was unavailable during this revision.
- The two user-supplied images — proportional corners, aligned bento composition, tonal separation, and soft light. Their numeric shortcuts are interpreted as visual suggestions, not official Apple rules.
- The eight user-supplied effect briefs — the source of the motion vocabulary above.
- The user-supplied thinking-budget reference and description — the source of the magnetic enable rail, integrated Off/On boundary, and coordinated rolling readout. The specified thresholds and timing are QwenPaw proposals, not measurements of the reference animation.
- `console/src/styles/tokens.css` in the active workspace — current theme color definitions; `console/package.json` — available implementation dependencies.

This document defines the intended QwenPaw language. It does not assert that every existing screen already conforms to it.

## Implementation quality gates

### Inspect the complete task

For a page review, record the deepest state actually exercised for each branch. Use these five levels to identify gaps, without treating a parent screenshot as proof of its children.

| Level | Inspect | Evidence |
| --- | --- | --- |
| L1 Host | Direct and embedded routes, title ownership, gutters and maximum width | Same viewport, sidebar, zoom and content edges |
| L2 Content | Identity, status, filters, groups and entry points | Normal, empty and failed loads with the same object scope |
| L3 Editor | Dialog, sheet, secondary confirmation and exit | Opener, initial focus, scrolling to the last action, dismissal and restored focus |
| L4 Control | Field, label, unit, help, switch, picker and exact input | Compare with a working consumer. Record reuse, change or deliberate difference, constraints and commit timing |
| L5 Dependencies | Expanded sections, conditional fields, invalid drafts, permission changes and stale responses | Trigger, visible feedback, affected object, request and recovery. Separate intercepted requests from persistence and runtime effects |

Exercise siblings together when they can coexist. Check the return transition after hiding a field. Keep essential risks visible and make supplemental help operable without activating its associated control. A table may scroll internally when columns compete for space. Fixed columns must leave room to inspect the record before acting. Distinguish a failed read from a confirmed empty result.

This section turns the preceding design principles into repeatable implementation checks. Use the target workspace's repository instructions together with this shared document. These gates constrain the quality of the requested change; they never authorize adjacent restyling, cleanup, or feature work. They apply to new pages, material UI changes, and bug fixes whose behavior or presentation changes. They do not require every check for a copy-only or invisible refactor; record why an omitted check cannot affect the result.

### Settings in their host

- Check the same primary task in each supported host. Measure the usable area after navigation and sticky elements. Keep the heading aligned with the content at wide widths. Where the approved design shows a first-screen action, preserve its entire hit area on narrow screens.
- Show a recoverable failure once, next to the affected control. Keep the last item and its feedback visible together. Preserve the submitted value when safe, clear secrets, and restore focus only if the user has not moved on. A failed read after an acknowledged write calls for another read.
- Distinguish the active identity from the owner of a stored credential or draft. Use identifiers the service provides. Name the affected object and what remains, recheck the target on confirmation, and stop if it changed. Avoid exposing identifiers in the ordinary collapsed state unless needed to distinguish the target.

### Collection search and recovery

- Distinguish immediate filtering (including host-debounced reads) from an explicitly submitted draft. Use a leading search glyph for local filters and an explicit submit button for remote catalogs. A URL-backed, Enter-only feed may keep its keyboard submit behavior. The host owns routing, scope, debounce, pagination, cancellation and request ordering.
- Keep the search glyph at 16px with a 2px stroke. In extension toolbars verify 36px desktop and 44px coarse-pointer control height in both empty and filled states. At default scale reserve at least 80 CSS pixels of editable input after affixes and clear/submit actions at 320px. Reflow neighboring actions before clipping. Retain the existing 40/44px collection toolbar variant.
- Show a slash key hint only where the host owns that shortcut. Do not capture it from an editor, composition, menu or dialog. Make clear an accessible, keyboard-reachable action. Clear the query once, preserve unrelated filters and restore input focus. IME confirmation and cancellation must not submit or clear. Avoid remounting a search input on its own URL update.
- On market return, restore safe filters and position only for the matching history entry, owner and destination. Yield to manual scrolling or keyboard navigation while results arrive. Never restore pending submissions or credentials from history.
- Show initial-load failure once at its retry action. Clear stale errors on recovery. Keep manual refresh and write feedback distinct. For uncertain writes follow [result handling](#report-graphics-and-uncertain-results).
- Use readable control ink for selected text. Check secondary labels and enabled solid action text separately against their actual backgrounds at rest, hover and press. Keep disabled and destructive controls distinct. A bright brand fill in dark mode can still need dark lettering.

### Report graphics and uncertain results

- Preserve the report’s scale, domain and legend in shared wrappers. Use a tested data palette. Measure final canvas opacity against the plot surface (4.5:1 for text, 3:1 for necessary marks, excluding decorative grids). Provide exact values without hover or hue. Restoring a series must preserve its identity, values, geometry and active date. Raster equality alone cannot establish correctness.
- Distinguish empty, single-point, missing and zero data. Show a mark or value for a single observation. Fill gaps only when the data contract defines zero.
- Reserve uncertain starts on their original target. With a valid ID, query that task. Without one, explain how to verify it and suppress empty lookups and blind retries. Never clear unresolved work as finished. Allow a new start after explicit rejection, confirmed terminal failure or cancellation. Apply [repeat safeguards](#stability-review) to intentional repeats.
- Only the latest request in scope may update a report. On confirmed loss of access clear protected rows, choices, selections and metadata together. On temporary failure preserve safe filters for retry.

### Recoverable filters and concurrent fields

- A correctable filter error must keep the filter editable and suppress stale row actions. Match the API's counting unit, including non-BMP characters. Preserve the user's input on rejection. Authentication and permission failures must still block access.
- A successful field write supersedes snapshots begun before that write completed. Preserve independent fields from a valid refresh. Scope completions to the active object and test both completion orders.
- A shared control owns its accessible interaction and state paint. Hosts retain view persistence, report defaults, range limits and dependent filters. When compact mode hides the focused choice, restore focus to the remaining choice only if the user has not moved elsewhere.
- In a bounded wizard, align the header and first task to the same reading edge in both hosts. Verify small step numbers, tags, current page numbers and text actions against their rendered backgrounds, including dark and custom themes. A semantic token alone does not guarantee readable text.

### Verification principles

- Keep existing user environments read-only during Console verification. Use intercepted requests or a disposable, isolated test environment for writes, data seeding and fault injection. Verify the target data directory first and redact private data from evidence.
- Verify the rendered product, not only JSX and styles. Static review cannot prove layout, focus order, computed contrast, animation, or responsive behavior.
- Test the states and inputs that users can actually reach. Do not report a theoretical issue as observed behavior without a real path or representative fixture.
- Apply checks to the changed behavior and affected consumers. Use focused checks for local fixes and the applicable matrix for new navigation, editors, dialogs and workspaces. The checklist does not authorize adjacent changes.
- Keep evidence reproducible. Record the route, viewport, theme, input method, data state, and command or browser action that produced a result.
- Distinguish static reasoning from executed verification. Never describe an unrun check as passed.
- Treat external design and performance guidance as hypotheses. QwenPaw's requirements, repository behavior, and measured results remain authoritative.

### Before implementation

Record the following in the task plan or feature design:

| Decision          | Required answer                                                                                        |
| ----------------- | ------------------------------------------------------------------------------------------------------ |
| User job          | What should become easier, clearer, or safer?                                                          |
| Primary action    | Which action or reading task owns the visual hierarchy?                                                |
| Existing pattern  | Which shared component, token, or interaction already fits?                                            |
| Change boundary   | What is the smallest component and style surface that can satisfy the request?                         |
| Applicable states | Which loading, empty, partial, stale, pending, success, error, offline, or forbidden states can occur? |
| Risk              | What can be lost, duplicated, hidden, delayed, or misinterpreted?                                      |
| Evidence          | Which rendered checks and focused tests will prove the result?                                         |

For a material redesign, describe one intended visual direction before editing. The direction must name the hierarchy, density, surface treatment, and signature detail in QwenPaw terms. Do not present several unrelated design systems when the product language already determines the answer.

### Required state coverage

Exercise every applicable user-visible state. A state can be excluded only when the underlying contract makes it unreachable. Coverage requires correct behavior and recovery, not a bespoke visual treatment; reuse a compact existing pattern unless stronger emphasis is justified by impact.

| State     | Check                                                                                    |
| --------- | ---------------------------------------------------------------------------------------- |
| Initial   | No premature empty, error, or permission message flashes.                                |
| Loading   | The layout remains stable and the status has appropriate semantics.                      |
| Empty     | The message distinguishes no data from failed data and offers a relevant next step.      |
| Partial   | Usable content remains available while the failed or pending region is identifiable.     |
| Stale     | Existing content remains readable and its refresh state is honest.                       |
| Pending   | Repeated activation is controlled and unconfirmed work is not shown as complete.         |
| Success   | The confirmed result appears at the source of the action without redundant interruption. |
| Error     | Input is recoverable and the message describes the operation and next useful action.     |
| Offline   | Connectivity loss is distinct from authorization, validation, and server failure.        |
| Forbidden | The unavailable capability and reason are understandable; the UI does not look broken.   |

For asynchronous flows, also check rapid repetition, a second action before the first resolves, cancellation or dismissal, navigation away, and an older result arriving after a newer one.

### Rendered experience matrix

Use the product's declared support matrix when it exists. Otherwise, use these representative checks for web surfaces and add desktop-window constraints relevant to the feature.

| Dimension              | Minimum checks                                                                              |
| ---------------------- | ------------------------------------------------------------------------------------------- |
| Viewport               | 375px mobile, 768px tablet, 1280px desktop, 1920 × 1080 and 2560 × 1440 wide desktop |
| Zoom and text          | 200% browser zoom or equivalent enlarged text                                               |
| Theme                  | Built-in light and dark. For theme-sensitive changes, add a custom accent that tests contrast. |
| Content                | Short and long labels, Chinese and English, empty values, and representative dense data     |
| Input                  | Pointer, keyboard-only, and touch behavior when the surface supports touch                  |
| Motion                 | Default motion and reduced motion                                                           |
| Direction and overlays | Scrolled content, open overlays, and software-keyboard or safe-area effects when applicable |

At each applicable point, verify:

- No page-level horizontal overflow, clipped essential content, or unreachable action.
- Reading and focus order still match the visual order.
- Touch targets changed by the task remain usable without compressing labels or broadly resizing unrelated controls.
- Dialogs, popovers, sheets, and menus remain inside the usable viewport.
- Move focus into temporary UI as appropriate. On dismissal, preserve any valid destination the user has chosen. Otherwise return to the original trigger if it still represents the same object in the current context, or to a meaningful surviving control. Reordering, filtering and switching workspaces must not send focus to an unrelated object.
- Selected, disabled, pending, success, warning, and error states remain distinguishable without color alone.
- Long content wraps, truncates with an accessible full value, or uses deliberate scrolling; it never disappears accidentally.
- Near each affected layout breakpoint, combine long translated actions, status messages and short object names in the same row. Allow the row to reflow while keeping names identifiable, essential actions reachable and touch targets separate.
- Theme changes update static and animated accent treatments without leaving hardcoded remnants.

### Visual quality review

- Confirm one dominant page task and a clear first point of attention.
- Check alignment of shared edges, text baselines, icon optical centers, and nested contours.
- For new or intentionally redesigned surfaces, confirm that spacing comes from the shared scale and density reflects the task. For focused fixes, preserve unrelated existing spacing.
- Remove cards, borders, badges, glows, gradients, labels, and motion that do not communicate structure, state, or affordance.
- Compare repeated controls for consistent geometry and behavior while preserving meaningful hierarchy between regions.
- Review real copy. Labels name the action precisely, errors offer a recovery path, and fabricated metrics or marketing filler are absent.
- Inspect both the calm default state and the busiest valid state. A sparse screenshot alone cannot prove the design.

### Accessibility review

Static source review:

- Prefer native semantic elements and established accessible primitives.
- Give controls unique, contextual accessible names; repeated icon buttons cannot all be announced as only “Settings” or “Delete.”
- Associate labels, help, validation, and errors with their controls.
- Define accessible names, values, and keyboard behavior for composite or gesture-driven controls.
- Keep essential status in text or semantics rather than color, position, or motion alone.

Rendered verification:

- Traverse the complete flow with the keyboard and confirm visible focus.
- When search opens a collapsed setting, wait for the intended control to become available. After expansion, verify focus and visibility inside every scrolling ancestor. Repeating the search must keep the view stable. Cancel the handoff if the user moves focus or the result expires. Focusing a button must never activate it.
- Check focus containment in temporary layers. Verify the active element at dismissal, after the exit transition and on the next Tab or Shift+Tab. Include a rapid close during a view change when applicable.
- Measure composited contrast against adjacent surfaces for text, control boundaries, both switch states and actual keyboard focus. Check letter fallbacks with images unavailable. Verify normal, dark and high-luminance custom themes.
- Confirm useful loading, completion, and error announcements without noisy repeated updates.
- Verify zoom, enlarged text, reduced motion, and touch alternatives for pointer gestures.

Automated accessibility output is supporting evidence, not proof that the experience is understandable or fully keyboard operable.

### Stability review

- Repeat primary actions rapidly and confirm that one intended action produces one result.
- Interrupt animations and requests with a second action. The newest intent must remain authoritative.
- Test invalidation before dispatch separately from late completion after a context change. Recheck the target and eligibility before sending. A late success, error or follow-up read must not overwrite a newer draft, replace another object's state, dismiss unrelated UI or steal focus.
- Bind writes to the original owner and object. Recheck eligibility and unresolved attempts at dispatch, including confirmations already open elsewhere. Use [result handling](#report-graphics-and-uncertain-results) when acceptance is uncertain.
- For repeatable external effects, protect in-flight and unresolved attempts across owner changes and navigation. Test reload and a second tab. Keep only necessary reconciliation metadata, including attempt time. Distinguish request from completion time. A list reload, empty history or unrelated run proves nothing about acceptance. Allow history refresh. Require explicit acknowledgement for an intentional repeat. A browser guard must never queue a duplicate. Document its lifetime and any separate server guarantee.
- For automatic saves test successive edits, blur, target switches and failures. Preserve recoverable input and distinguish pending, persisted and effective values.
- Before restoring a failed draft or retrying a write, check the target and the saved snapshot on which the draft was based. An observed deletion invalidates the old draft even if the ID and directory return. On conflict, explain why the write stopped and offer a fresh read. Verify that reloading clears stale failure feedback without another write.
- Dismiss or navigate away during pending work and check for stale updates, orphaned overlays, leaked listeners, and console errors.
- Simulate request rejection after optimistic UI and verify rollback, retained input, and recovery.
- Change theme, locale, viewport, and data while overlays or long-running states are active.
- Verify stable identity and keys for reordered, filtered, virtualized, or streamed collections.
- Check cleanup for timers, subscriptions, observers, global listeners, object URLs, and cancellable work touched by the change.

Focused unit or component tests should cover deterministic state transitions and known regression shapes. Browser verification should cover integration behavior that DOM mocks cannot prove.

### Performance review

Start with evidence appropriate to the suspected cost:

| Signal                | Suitable evidence                                                         |
| --------------------- | ------------------------------------------------------------------------- |
| Startup or route cost | Production-like bundle report and network waterfall                       |
| Slow interaction      | Browser performance trace and long-task or render analysis                |
| Excessive redraw      | React profiling with representative state and data                        |
| Large collection      | Render, scroll, filter, and selection measurements at representative size |
| Layout instability    | Recorded layout shifts and the responsible elements                       |
| Memory growth         | Repeated open-close or navigation cycle with heap or listener evidence    |

Rules:

- Reproduce and measure before optimizing unless the defect is a direct unbounded synchronous path.
- Use representative data and document the environment; a fast development machine is not a universal baseline.
- Prefer removing work, narrowing subscriptions, and loading on demand before adding memoization or architectural complexity.
- Do not lazy-load the content that defines the first useful view without measuring the tradeoff.
- Do not claim an improvement from source inspection alone. Report comparable before-and-after measurements.
- Preserve accessibility, cancellation, and error states while optimizing. Faster incomplete behavior is not an improvement.

### Focused validation

Choose the smallest commands that exercise the changed surface. Do not run the full frontend build, formatter, or test suite unless the task explicitly requires it.

Typical focused evidence includes:

- Affected Vitest files or a new regression test.
- Type checking scoped through the repository's supported command when available.
- ESLint or Prettier checks limited to changed files.
- Browser checks on the affected route and representative viewports.
- Console and network inspection during the changed interaction.
- A production-like bundle or performance trace only when making a performance claim.

### Completion record

Summarize UI work with:

```markdown
### Verification

- Static checks: <commands and results>
- Rendered checks: <route, viewports, themes, and states>
- Interaction checks: <keyboard, pointer/touch, interruption, and failure paths>
- Performance evidence: <measurement or “not claimed / not measured”>
- Not verified: <explicit remaining platforms, states, or tools>
```

A design is not complete merely because the default screenshot looks polished. Completion requires the applicable states to remain understandable, responsive, recoverable, and consistent with QwenPaw under real interaction.
