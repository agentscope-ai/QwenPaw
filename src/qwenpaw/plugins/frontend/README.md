# QwenPaw frontend SDK

This directory is the standalone `@qwenpaw/plugin-sdk` npm package, shipped
inside the QwenPaw wheel. It contains all host/PawApp declarations and small
runtime helpers. No Console source checkout or relative Console import is needed.

Export it from an installed wheel, then install the local package:

```sh
python -m qwenpaw.plugins.check ./my-plugin --frontend ./qwenpaw-plugin-sdk
npm install ./qwenpaw-plugin-sdk
npm install --save-dev typescript @types/react
```

```ts
import { forApp, capabilities, tasks } from "@qwenpaw/plugin-sdk";
import type { TaskSnapshot, PawSdk } from "@qwenpaw/plugin-sdk";

const paw: PawSdk = forApp("my-app");
const info = await capabilities("my-app");
if (info.status === "supported" && info.capabilities.includes("tasks")) {
  const run: TaskSnapshot = await tasks("my-app").start({ message: "Hello" });
  await tasks("my-app").cancel(run.run_id);
}
```

## Runtime loading constraint

The host injects a plugin entry's lifecycle scope through the entry module's
own `window` / `globalThis` bindings. The runtime helpers in this package must
therefore be **bundled (inlined) into the plugin entry module** that the browser
imports. Importing `@qwenpaw/plugin-sdk` as a separate, unbundled runtime ES
module is not supported: the separate module sees the real global `window`
instead of the entry scope, so its `forApp()` calls bypass the entry identity
and page registrations can outlive revocation or be trusted before commit.
Type-only imports are erased and may stay external; runtime imports must be
bundled. Plugin build pipelines should verify their built entry does not leave
a runtime import of `@qwenpaw/plugin-sdk` behind.

`SDK_VERSION` and `SDK_CAPABILITIES` describe this **library**, not the running
server. `capabilities(appId)` queries the app's authenticated `/.sdk` endpoint.
An old app or an unreachable server produces `status: "unknown"`; a different
SDK major produces `unsupported`. Task helpers require the app's advertised
task capability. Existing `window.QwenPaw` and `paw` entry points are preserved.
Import `@qwenpaw/plugin-sdk/globals` only if your project wants a global Window
declaration; ordinary named imports do not modify global types.

The new `tasks(appId)` operates on SDK `/tasks` routes and true host run IDs.
The older `paw.api.task(customPath)` protocol remains separate and unchanged.
All declarations referring to React use the explicit `@types/react` peer.
Use `tsc --noEmit --strict --target es2020 --moduleResolution bundler
--module esnext --lib es2020,dom --esModuleInterop your-plugin.ts` to check an
author project outside the QwenPaw repository.

`registerRoutes` accepts `label: string | ((locale: string) => string)` and an
optional `title` with the same shape. The host resolves these pure callbacks
using the current Console language when rendering navigation and page titles;
do not read `navigator.language` or call React hooks during registration.
Existing string labels remain unchanged, and omitting `title` preserves the
host's path-derived title.

## Added in 1.2.0

`getHost().chat.composer.read()` returns an immutable `ComposerSnapshot` for
the visible composer, or `null`. Keep that exact object and call
`composer.replace(snapshot, text)` after showing the result to the user.
The host returns `false` if the draft, model, conversation or binding changed;
typing and then undoing does not revive an old snapshot. No draft is modified
when replacement fails. The snapshot contains `agentId`, nullable `sessionId`
and `chatId`, `text`, and a monotonically advancing `revision`.

`composer.model()` resolves the current draft's QwenPaw provider model
(`provider_id`, `model_id`) without credentials. It returns `null` if the
composer changed during lookup or the host cannot provide a QwenPaw provider
model for the selection, as can happen with an external execution engine.
For an SDK PawApp request that
needs selected main-chat text or project directories, pass the snapshot's
non-null `chatId` as `X-Chat-Id` and its `agentId` as `agent_id`. The backend
checks the authenticated user's ownership; this does not grant arbitrary
session access. The Python `conversations.history()` API returns saved text
only and takes a bounded `limit`, not a session identifier.

For `checkpoints(appId)`, pass both `chatId` and `agentId` from the selected
saved conversation. Use the same pair for timeline, snapshot, preview, and
restore so they all target that conversation's workspace.

`getHost().host.selectAgent(agentId)` validates the current host list and uses
the normal workspace selection flow. It rejects unavailable workspaces and
will not overwrite a newer selection made while the request was pending.
The host's existing `menu.add()` and `route.add()` return disposable handles.
1.2 adds their missing standalone package declarations (`PluginMenuItem`,
`PluginRoute`) without introducing competing runtime registration aliases.

## Author checks (1.2.0)

After installing TypeScript in your frontend project, run:

```sh
npx qwenpaw-sdk-check ../plugin.json ./tsconfig.json
```

