import { consoleApi, type InboxTrace } from "../../../api/modules/console";
import type { InboxExecutionRef } from "../domain/executionRecord";

export interface ReadOnlyInboxTraceSource {
  read(target: InboxExecutionRef, signal: AbortSignal): Promise<InboxTrace>;
}

export const inboxTraceSource: ReadOnlyInboxTraceSource = {
  read: (target, signal) =>
    consoleApi.getInboxTrace(target.runId, { agentId: target.agentId, signal }),
};
