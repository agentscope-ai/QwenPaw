# Visual review for Console collections

Follow [collection cards and rows](../../design.md#collection-cards-and-rows). Check the relevant tasks on the target revision using isolated data.

## Seven reference flows

| Page | Repeatable task | Evidence that matters | Boundary |
| --- | --- | --- | --- |
| Tools | With 43 items and 27 enabled, search for one enabled item, then no matches. Open the global disable review and cancel. | 27 targets both times, with 26 then 27 outside the filter. Cancel is focused and no item changes. | A filtered list does not narrow an approved global command. |
| Skills | Toggle presentation, open details from a normal row and dismiss. Enter selection separately. | A plain click does not edit. The selection control and command menu do not open details. | View changes preserve the filtered set. |
| Skill Pool | Find an outdated built-in entry, inspect its update action and check the selection near the bottom of a long collection. | Updates appear only where eligible. Scope and conflicts remain visible before propagation. | A library update and distribution to workspaces have different effects. |
| MCP | Compare an empty service list, a search with no results and restricted visibility. | Each offers the appropriate next action. List and card disclose the same allowed services. | A view switch cannot grant management access. |
| Runtime settings | Compare a small retry count, an exact value and a named retention preset. | Keyboard entry, bounds and reset preserve the original field's meaning. | A zero value may have a field-specific meaning. |
| Models | Turn a version off in a draft, cancel, switch variants and check a bounded reasoning budget. | Saved state survives cancellation. Check results stay with their target. | A capability check alone cannot persist a draft or guarantee future availability. |
| Plugins | Focus Update on an installed plugin. Review and cancel. Filter to one item, review all updates, then simulate a partial failure. | Confirm the version pair and hidden targets before applying. Retry only failed targets. | Source search, installation version and an installed update have different scopes. |

## Cross-page checks

At 1920 × 1080 and 2560 × 1440 CSS pixels, compare the same data, zoom and sidebar state in every supported host. Record the available and actual content widths, left and right gutters, trailing action alignment and overflow. Check the [wide desktop contract](../../design.md#page-layout-and-shared-controls), including an uncapped sibling and a page with its own frame when the host changes. Review a sparse collection and a populated form below the fold.

Use the [layout reference](../../design.md#page-layout-and-shared-controls) and compare like hosts. Switch pages without resizing, then narrow the window and return. Repeat on the direct route and the settings entry where supported. Record both viewport and usable content width. Capture one navigation transition with the sidebar held constant.

| Compare | Expected evidence | Legitimate difference |
| --- | --- | --- |
| Tools, Skills, Skill Pool | Title, search, filters and view controls align. Check a normal row next to an update. Click the description and then a nested control separately. | Tools and the pool can group items. Skills can start directly with results. Batch targets differ. |
| MCP and Plugins | A nested toolbar aligns with its own section. A failed service or plugin keeps its reason and action. Check compact return. | MCP separates managed services. The extension host retains navigation. Plugins can temporarily fall back to cards. |
| Runtime and Models | The first title line and content edge stay aligned. Check context, primary action and keyboard traversal. | Runtime uses section navigation. Models exposes defaults before its provider collection. |

For shared layout changes, inspect a narrow phone, a medium host and a wide host. Check the compact boundary at 767, 768 and 769 CSS pixels where applicable. Test long localized text, text enlargement, dark theme and keyboard focus. Record where wrapping starts. A change fails if a control is clipped, a nested action triggers its row, a page heading is duplicated, or navigation silently discards a pending choice. Report any untested branches.

## Compare a good default with a failure

- A normal row shows a name and one differentiator. An ambiguous name can also show an ID. A repeated ID, author, date and current-version badge can hide the one item needing attention.
- Reserve the trailing action area for the next likely action and overflow. A red removal button on every row competes with repair. Put removal in a labelled menu, show the target and return focus after cancel.
- Compare one normal row and one update at 1280 and 831 CSS pixels. Let the description shorten before a version pushes one row taller. Allow wrapping for essential content or enlarged text. Inspect actual pixels and the keyboard path.
- Test the shell, direct entry and one real deep link using synthetic identifiers. Record applied search separately from input, global scope separately from visible results, and confirmed writes separately from successful reloads.

## Independent review

Use one shared fixture and one stress fixture. Withhold competing proposals for the same task until the independent first draft is frozen. Record the author, revision, source of permissions, actions moved or removed, failure recovery and untested conditions. Ask a reviewer to compare the same viewport and data. Give a separate conclusion on visual hierarchy, interaction and engineering readiness. Do not release on a screenshot or a test count alone.

## Direct selection

Compare the same objects and host before and after. Use isolated data for writes.

1. Put two identical titles, a long title and a failed item in one set. Compare the default and alternate sort. Inspect a short name beside the sidebar and a last-row detail. Copy, close, then Tab. Confirm the same object and logical next control.
2. Rename in place. Compose text, press Enter during composition, cancel, clear, fail, switch records and retry. Check payload, owner and single submission. Recheck the sidebar's own rules and the scheduling detail when shared code changes.
3. Record the steps to restore two rows. With a pointer or keyboard, reveal the first check, then select by name. The title stays put and detail stays closed. Page-select, add a row on page two, filter to zero and review all hidden targets. Escape preserves selection and sends no request. Deselect the last item to resume browsing.
4. On a phone, use both explicit entry and long press. Scroll and cancel a press. Append rows, reach the last item, then exit without returning to the top. Check large touch devices, keyboard focus, safe area, actual host edges and compact transition ±1 px.
5. Fail one of two writes. Add a different selection before retrying. Only the original failed ID may be retried. Fail the refresh, verify stale actions cannot write, then recover. Changing agent or collection scope must clear stale selection. Report any unsupported path separately.