The command compiles the selected project with strict checking and compares
resolved SDK symbols' `@since` annotations with `plugin.json`'s `sdk.version`.
It follows imports, aliases, destructuring, global declarations and typed call
arguments, including a model option stored in a variable. Same-named third-party
methods are not SDK uses. New interface members inherit their interface's
introduction version. The checker never runs plugin code or compiler plugins.
It returns JSON and exits with 1 for findings, 2 for an input/tool failure.
TypeScript `>=5.8 <6` is an optional author dependency; the host does not need Node
or TypeScript to run plugins.

If the root `tsconfig.json` only lists project `references`, run the command
with each referenced `tsconfig` that includes plugin source files, for example
`npx qwenpaw-sdk-check ../plugin.json ./tsconfig.app.json`.

Run the Python SDK checker as well. This command checks only sources included in
the selected TypeScript project, not an omitted entry or deployed bundle. `any`,
casts and TypeScript suppression comments can conceal uses; this is a development
check, not a security boundary or a complete dynamic JavaScript proof. The Python
checker explicitly reports frontend checking as uncovered. Existing legacy
plugins are not rejected merely for lacking TypeScript sources.

Theme overrides accept the six original roles (`bg`, `surface`,
`surface-raised`, `border`, `text`, `text-secondary`) at any SDK version. The
semantic colour roles (`accent*`, `success*`, `warning*`, `error*`, `info*`,
`surface-subtle`, `surface-sunken`, `shell-bg`, `text-tertiary`,
`text-quaternary`, `border-subtle`, `border-strong`) require SDK 1.2 and the
`themeTokens` capability. Every role must supply both `light` and `dark`;
unknown names are rejected rather than ignored, so a typo fails loudly.

What an override does not reach: this is a colour surface, not a full UI theme.
Only the roles listed above participate — every other `--app-*` name stays
internal, and layout, spacing, typography, iconography and chart palettes are
out of scope. Host markup that hardcodes `rgb()`/`rgba()` instead of referencing
a token will not follow the override, and neither will anything a third party
paints itself (canvases, embedded charts, plugin-owned component libraries that
ship their own colours). Declaring `themeTokens` therefore means "this plugin
restyles the surfaces that use these roles", not "this plugin rethemes the whole
console".

Harness Settings extensions require SDK 1.1. Import `HarnessSettingsProps` and
`getHost` from this public package and register through
`getHost().harnesses.register(pluginId, extension)`. The host renders only the
selected available backend whose authoritative catalog owner matches that
plugin. Disabled, failed or unknown owners remain inert. `host.fetch` supplies
current authentication and Agent identity; do not copy private Console clients
or maintain an independent token. Dispose registrations on cleanup; stale handles
cannot revoke replacement contributions. The optional Codex/Qoder account UI and
locale text belong to their plugin bundles, not this SDK or the core Console.

## Next conversation input triggers

PawApps can use `forApp("my-app").ui.chat` for the same presentation
extensions. The wrapper supplies the registering app ID automatically.
Call `sender.addTrigger(trigger)`, `sender.renderControl(target, renderer)`,
`actions.override(target, replacement)` or
`requestActions.override(target, replacement)` on that chat namespace.
An action target's `pluginId` identifies the original action owner.
Disposing the override restores the previous presentation. Use the returned
handle for individual cleanup or `ui.chat.disposeAll()` for the whole app.
These methods require the new host and only affect the new conversation UI.
Check for the method before calling it on older hosts.

The new conversation UI consumes `getHost().chat.sender.addTrigger(pluginId,
trigger)`. The legacy UI does not consume these registrations. This additive
API is part of the current development branch; it does not imply that an older
host or published SDK already supports it.

```ts
import { getHost } from "@qwenpaw/plugin-sdk";

export function registerSnippets() {
  const { sender } = getHost().chat;
  if (typeof sender.addTrigger !== "function") return;
  const registration = sender.addTrigger("my-plugin", {
    id: "snippets",
    trigger: "#",
    position: "word",
    priority: 100,
    enabled: (scope) => scope.agentId === "default",
    async search(query, signal) {
      if (signal.aborted || !"summary".startsWith(query.toLowerCase())) return [];
      return [{ id: "summary", label: "Summary", insertText: "Summarize this conversation. " }];
    },
  });
  return () => registration.dispose();
}
```

Lower priorities match first: host triggers default to 0 and plugin triggers to
100. Equal priorities retain host order followed by registry insertion order.
Use an explicit lower value only when intentionally overriding another trigger.
`position: "start"` matches only at the start of the editable text; `"word"`
requires a whitespace boundary. Queries stop at whitespace by default; an
optional `acceptsQuery(query)` can allow paths containing spaces. `continueQuery`
on a candidate keeps completion open for directory-like insertions.

The third search argument is a frozen, read-only `{ agentId, chatId, sessionId }`:
`chatId` is canonical, `sessionId` is the backend runtime ID, and both are null
for an uncreated draft. No mutable message store or submission command is
provided. Changing scope or unloading a provider aborts its query and discards
late results. Candidate `insertText` uses the normal editor transaction and file
reference parser; choosing a candidate never sends a request or creates an
agent route. Respect the supplied AbortSignal in your own asynchronous reads.


### Targeted message action overrides (new conversation page)

`chat.actions.override(pluginId, target, replacement)` changes an existing
assistant action; `chat.requestActions.override` applies to user messages.
The original page keeps its existing `add` behavior and does not consume these
overrides. Existing plugins do not need to migrate.

