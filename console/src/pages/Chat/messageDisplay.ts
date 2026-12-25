import {
  AgentScopeRuntimeContentType,
  AgentScopeRuntimeMessageType,
  AgentScopeRuntimeRunStatus,
  type IAgentScopeRuntimeMessage,
} from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/types";
import type { AssistantMessageDisplayPreference } from "../../utils/chatDisplayPreference";

export type ResponseMessageDisplayMode = "all" | "text-only" | "result-only";

export function getResponseMessageDisplayMode(
  responseStatus: AgentScopeRuntimeRunStatus,
  preference: AssistantMessageDisplayPreference = "result-collapsed",
): ResponseMessageDisplayMode {
  if (preference === "expanded") return "all";
  if (preference === "process-collapsed") return "text-only";
  if (
    responseStatus === AgentScopeRuntimeRunStatus.Created ||
    responseStatus === AgentScopeRuntimeRunStatus.InProgress
  ) {
    return "text-only";
  }
  return "result-only";
}

function isAlwaysVisible(message: IAgentScopeRuntimeMessage): boolean {
  return (
    message.type === AgentScopeRuntimeMessageType.MCP_APPROVAL_REQUEST ||
    message.type === AgentScopeRuntimeMessageType.ERROR
  );
}

function isEmptyTextMessage(message: IAgentScopeRuntimeMessage): boolean {
  return (
    message.type === AgentScopeRuntimeMessageType.MESSAGE &&
    message.content.every(
      (content) =>
        content.type === AgentScopeRuntimeContentType.TEXT &&
        !content.text.trim(),
    )
  );
}

export type ResponseMessageBlock =
  | { kind: "message"; message: IAgentScopeRuntimeMessage }
  | { kind: "steps"; messages: IAgentScopeRuntimeMessage[] };

export interface CollapsedStepPresentation {
  status: "finished" | "interrupted" | "generating" | "error";
  titleKey: string;
  defaultOpen: boolean;
}

export function filterThinkingMessages(
  messages: IAgentScopeRuntimeMessage[],
  showThinking: boolean,
): IAgentScopeRuntimeMessage[] {
  if (showThinking) return messages;
  return messages.filter(
    (message) => message.type !== AgentScopeRuntimeMessageType.REASONING,
  );
}

export function getCollapsedStepRenderKey(
  firstId: string | number,
  mode: ResponseMessageDisplayMode,
  status: CollapsedStepPresentation["status"],
): string {
  return `steps-${firstId}-${mode}-${status}`;
}

export function getCollapsedStepPresentation(
  status: AgentScopeRuntimeRunStatus,
  messages: IAgentScopeRuntimeMessage[] = [],
): CollapsedStepPresentation {
  if (
    status === AgentScopeRuntimeRunStatus.Created ||
    status === AgentScopeRuntimeRunStatus.InProgress
  ) {
    return {
      status: "generating",
      titleKey: "chat.messageDisplay.stepsRunning",
      defaultOpen: true,
    };
  }
  if (status === AgentScopeRuntimeRunStatus.Failed) {
    return {
      status: "error",
      titleKey: "chat.messageDisplay.stepsFailed",
      defaultOpen: false,
    };
  }
  if (
    status === AgentScopeRuntimeRunStatus.Canceled ||
    status === AgentScopeRuntimeRunStatus.Rejected
  ) {
    return {
      status: "interrupted",
      titleKey: "chat.messageDisplay.stepsCanceled",
      defaultOpen: false,
    };
  }
  // A failed existence check can precede a read-only write refusal.
  const results = messages
    .flatMap((message) => message.content ?? [])
    .map((part) => ("data" in part ? part.data : undefined))
    .filter((data): data is Record<string, unknown> => !!data);
  const declined = results.filter((result) => result.status === "declined");
  const titleKey = declined.some((result) => result.read_only === true)
    ? "chat.stepsReadOnly"
    : declined.length
    ? "chat.stepsDeclined"
    : results.some((result) => result.status === "failed")
    ? "chat.stepsWithFailure"
    : undefined;
  if (titleKey) return { status: "error", titleKey, defaultOpen: false };
  return {
    status: "finished",
    titleKey: "chat.messageDisplay.stepsCompleted",
    defaultOpen: false,
  };
}

export function getCollapsedGroupStatus(
  responseStatus: AgentScopeRuntimeRunStatus,
  isActiveGroup: boolean,
): AgentScopeRuntimeRunStatus {
  if (!isActiveGroup) return AgentScopeRuntimeRunStatus.Completed;
  if (responseStatus === AgentScopeRuntimeRunStatus.Created) {
    return AgentScopeRuntimeRunStatus.InProgress;
  }
  return responseStatus;
}

/** Find the latest step group that has no following assistant text. */
export function findActiveStepBlockIndex(
  blocks: ResponseMessageBlock[],
): number {
  for (let index = blocks.length - 1; index >= 0; index -= 1) {
    const block = blocks[index];
    if (block.kind === "steps") return index;
    if (block.message.type === AgentScopeRuntimeMessageType.MESSAGE) return -1;
  }
  return -1;
}

export function findLastStepBlockIndex(blocks: ResponseMessageBlock[]): number {
  for (let index = blocks.length - 1; index >= 0; index -= 1) {
    if (blocks[index].kind === "steps") return index;
  }
  return -1;
}

export function countCollapsedSteps(
  messages: IAgentScopeRuntimeMessage[],
): number {
  return messages.filter(
    (message) => message.type !== AgentScopeRuntimeMessageType.MESSAGE,
  ).length;
}

/** Group collapsed runs in their original position between visible messages. */
export function groupResponseMessages(
  messages: IAgentScopeRuntimeMessage[],
  mode: ResponseMessageDisplayMode,
): ResponseMessageBlock[] {
  const displayMessages = messages.filter(
    (message) => !isEmptyTextMessage(message),
  );

  if (mode === "all") {
    return displayMessages
      .filter(
        (message) => message.type !== AgentScopeRuntimeMessageType.HEARTBEAT,
      )
      .map((message) => ({ kind: "message", message }));
  }

  let lastMessageIndex = -1;
  if (mode === "result-only") {
    for (let index = displayMessages.length - 1; index >= 0; index -= 1) {
      if (
        displayMessages[index].type === AgentScopeRuntimeMessageType.MESSAGE
      ) {
        lastMessageIndex = index;
        break;
      }
    }
  }

  const blocks: ResponseMessageBlock[] = [];
  let collapsedRun: IAgentScopeRuntimeMessage[] = [];
  const flushCollapsedRun = () => {
    if (!collapsedRun.length) return;
    blocks.push({ kind: "steps", messages: collapsedRun });
    collapsedRun = [];
  };

  displayMessages.forEach((message, index) => {
    if (message.type === AgentScopeRuntimeMessageType.HEARTBEAT) return;
    const visible =
      isAlwaysVisible(message) ||
      (mode === "text-only" &&
        message.type === AgentScopeRuntimeMessageType.MESSAGE) ||
      (mode === "result-only" && index === lastMessageIndex);

    if (visible) {
      flushCollapsedRun();
      blocks.push({ kind: "message", message });
    } else {
      collapsedRun.push(message);
    }
  });
  flushCollapsedRun();
  return blocks;
}
