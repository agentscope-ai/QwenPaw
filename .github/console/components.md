# Console component catalog and reuse boundaries

Start from the [governance guide](README.md). Paths below are relative to [console/src](../../console/src/). Verify the target revision before claiming work. A source file in a local checkout does not establish that a community contributor can import it.

## Verified controls

Follow these imports before creating a new control. Both consumer links point to render sites. Review styles and tests at the same revision. Tests are starting points. Reproduce the listed boundary on the affected page.

| Source | Consumers | Ownership and counterexample | Test |
| --- | --- | --- | --- |
| [SearchField](../../console/src/components/interaction/SearchField.tsx) | [AppCenter](../../console/src/pages/AppCenter/index.tsx) · [AppMarket](../../console/src/pages/AppCenter/AppMarket.tsx) | Local typing vs explicit submission. Host owns request timing and retained query. Test clear and IME submission. | [Cases](../../console/src/components/interaction/SearchField.test.tsx) |
| [ViewToggle](../../console/src/components/interaction/ViewToggle.tsx) | [CollectionToolbar](../../console/src/pages/Agent/CollectionToolbar.tsx) · [SkillsToolbar](../../console/src/pages/Agent/Skills/components/SkillsToolbar.tsx) | Emit card or list. Host owns preference, compact fallback and selected IDs. Do not add a second view without a task. | [Cases](../../console/src/pages/Agent/CollectionToolbar.test.tsx) |
| [DateRangeControl](../../console/src/components/interaction/DateRangeControl.tsx) | [AgentStats](../../console/src/pages/Settings/AgentStats/index.tsx) · [TokenUsage](../../console/src/pages/Settings/TokenUsage/index.tsx) | Inclusive dates and optional maximum. Report owns timezone, default window and aggregation. Test midnight and one-day ranges. | [Cases](../../console/src/components/interaction/DateRangeControl.test.tsx) |
| [CopyableValue](../../console/src/components/interaction/CopyableValue.tsx) | [Checkpoints](../../console/src/pages/Agent/Checkpoints/index.tsx) · [SessionDetail](../../console/src/pages/Control/Sessions/components/SessionDetail.tsx) | Display a compact label and copy the full permitted value. Protect secrets upstream. Change target while a copy fails. | [Cases](../../console/src/components/interaction/CopyableValue.test.tsx) |
| [ServiceCard](../../console/src/components/interaction/ServiceCard.tsx) | [ACPCard](../../console/src/pages/Agent/ACP/components/ACPCard.tsx) · [MCPClientCard](../../console/src/pages/Agent/MCP/components/MCPClientCard.tsx) | Separate configure from toggle. Host owns access and availability. A managed service may forbid editing. | [Cases](../../console/src/components/interaction/ServiceCard.test.tsx) |
| [NumberStepper](../../console/src/components/interaction/NumberStepper.tsx) | [ACPDrawer](../../console/src/pages/Agent/ACP/components/ACPDrawer.tsx) · [ChannelDrawer](../../console/src/pages/Control/Channels/components/ChannelDrawer.tsx) | Host supplies range, precision and units. Check direct typing, blur and invalid input. Keep free text out. | [Cases](../../console/src/components/interaction/NumberStepper.test.tsx) |
| [ConditionalSetting](../../console/src/components/interaction/ConditionalSetting.tsx) | [Heartbeat](../../console/src/pages/Control/Heartbeat/index.tsx) · [ReMeLightMemoryCard](../../console/src/pages/Agent/Config/components/ReMeLightMemoryCard.tsx) | Host decides which fields remain independent when off. Check draft retention and focus before collapsing. | [Cases](../../console/src/components/interaction/GovernanceControls.test.tsx) |
| [ResponsiveDetail](../../console/src/components/interaction/ResponsiveDetail.tsx) | [SessionDetail](../../console/src/pages/Control/Sessions/components/SessionDetail.tsx) · [ScheduleSummary](../../console/src/pages/Control/CronJobs/components/ScheduleSummary.tsx) | Read-only context at the trigger or in a compact layer. Keep long editing local. Return focus after dismissal. | [Cases](../../console/src/components/interaction/GovernanceControls.test.tsx) |
| [ActionConfirmation](../../console/src/components/interaction/ActionConfirmation.tsx) | [Inbox](../../console/src/pages/Inbox/index.tsx) · [JobAction](../../console/src/pages/Control/CronJobs/components/JobAction.tsx) | Host owns target, side effect and retry eligibility. Cancel safely. Losing a receipt does not permit replay. | [Cases](../../console/src/components/interaction/GovernanceControls.test.tsx) |