```ts
import { getHost } from "@qwenpaw/plugin-sdk";

export function registerActions(showShareDialog: (data: unknown) => void) {
  const { actions } = getHost().chat;
  if (typeof actions.override !== "function") return;
  const hidden = actions.override("my-plugin", { builtin: "copy" }, null);
  const replaced = actions.override(
    "my-plugin",
    { pluginId: "sharing-plugin", id: "share" },
    { id: "custom-share", onClick: ({ data }) => showShareDialog(data) },
  );
  return () => {
    hidden.dispose();
    replaced.dispose();
  };
}
```

Targets are `{ builtin: "copy" | "fork" }` or `{ pluginId, id }`. `null` hides;
a `ChatActionSpec` replaces the presentation and callback. The latest matching
registration wins; disposing it reveals the previous registration. `disposeAll`
removes only the calling plugin's registrations, including its overrides. A
plugin target affects every existing registration with that plugin and action
ID; ordinary `add` order and duplicate-ID behavior remain unchanged.

Overrides do not create absent actions or enable a fork lacking a reliable turn
or backend capability. They do not expose a privileged built-in command to the
replacement. Replacement callbacks receive the same detached display data as
ordinary actions; programmatic submission still uses the host's admission gate.
Throwing or suspended replacement renderers fall back to the original action.
Overrides affect action launchers; already-open confirmations and in-flight
feedback remain owned by the host. Read-only viewers do not consume action
overrides or acquire mutation commands.


### 新版输入区内置控件展示

`chat.sender.renderControl(pluginId, target, renderer)` 替换 `send`、`stop` 或 `model` 的展示；`null` 隐藏入口。最新注册生效，返回的 Disposable 或 `chat.disposeAll(pluginId)` 撤销后恢复下层/默认控件。仅新版消费。

```tsx
import { getHost } from "@qwenpaw/plugin-sdk";

export function registerSendButton() {
  const { sender } = getHost().chat;
  if (typeof sender.renderControl !== "function") return;
  const registration = sender.renderControl(
    "my-plugin",
    "send",
    ({ label, disabled, pending, activate }) => (
      <button type="button" disabled={disabled} aria-busy={pending}
        onClick={() => void activate()}>
        {label}
      </button>
    ),
  );
  return () => registration.dispose();
}
```

Renderer 是 React 组件，接收 readonly `target/label/disabled/pending/defaultControl/activate`。可以渲染 `defaultControl` 以保留默认展示。`activate()` 始终使用当前宿主动作，禁用、重复点击、被覆盖/卸载后的旧回调不派发。调用异常由宿主提供局部反馈；渲染异常或挂起回退默认控件。

发送读取宿主当前编辑内容并沿既有提交、回执及迟到编辑保护流程；停止走当前执行控制器。模型入口打开宿主管理的配置 UI，模型选择、思考、OAuth/免费模型确认、保存、默认模型初始化和提交配置继续由宿主管理。插件替换/隐藏入口不会卸载配置 owner；不提供整个 toolbar 替换或可变配置 store。已经打开的配置 UI 和在途操作不会因入口替换被取消。

此接口只替换入口展示，不给只读执行查看器提供命令。隐藏发送按钮不禁用键盘发送；它不是权限控制。插件应遵守 disabled，提供键盘可达性及可访问名称。

## 只读工具快照

新版子智能体历史和收件箱轨迹支持为工具单独注册 `renderSnapshot`。用户展开工具详情时，宿主在原始输入输出上方展示该组件。原有三参数注册仍用于交互式聊天，未声明快照组件的插件继续使用宿主的只读详情。

```tsx
import type React from "react";
import { getHost, type ChatToolSnapshotProps } from "@qwenpaw/plugin-sdk";

function ReportSummary({ output }: ChatToolSnapshotProps) {
  if (!Array.isArray(output)) return null;
  return <span>共 {output.length} 条记录</span>;
}

export function registerReport(
  mainRenderer: React.FC<Record<string, unknown>>,
) {
  return getHost().chat.toolRender("reports", "lookup_report", mainRenderer, {
    renderSnapshot: ReportSummary,
  });
}
```

PawApp 使用 `forApp("reports").ui.chat.toolRender("lookup_report", mainRenderer, { renderSnapshot: ReportSummary })`。同一工具以最新注册为准，覆盖者未提供快照组件时仅展示内置详情。调用注册返回值的 `dispose()` 可恢复上一项。没有工具调用记录或输入输出的工具名冲突时只展示内置详情。

组件接收独立副本，包含 `toolName`、`input`、`output`、`status` 和 `source`。结果尚未到达时 `output` 可能为空。`source.kind` 为 `chat` 时提供 `agentId` 和 `chatId`，为 `inbox-run` 时提供 `agentId` 和 `runId`。组件加载中或渲染失败时仍能查看内置详情。

快照组件应只展示数据。宿主不向它传递发送、停止、分叉、审批或工具控制命令。插件与宿主在同一页面运行，插件作者仍须避免调用全局命令、发起写请求或嵌入交互式聊天卡片。
