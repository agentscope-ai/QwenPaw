/**
 * Builtin tool card registry.
 *
 * Each tool name maps to a React component that receives
 * { content: ToolCallContent, isStreaming?: boolean }.
 *
 * The mapping is consumed by:
 *  - ToolCallBlock (ChatV2) via CardRegistry
 *  - ChatV1 via v1Adapter + PluginSystem
 */

import { createElement, Suspense, type FC } from "react";
import type { ToolCallContent } from "../shared/types";
import { stringifyResult } from "../shared/utils";
import { lazyWithRetry } from "../../../../utils/lazyWithRetry";

function PendingToolCard({ content }: BuiltinCardProps) {
  return createElement(
    "pre",
    { style: { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } },
    [
      content.name,
      stringifyResult(content.params),
      stringifyResult(content.result),
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

/** Register synchronously; load presentation code only when a card is shown. */
function lazyCard(
  load: () => Promise<{ default: BuiltinCardComponent }>,
): BuiltinCardComponent {
  const Card = lazyWithRetry(load);
  return function DeferredToolCard(props) {
    return createElement(
      Suspense,
      { fallback: createElement(PendingToolCard, props) },
      createElement(Card, props),
    );
  };
}

export const ReadFileCard = lazyCard(() => import("./ReadFileCard"));
export const WriteFileCard = lazyCard(() => import("./WriteFileCard"));
export const EditFileCard = lazyCard(() => import("./EditFileCard"));
export const AppendFileCard = lazyCard(() => import("./AppendFileCard"));
export const GrepSearchCard = lazyCard(() => import("./GrepSearchCard"));
export const GlobSearchCard = lazyCard(() => import("./GlobSearchCard"));
export const ViewImageCard = lazyCard(() => import("./ViewImageCard"));
export const ViewVideoCard = lazyCard(() => import("./ViewVideoCard"));
export const DesktopScreenshotCard = lazyCard(
  () => import("./DesktopScreenshotCard"),
);
export const SendFileCard = lazyCard(() => import("./SendFileCard"));
export const BrowserCard = lazyCard(() => import("./BrowserCard"));
export const BrowserUseCard = lazyCard(
  () => import("./deprecated/BrowserUseCard"),
);
export const GetCurrentTimeCard = lazyCard(
  () => import("./GetCurrentTimeCard"),
);
export const SetTimezoneCard = lazyCard(() => import("./SetTimezoneCard"));
export const TokenUsageCard = lazyCard(() => import("./TokenUsageCard"));
export const MemorySearchCard = lazyCard(() => import("./MemorySearchCard"));
export const ListAgentsCard = lazyCard(() => import("./ListAgentsCard"));
export const ChatWithAgentCard = lazyCard(() => import("./ChatWithAgentCard"));
export const SubmitToAgentCard = lazyCard(() => import("./SubmitToAgentCard"));
export const CheckAgentTaskCard = lazyCard(
  () => import("./CheckAgentTaskCard"),
);
export const DelegateExternalAgentCard = lazyCard(
  () => import("./DelegateExternalAgentCard"),
);
export const ShellCard = lazyCard(() => import("./ShellCard"));
export const CodeModeCard = lazyCard(() => import("./CodeModeCard"));
export const RunToolBatchCard = lazyCard(() => import("./RunToolBatchCard"));
export const GenericToolCard = lazyCard(() => import("./GenericToolCard"));

// ── Common props type ─────────────────────────────────────────────────

export interface BuiltinCardProps {
  content: ToolCallContent;
  isStreaming?: boolean;
}

export type BuiltinCardComponent = FC<BuiltinCardProps>;

// ── Tool-name → component registry ───────────────────────────────────

export const BUILTIN_CARD_REGISTRY: Record<string, BuiltinCardComponent> = {
  // File I/O
  read_file: ReadFileCard,
  write_file: WriteFileCard,
  edit_file: EditFileCard,
  append_file: AppendFileCard,

  // Search
  grep_search: GrepSearchCard,
  glob_search: GlobSearchCard,

  // Media
  view_image: ViewImageCard,
  view_video: ViewVideoCard,
  desktop_screenshot: DesktopScreenshotCard,
  send_file_to_user: SendFileCard,

  // Unified Browser SDK
  browser: BrowserCard,

  // ── DEPRECATED BROWSER (remove together with backend deprecated_browser/) ──
  browser_use: BrowserUseCard,
  // ── END DEPRECATED BROWSER ──

  // Time
  get_current_time: GetCurrentTimeCard,
  set_user_timezone: SetTimezoneCard,

  // Token usage
  get_token_usage: TokenUsageCard,

  // Memory
  memory_search: MemorySearchCard,

  // Agent management
  list_agents: ListAgentsCard,
  chat_with_agent: ChatWithAgentCard,
  submit_to_agent: SubmitToAgentCard,
  check_agent_task: CheckAgentTaskCard,
  delegate_external_agent: DelegateExternalAgentCard,

  // Shell
  execute_shell_command: ShellCard,
  shell: ShellCard,
  bash: ShellCard,
  terminal: ShellCard,
  run_command: ShellCard,

  // Workflow
  run_tool_batch: RunToolBatchCard,
  run_code: CodeModeCard,
};