**Keep local for now.** A Sessions selection bar owns loaded scope while a distribution flow needs a destination. Environment, market and usage empty states have different recovery actions. Share a frame only after checking two compatible callers. A dependency notice can share layout without deciding whether installation is allowed. Keep retry decisions and automatic saving with the feature.

See [card states](../../design.md#card-state-combinations) before sharing pointer styling. Keep independent controls as siblings. A static plugin body must not inherit a full-card click target.

## Layout integration

Apply [page layout and shared controls](../../design.md#page-layout-and-shared-controls) before extracting a component. Toolbar, card grid and list describe responsibilities. Verify exports on the target branch before choosing an implementation.

1. **Choose the title owner.** A standard [PageShell](../../console/src/components/PageShell/index.tsx) renders its own heading and supports `description`, `center`, `extra` and `subRow`. A compatibility shell can supply the outer accessible heading for an existing visual header. Nested shells suppress the additional page heading. Check the rendered heading tree. Avoid mounting a second header for spacing.
2. **Use the existing header slots.** [PageHeader](../../console/src/components/PageHeader/index.tsx) accepts `items` or `parent` and `current`. Place short context in `afterBreadcrumb`, page actions in `extra`, secondary navigation in `subRow`. Test a long title and both action groups before using `center`. Check [SettingsCenter](../../console/src/pages/SettingsCenter/index.tsx) and its [host styles](../../console/src/pages/SettingsCenter/index.module.less) before adjusting child padding. Models and extension hosts can follow different paths.
3. **Compare two consumers.** Skills and Skill Pool pass collection state to SkillsToolbar, which renders CollectionToolbar in that mode. Its standalone branch has a separate input and view switch. Inspect their imports on the target revision. Keep the skill source, propagation, update eligibility and selection rules with each page. Tools has grouped results and global commands. MCP has separately managed services. Plugin search has source-specific submission rules. Compare the controls before sharing behavior.
4. **For collections supporting both views, test the alternative presentation.** Use the same objects in grid and list. A card may show a footer while a list uses a trailing column. A row may reuse focus and menu behavior without sharing the full card layout. Preserve item identity, keyboard access, action isolation and any existing compact fallback.

**Density decision.** Follow the [search contract](../../design.md#collection-search-and-recovery). Extension search uses a 16px glyph with 2px stroke, 36px desktop height and 44px for coarse pointers. Check empty and filled controls.

A local change can stay local. For an extraction, identify two consumers with matching behavior, one counterexample, the impacted routes and how to revert without changing saved state. Split presentation work from changes to permissions, persistence or command scope.

### Switch targets

| Owner | Track and layout | Hit area |
| --- | --- | --- |
| [SettingsField](../../console/src/components/interaction/SettingsField.module.less) checked rows and opt-in settings rows in Runtime, General and Heartbeat | Standard 44 × 24px track. Keep the unit aligned in its row. The height floor centers the thumb with Ant’s 22px fallback. | [Settings switch mixin](../../console/src/styles/controlStates.less) extends the button itself to 44px vertically. Only opt in with room on both sides. |
| [SwitchSlot](../../console/src/components/interaction/SwitchSlot.module.less) in Tools and ServiceCard | Reserve a 44px slot for trailing controls. | Use the same centered 44px target independently of the menu and card. |

Keep explicit small controls and custom hit areas separate. Preserve the supplied label, disabled state, event handler and save timing. Check the rendered track, row alignment and actual clicks separately. At desktop and compact widths, verify both edges, the adjacent gap, keyboard activation and disabled behavior. A tall wrapper alone cannot establish a hit.

## Choose the narrowest stable owner

| Asset | Reuse for | Keep with the caller | Verify after changes |
| --- | --- | --- | --- |
| [Theme tokens](../../console/src/styles/tokens.css) and [layout](../../console/src/styles/layout.css) | Semantic color, focus, density and spacing | Content priority, overflow and section order | Light, dark, custom accent, zoom and long labels |
| [PageShell](../../console/src/components/PageShell/) and [PageHeader](../../console/src/components/PageHeader/) | Landmark, title and action placement | Host, route transitions, search targeting and return position | Direct and embedded settings, nested compatibility shells, one accessible page heading |
| [InlineHelp](../../console/src/components/InlineHelp/) | Contextual help with a distinct trigger | Help content and any page-specific popover contract | Keyboard entry and dismissal, first touch, parent activation |
| [InteractiveCard](../../console/src/components/interaction/InteractiveCard.tsx) and [ServiceCard](../../console/src/components/interaction/ServiceCard.tsx) | Surface or established service actions and pending presentation | MCP and ACP own capabilities, connection state, authorization, mutation and recovery | Both service pages, disabled and read-only variants, nested actions |
| [SharedModal](../../console/src/components/interaction/SharedModal.tsx) and [SettingsDrawer](../../console/src/components/interaction/SettingsDrawer.tsx) | Dialog or drawer layout and focus behavior | Draft lifecycle, confirmation scope, dirty exit, persistence and retry | Keyboard, scrolling, dismissal, return focus if the opener disappears |
| [SettingsField](../../console/src/components/interaction/SettingsField.tsx), [NumberStepper](../../console/src/components/interaction/NumberStepper.tsx), [NumberSlider](../../console/src/components/interaction/NumberSlider.tsx) | Field label, description and appropriate numeric interaction | Units, special values, validation, defaults and save timing | Manual input, limits, precision, reset and invalid drafts. Check Agent Config consumers. |
| [SkillsToolbar](../../console/src/pages/Agent/Skills/components/SkillsToolbar.tsx) and [useSkillFilter](../../console/src/pages/Agent/Skills/useSkillFilter.ts) | Skill-family text, facets and view controls | Skills and Skill Pool own scope and grouping. Transfer and broadcast dialogs own separate queries. | Search plus tags, switching views, hidden selections, reopening dialogs |
| [useProgressiveRender](../../console/src/hooks/useProgressiveRender.ts) | Incremental rendering of computed results | Full match set, stable identity, target and permission calculations | Off-screen matching items still count. A rendered slice never defines a batch. |
| [ModelChoice](../../console/src/pages/Chat/ModelSelector/ModelChoice.tsx) | Existing model picker where its choice contract fits | Global defaults, agent overrides and provider edits have separate owners | GlobalModelDefaults, AgentModelCard and chat model settings. Confirm no cross-scope writes. |

## Pattern ownership

Trace the task through actual callers. Check imports and tests on the target revision before proposing a dependency. The paths below describe ownership. A matching appearance alone confers no shared API.

| Boundary | Source and observed consumers | Keep local and check |
| --- | --- | --- |
| Shared layout | [PageShell](../../console/src/components/PageShell/) and [PageHeader](../../console/src/components/PageHeader/) in the [settings host](../../console/src/pages/SettingsCenter/) and direct routes | The host owns outer insets and scrolling. Count titles and compare visible edges with navigation expanded and collapsed. |
| Collection composition | [CollectionToolbar](../../console/src/pages/Agent/CollectionToolbar.tsx) in [Tools](../../console/src/pages/Agent/Tools/index.tsx) and [SkillsToolbar](../../console/src/pages/Agent/Skills/components/SkillsToolbar.tsx), used by [Skills](../../console/src/pages/Agent/Skills/index.tsx) and [Skill Pool](../../console/src/pages/Settings/SkillPool/index.tsx) | Designed for all, enabled and disabled, a controlled query, action slot, view and chips. Preserve the page's counts, preference key, hidden targets and actual command scope. A provider directory has different tabs. |
| Shared service surface | [MCP](../../console/src/pages/Agent/MCP/components/MCPClientCard.tsx) and [ACP](../../console/src/pages/Agent/ACP/components/ACPCard.tsx) use ServiceCard | Reuse supported slots. Each caller owns its permissions, pending state, transport, retry and external management. Exercise read-only and disconnected objects separately. |
| Item enablement | [SwitchSlot](../../console/src/components/interaction/SwitchSlot.module.less) for compact ServiceCard and Tools | Share spacing and hit area only. Keep menu, mode, authorization, confirmation and writes with the page. Workspace preferences stay in the header. |
| Managed collections | [CollectionToolbar](../../console/src/pages/Agent/CollectionToolbar.tsx) and its view toggle (see [examples](#task-examples)) | The page owns persistence and filter scope. A provider-only section can use the standalone toggle without mounting an empty search toolbar. |
| Field and exact number | [SettingsField](../../console/src/components/interaction/SettingsField.tsx) in [security rules](../../console/src/pages/Settings/Security/components/RuleModal.tsx) and [runtime](../../console/src/pages/Agent/Config/components/AdvisorModeTab.tsx). [NumberStepper](../../console/src/components/interaction/NumberStepper.tsx) in [general](../../console/src/pages/SettingsCenter/GeneralSettings.tsx) and [model limits](../../console/src/pages/Settings/Models/components/modals/ModelTokenFields.tsx) | Reuse association and input behavior. Verify help, empty draft, units, precision, bounds, blur and reset against field semantics. A slider's visible range cannot impose an API limit. |
| Time input | [DurationWheel](../../console/src/components/interaction/DurationWheel.tsx) in [Heartbeat](../../console/src/pages/Control/Heartbeat/index.tsx) and [jobs](../../console/src/pages/Control/CronJobs/components/JobDrawer.tsx). [SchedulePicker](../../console/src/components/interaction/SchedulePicker.tsx) in [memory settings](../../console/src/pages/Agent/Config/components/ReMeLightMemoryCard.tsx) | Elapsed duration differs from a calendar schedule. Preserve time zone and expression semantics. Open advanced and return without editing, then change frequency. Do not silently replace an unrepresentable expression. |
| Overlay | [SettingsDrawer](../../console/src/components/interaction/SettingsDrawer.tsx) in [channels](../../console/src/pages/Control/Channels/components/ChannelDrawer.tsx) and [ACP](../../console/src/pages/Agent/ACP/components/ACPDrawer.tsx) | Reuse the shell when dismissal and focus fit. Keep validation, draft, secret handling and requests local. A destructive restore needs a separate impact review. |
| Visual reference only | [Provider directory](../../console/src/pages/Settings/Models/index.tsx), [remote models](../../console/src/pages/Settings/Models/components/modals/RemoteModelManageModal.tsx) and [runtime groups](../../console/src/pages/Agent/Config/components/RuntimeWorkbench.tsx) | Reuse hierarchy and existing primitives. Keep model facts, version selection, drafts and search targeting with the feature. Do not import another page's private styles or introduce a universal card or settings page. |

For a release check, try the existing [toolbar tests](../../console/src/pages/Agent/CollectionToolbar.test.tsx), [service tests](../../console/src/components/interaction/ServiceCard.test.tsx) or [stepper tests](../../console/src/components/interaction/NumberStepper.test.tsx) and the affected caller suites. Record branch-specific gaps. Restoring the caller's previous composition must leave stored values and selection scope unchanged.

## Reuse checks for configuration and collection pages

| Candidate | Compare on the target branch | Boundary and counterexample |
| --- | --- | --- |
| Header and toolbar | PageShell and PageHeader in direct and embedded routes | Share landmarks and alignment. The host owns heading depth. A directory reload belongs to the directory. |
| Collection view controls | Tools and Skills, then Skill Pool | Compare keyboard navigation, view persistence and return focus. Keep storage keys, selection across filters and grouping with each collection. |
| Commands and review | Tools and Skill Pool | A menu can expose available actions. The owning page computes the affected IDs, including hidden ones. A whole-collection operation cannot inherit the selected-items scope. |
| Settings rows | Agent Config and Models | Reuse label, unit and validation placement where compatible. Keep draft ownership, role-specific restrictions and account checks local. |
| Numeric adjustment | [LlmRetryCard](../../console/src/pages/Agent/Config/components/LlmRetryCard.tsx), [AdvisorModeTab](../../console/src/pages/Agent/Config/components/AdvisorModeTab.tsx) and [SliderWithValue](../../console/src/pages/Agent/Config/components/SliderWithValue.tsx) | Check actual imports and aliases. NumberSlider can extend its displayed maximum to an existing value. A hard model budget cap needs explicit validation and an automatic state before reuse. |
| Model reasoning | [ThinkingControl](../../console/src/features/thinking/ThinkingControl.tsx) with [ModelConfigEditor](../../console/src/pages/Settings/Models/components/modals/ModelConfigEditor.tsx) and [AgentModelSettings](../../console/src/pages/Chat/ModelSelector/AgentModelSettings.tsx) | Inspect the existing domain control first. A bounded display can mask a stored outlier. Check inherit, effective value, optional off, exact entry, reset and invalidated bounds against each caller’s save mapping. Extend [existing tests](../../console/src/features/thinking/ThinkingControl.test.tsx) only for demonstrated gaps. |
| Status and recovery | MCP and Models | Reuse region layout and retry affordance. An empty filter result, a failed read and a disabled connection each require different actions. |

Before proposing an extraction, check the tracked source, style, exported symbol, transitive imports and test files in a clean checkout. Record missing dependencies explicitly. Exercise the originating and adjacent consumer. Keep a per-consumer rollback until both have evidence. These candidates confer no new imports.

## Collection review before extraction

Compare [cards and rows](../../design.md#collection-cards-and-rows) in two consumers. A shared layout can reserve a trailing slot and expose an activation event. It must not infer default navigation, available commands, the target of a write or whether selection is active. Test the content surface, title, child controls, compact fallback and return focus independently. Keep a feature-specific layout when the required fields or action contract differ.

## Decisions for proposed extractions

1. Trace imports, re-exports, routes, plugin registrations and tests. Check the proposal against the base branch and inspect missing dependencies. List each consumer, trigger, inputs, events, stored state, side effects and rollback.
2. Reuse an existing component directly when the contract fits. Keep a one-off variation local. For two matching consumers, try a feature-local composition first. Move to a shared module only after both exercise the same behavior and the owner accepts migration and regression tests.
3. A common view switch may emit a view change. Each page owns available choices, its preference key and fallback. A selection bar may show counts and emit intent. It must never infer permission or choose between an entire collection and selected items.
4. Preserve distinctions. A local filter can update on typing while a remote market search waits for submission. A provider credential editor and a security form can share field layout while retaining separate validation and persistence.
5. Reject abstractions that branch on page identity or collect unrelated flags. Record the rejected consumer and rationale. Roll back the affected caller independently before removing an old contract.

## Availability check for maintainers

Keep experimental selection review, collection controls, broadcast planning and tool-specific batch helpers out of public prerequisites until the target revision contains their complete dependency graph. Verify imports and focused tests in a clean checkout. Publish a stable entry here only when another contributor can reproduce it.

## Editor and control defaults

| User intent | Reuse first | Keep with the caller and verify |
| --- | --- | --- |
| Edit one object on desktop and touch screens | SettingsDrawer handles the desktop SharedModal and compact BottomSheet with the popup container | Supply actions and close policy. Test nested menus, scrolling, Escape or gesture dismissal and focus after exit. An inner confirmation cancels only its own action. |
| Decide one bounded question or inspect a brief result | SharedModal for a contained task. Use the existing contextual confirmation for destructive actions | Identify the object and consequence. Avoid a second editor for a single selection. Retain the parent draft on failure. |
| Enter a precise quantity | NumberStepper for direct entry and convenient increments. Prefer quiet resting controls with keyboard and touch access | Pass units, bounds and increments separately. Test an off-step legal value, clearing, zero, inherited defaults and a rejected save. Use NumberSlider only when a bounded range is meaningful. |
| Explain a field | Start with its visible label. Use InlineHelp for a secondary constraint and visible text for irreversible effects | Keep accessible associations, translations and error recovery. Avoid a second explanation of the label or a second switch status. |
| Configure an optional feature | Prefer a switch for a binary state, a picker for a single choice and an expansion only for additional work | Preserve the original save point. Keep inactive dependent fields out of the tab sequence. Reopen on validation failure and maintain focus after animation. |

Compare ACP create with ACP edit for explicit and automatic saves. Compare channel access control with General theme editing for nested actions and immediate feedback. Reuse the frame without transferring persistence policy.

## Control variants

Use the existing consumer as a starting point. Inspect inherited props and defaults even if an incremental scan reports no changes.

| Control and task | Recommended presentation | Counterexample and recovery check |
| --- | --- | --- |
| DurationWheel inside a form or editor | Use `compact` with the current 108px wheel, 34px primary value, 18px neighbors and adjacent units. Keep keyboard and touch targets usable. | Reserve large wheels for a dedicated time surface. Check Heartbeat elapsed minutes and CronJobs local clock time separately. Preserve interval bounds, midnight and timezone conversion. |
| NumberSlider and NumberStepper | Pair a meaningful continuous range with exact input. Keep desktop step controls quiet at rest, reveal on focus or interaction and preserve touch and keyboard access. | A shortcut step cannot truncate exact legal values. Verify cancel, blur and failed saves. |
| InlineHelp and labels | One label per decision. Use persistent text for risks and optional help for uncommon constraints. | Preserve the accessible name when removing a repeated heading. Review every information icon inside tabs. |
| SettingsDrawer and SharedModal | Verify the desktop editor and compact sheet with nested popups, final controls and actions reachable. | A secondary layer must return to the parent on cancel. Verify focus after closing and after failed validation. |
| Management rows | Keep identification, key time or status, primary controls and a named overflow menu in reach. Use available container width for the compact fallback. | Preserve gated review actions and keyboard discoverability. Do not copy permissions or submission timing from another page. |

## Composition boundaries

[Choose a task](../../design.md#choose-by-task) before an import. Check that each linked component ships on the target revision before importing it. The last two rows are layout guidance only.

| Composition | Reuse now | Owner and counterexample |
| --- | --- | --- |
| Weekday selection | [WeekdaySelector](../../console/src/components/interaction/WeekdaySelector.tsx) accepts Monday-first day keys. [SchedulePicker](../../console/src/components/interaction/SchedulePicker.tsx) uses inline buttons with a required selection. [JobSchedule](../../console/src/pages/Control/CronJobs/components/JobSchedule.tsx) uses a grid and allows an empty draft. | Preserve the caller’s validation, local dates and Cron conversion. Check keyboard navigation, translated names, touch and the final selected day. Single-choice fields need another control. |
| Conditional settings | [ConditionalSetting](../../console/src/components/interaction/ConditionalSetting.tsx) keeps the header mounted. [Heartbeat](../../console/src/pages/Control/Heartbeat/index.tsx) substitutes a summary. [Memory schedules](../../console/src/pages/Agent/Config/components/ReMeLightMemoryCard.tsx) remove dependent fields when off. | Supply the switch and own the form values, autosave, error and retry. Do not rely on unmounted input state. Keep independent settings outside. |
| Responsive detail | [ResponsiveDetail](../../console/src/components/interaction/ResponsiveDetail.tsx) serves [session detail](../../console/src/pages/Control/Sessions/components/SessionDetail.tsx) and [execution plans](../../console/src/pages/Control/CronJobs/components/ScheduleSummary.tsx) in desktop rows and compact cards. Supply the layout decision and a non-interactive trigger label. Reopen with fresh detail, then verify Tab, Escape and return focus. | Keep fetching, timezone conversion, stale responses and retry with the owner. Do not mount an editable draft in this transient surface. |
| Confirmation | Mount [ActionConfirmation](../../console/src/components/interaction/ActionConfirmation.tsx) per [decision](../../console/src/pages/Control/CronJobs/components/JobAction.tsx). Name the object and effect. Cancel receives initial focus. While busy only dismissal is available. | The caller owns removal, return focus, approval, deduplication and reconciliation. Closing does not cancel a request. Distinguish execution timeout from rejection. Retain inline DeleteAction for small inline confirmations. |
| Content editor | Study [JobDrawer](../../console/src/pages/Control/CronJobs/components/JobDrawer.tsx) with SettingsDrawer. Preserve reading order, scroll ownership and final actions. | Layout example only. Keep validation and payloads local. Short forms need no second column. |
| Actions, schedule summaries and history | Group row actions and keep recovery next to the affected record. | Preserve per-row permissions and time semantics. A historical result is not the current state or proof of a particular write. |

Before extraction, exercise two real consumers and one case that must remain different. Compare value, focus, closing and failed-save behavior. Keep adapters at callers and demonstrate rollback to the former composition without changing stored data. Page-private imports and untracked files are not community APIs.

## Management list reuse

Check the target revision for **all** dependencies, styles, translations and tests. A workspace preview does not guarantee availability in a clean checkout. When absent, describe the behavior and arrange an explicit dependency before adopting it. Never import another page's private component as a public API.

| Candidate | Reuse now | Ownership and counterexample |
| --- | --- | --- |
| ResponsiveDetail, BottomSheet, IconButton | Use the shared primitives for anchored read-only content, the compact fallback and named actions. Compare Sessions with CronJobs. | The caller chooses placement and supplies current content. Test short and long names, sidebar bounds, last-row flip, copy and return focus. Keep the existing default on other consumers. Drafts belong outside this surface. |
| ActionConfirmation | Reuse the frame, safe cancellation and pending state. Sessions supplies its own SessionConfirmation content. | The domain owns the stable targets, warnings, eligibility and retry. A session delete and an immediate job run have different consequences. |
| SessionRename | Reuse the interaction pattern from SessionItem and SessionGroupHeader. Use existing input and icon controls. | This editor stays in Sessions. Sidebar blur and empty-name behavior differ from explicit save and clear in management. Only extract common composition, focus and cancel behavior after demonstrating compatible consumers. |
| SelectionBar, useRowPress and SessionRow | Use the existing checkbox and icon primitives. | Local to Sessions. Keep scope, press cancellation, owner, selectable IDs, partial results and touch host bounds local. Tools global commands and pool distribution are counterexamples. A second matching consumer and adjacent regression evidence are prerequisites to extraction. |

## Resource collections across sections

Compare the [rendered result](../../design.md#compare-collection-surfaces) with Tools and Skills. MarketplaceHeader owns section navigation and page actions. Reuse CollectionToolbar slots for source, search, actions and supported views where the target component permits. The source owns immediate or submitted search, pagination, sort, eligibility and command scope. A second source must not reset the active host or silently change the target.

Compare plugin and app identity blocks before extracting a shared title or menu trigger. Share alignment and focus behavior only after both consumers demonstrate the need. Keep plugin health, dependency decisions and configuration routes local. Keep app access, launch, feedback and return navigation local. A community feed is a counterexample. These are reuse boundaries, not a new exported API.

## Task examples

CollectionToolbar renders the supplied counts and emits intent. The caller owns classification, selection and retry. Never infer the command target from mounted rows or from the sum of the two status counts. Shared styles follow the same dependency direction as shared components. Keep page overrides in the page.

Use the [verified controls](#verified-controls) for the shared part. Check the target checkout before using page-local helpers. These are five ways to start, not five mandatory templates.

| User task | Working example | Keep with the caller | Counterexample |
| --- | --- | --- | --- |
| Manage a collection | [Tools](../../console/src/pages/Agent/Tools/index.tsx), [Skills](../../console/src/pages/Agent/Skills/index.tsx) and [Skill Pool](../../console/src/pages/Settings/SkillPool/index.tsx) | Align the name, switch and menu. Preserve view choice. SkillsToolbar passes status for Skills and source for the pool. | Enabling all manageable tools is different from retrying selected skills. Never infer targets from visible rows. |
| Find or connect a resource | [AppMarket](../../console/src/pages/AppCenter/AppMarket.tsx), [MCP](../../console/src/pages/Agent/MCP/components/MCPClientCard.tsx) and [ACP](../../console/src/pages/Agent/ACP/components/ACPCard.tsx) | Use light filters and keep the install destination visible. ServiceCard shares action slots. The host owns connection state, review and permissions. | An installed plugin may still be disabled. A submitted query on one tab must not issue requests on all tabs. |
| Adjust settings | [Runtime](../../console/src/pages/Agent/Config/index.tsx) and [General](../../console/src/pages/SettingsCenter/GeneralSettings.module.less) | Align values and units with their labels. Group related fields. Keep conditional help and the actual save boundary. | A dependency with no editable children needs a reason, not an empty disclosure. Opening a provider must not submit the current draft. |
| Schedule work | [Cron Jobs](../../console/src/pages/Control/CronJobs/index.tsx) and [Heartbeat](../../console/src/pages/Control/Heartbeat/index.tsx) | Keep interval, schedule, timezone and delivery separate. Reuse the weekday control only where day keys agree. | A late timezone cannot undo a chosen month. A hidden delivery field cannot silently send to an old target. |
| Inspect results | [Token Usage](../../console/src/pages/Settings/TokenUsage/index.tsx), [Agent Stats](../../console/src/pages/Settings/AgentStats/index.tsx) and [Debug](../../console/src/pages/Settings/Debug/index.tsx) | Use DateRangeControl for comparable date inputs. Keep report aggregation and log ordering independent. Make exact values reachable by keyboard. | Retrying details must not erase a usable chart. A missing day is not necessarily zero. |

### Two search modes

These alternatives assume translated labels. Keep draft and applied queries separate for remote results. Clearing SearchField in submit mode already invokes the submit handler with an empty string. The caller should not send another request from the draft setter. CollectionToolbar has its own input and shortcut handling. Do not nest a second search box there.

```tsx
import { SearchField } from "@/components/interaction/SearchField";
import { ViewToggle, type CollectionView } from "@/components/interaction/ViewToggle";

type Query = { value: string; label: string; edit: (text: string) => void };

export function LocalFilter(p: Query) {
  return <SearchField mode="instant" value={p.value} placeholder={p.label}
    onChange={p.edit} />;
}

export function CatalogSearch(p: Query & { apply: (text: string) => void }) {
  return <SearchField mode="submit" value={p.value} placeholder={p.label}
    onChange={p.edit} onSubmit={p.apply} />;
}

export function Views(p: {
  value: CollectionView;
  choose: (view: CollectionView) => void;
  className: string;
}) {
  return <ViewToggle value={p.value} className={p.className} onChange={p.choose} />;
}
```

The skill family uses [SelectionReview](../../console/src/pages/Agent/Skills/components/SelectionReview.tsx) to display a computed list. Inspect [pool transfer](../../console/src/pages/Agent/Skills/components/PoolTransferModal.tsx) and [workspace commands](../../console/src/pages/Agent/Skills/useSkillsPage.tsx) before changing it. The caller computes hidden names against all matches and checks each receipt. Keep [market return](../../console/src/pages/Agent/Skills/useSkillMarket.ts) scoped to these directories. Do not import it into unrelated catalogs.

### Compact canvas

From [Tools](../../console/src/pages/Agent/Tools/index.module.less), the following pattern targets the active content host. Use a local page class that actually renders. Avoid a global override on every main or sidebar. [Skills](../../console/src/pages/Agent/Skills/index.module.less) and [Heartbeat](../../console/src/pages/Control/Heartbeat/index.module.less) also use [workspaceCanvas](../../console/src/styles/workspaceCanvas.less). Its compact radius caps the theme value and honors smaller choices.

```less
@import (reference) "../../../styles/workspaceCanvas.less";
.workspace-canvas(~".toolsPage");

.toolCard {
  border-radius: @workspace-card-radius;
}
```

Compare the supported hosts with the same data and sidebar state. Check a long translated name, keyboard focus, narrow wrapping, dark mode and a custom accent. Open a neighboring page to check that it keeps its own surface. For behavior changes, pair [return tests](../../console/src/pages/Agent/Skills/useSkillMarket.test.tsx) with the [working recovery contract](../../design.md#collection-search-and-recovery).
