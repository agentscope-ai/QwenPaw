import type { Message } from "../../../api/types/chat";
import type { ConversationRef } from "./history";
import { turnTimingKey } from "./timing";

export interface InboxExecutionRef {
  kind: "inbox-run";
  agentId: string;
  runId: string;
}

export type ExecutionSource = ConversationRef | InboxExecutionRef;

/** Display data only; a trace identity never becomes a conversation command target. */
export interface ExecutionRecord {
  scope: Readonly<ExecutionSource>;
  key: string;
  message: Message;
  /** Original inbox user event, even when all its blocks are hidden. */
  userEventIndex?: number;
}

export const executionSourceKey = (scope: ExecutionSource): string =>
  "runId" in scope
    ? JSON.stringify(["inbox-run", scope.agentId, scope.runId])
    : JSON.stringify(["conversation", scope.agentId, scope.chatId]);

/** A local grouping boundary, never a server turn ID or a command target. */
export function executionGroupKey(record: ExecutionRecord) {
  const source = executionSourceKey(record.scope);
  return record.userEventIndex === undefined
    ? source
    : JSON.stringify([source, record.userEventIndex]);
}

export const executionTurnTimingKey = (
  scope: ExecutionSource,
  turnId: string,
): string =>
  "runId" in scope
    ? JSON.stringify(["inbox-run", scope.agentId, scope.runId, turnId])
    : turnTimingKey(scope, turnId);
