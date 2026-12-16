import { Suspense, useContext, type ReactNode } from "react";
import { ToolCallControlContext } from "../../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import { ToolCallTurnEndedContext } from "../../../../components/Chat/ToolCards/shared/ToolCallTurnContext";
import { lazyWithRetry } from "../../../../utils/lazyWithRetry";
import { useChatListSnapshot } from "../../../../plugins/registry/useChatExtensions";
import type { HistoryRecord } from "../../domain/history";
import {
  toolExecutionStatus,
  toolRendererName,
  type ExecutionEntry,
} from "../../domain/executionEntries";
import { ConversationPluginSurface } from "./ConversationChrome";

const LegacyToolRenderer = lazyWithRetry(
  () => import("./ConversationLegacyToolRenderer"),
);
const legacySurface = { pluginId: "legacy-tool-renderers" };

/** Main-chat display extension; read-only viewers never mount this surface. */
export function ConversationToolRenderer({
  entry,
  fallback,
  turnEnded = false,
  historyHasNewer = false,
}: {
  entry: ExecutionEntry<HistoryRecord>;
  fallback: ReactNode;
  turnEnded?: boolean;
  historyHasNewer?: boolean;
}) {
  const owner = useContext(ToolCallControlContext);
  const lists = useChatListSnapshot();
  const tool = entry.tool;
  if (!tool?.call) return fallback;
  const name = toolRendererName(tool);
  if (!name) return fallback;
  const registration = [...lists.customToolRender]
    .reverse()
    .find((item) => item.item.toolName === name);
  if (!registration && !owner) return fallback;
  // An ended turn does not prove interruption when its result is off-window.
  if (!registration && historyHasNewer && !tool.result) return fallback;
  const status = toolExecutionStatus(tool);
  // V1 has no unknown-result state and treats a missing result as running
  // or interrupted. Keep the raw detail when neither conveys the evidence.
  if (
    !registration &&
    (tool.result
      ? status === "unknown"
      : status === "failed" || status === "interrupted")
  )
    return fallback;
  const message = tool.result?.message ?? tool.call.message;
  const data: HistoryRecord["message"] = structuredClone({
    ...message,
    content: [
      ...(tool.call.message.content as unknown[]),
      ...((tool.result?.message.content as unknown[] | undefined) ?? []),
    ],
  });
  // Normalize only the detached legacy display copy. Modern renderers
  // receive the original envelope and its structured result fields.
  if (!registration && tool.result) {
    if (status === "failed") data.status = "failed";
    if (status === "interrupted") data.status = "canceled";
  }
  const props = {
    data,
    result: structuredClone(tool.resultData?.output),
    sessionId: entry.records[0].scope.chatId,
    messageId: String(message.id ?? entry.key),
    conversation: { ...entry.records[0].scope },
  };
  const Renderer = registration?.item.render;
  return (
    <ToolCallTurnEndedContext.Provider value={turnEnded}>
      <ConversationPluginSurface
        entry={registration ?? legacySurface}
        field="customToolRender"
        fallback={fallback}
      >
        {Renderer ? (
          <Renderer {...props} />
        ) : (
          <Suspense fallback={fallback}>
            <LegacyToolRenderer
              toolName={name}
              fallback={fallback}
              cardProps={props}
            />
          </Suspense>
        )}
      </ConversationPluginSurface>
    </ToolCallTurnEndedContext.Provider>
  );
}
