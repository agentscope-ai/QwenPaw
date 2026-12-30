import { setPendingProjectDirectory } from "../../project-directory/pendingProjectDirectory";
import { notifyProjectDirectoryChanged } from "../../project-directory/projectDirectoryChangeEvent";
import {
  readPendingThinkingModelKey,
  setPendingThinking,
} from "../../session-settings/pendingThinking";
import { request } from "../../../api/request";
import { withPendingSessionSettings } from "../../session-settings/pendingSessionSettings";
import type { ThinkingView } from "../../thinking/types";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import { ChatList } from "../../../plugins/registry/slotKeys";
import { applyChatPayloadTransforms } from "../../../pages/Chat/chatPayload";
import type { SubmissionPreparation } from "./execution";

/** Capture synchronous settings and extension membership before draft creation or network waits. */
export function captureSubmissionPreparation({
  agentId,
  chatId,
  settingsId,
  native,
  controls,
}: {
  agentId: string;
  chatId: string | null;
  settingsId: string;
  native: boolean;
  controls?: Record<string, unknown>;
}) {
  const pending = native
    ? withPendingSessionSettings({}, agentId, settingsId).requestBody
    : {};
  const captured = structuredClone({ pending, controls });
  const extensions = chatExtensions.getListSnapshot();
  const transforms = extensions[ChatList.requestPayloadTransforms].slice();
  const pendingContext = (captured.pending.request_context ?? {}) as Record<
    string,
    unknown
  >;
  const model = pendingContext.session_model as
    | { provider_id: string; model: string }
    | undefined;
  const thinkingKey = model
    ? `${model.provider_id}:${model.model}`
    : pendingContext.session_thinking !== undefined
    ? readPendingThinkingModelKey(agentId, settingsId)
    : "";
  let ownerChatId = chatId;
  const prepare: SubmissionPreparation = async ({
    session,
    payload,
    requestId,
    signal,
  }) => {
    if (session.agentId !== agentId)
      throw new Error("Submission settings belong to another agent");
    if (ownerChatId !== null && session.chatId !== ownerChatId)
      throw new Error("Submission settings belong to another chat");
    signal.throwIfAborted();
    ownerChatId = session.chatId;
    if (native) {
      const url = model
        ? `/chats/thinking-default?${new URLSearchParams({
            provider_id: model.provider_id,
            model: model.model,
          })}`
        : `/chats/${encodeURIComponent(session.chatId)}/thinking`;
      const view = await request<ThinkingView>(url, {
        headers: { "X-Agent-Id": agentId },
        signal,
      });
      signal.throwIfAborted();
      if (!view.provider_id || !view.model)
        throw new Error("No active model configured for this conversation");
    }
    const transformed = applyChatPayloadTransforms(
      {
        ...payload,
        stream: true,
        session_id: session.runtimeSessionId,
        user_id: session.userId,
        channel: session.channel,
      },
      agentId,
      requestId,
      transforms,
    );
    // An absent host setting means inherit. The console can persist even
    // the legacy single-directory field supplied by a payload transform.
    const requestContext = {
      ...(transformed.request_context as Record<string, unknown> | undefined),
    };
    for (const key of [
      "session_model",
      "session_thinking",
      "session_project_dir",
      "session_project_dirs",
      "approval_level",
      "backend_controls",
    ])
      delete requestContext[key];
    if (native) {
      Object.assign(requestContext, pendingContext);
      if (captured.controls?.approval_level)
        requestContext.approval_level = captured.controls.approval_level;
    } else {
      requestContext.backend_controls =
        captured.controls?.backend_controls ?? {};
    }
    const prepared = { ...transformed, request_context: requestContext };
    // Detach before resolving prepare. A transform's queued microtask can run
    // before the execution runtime resumes and captures its own snapshot.
    return transforms.length ? structuredClone(prepared) : prepared;
  };
  return {
    prepare,
    settle(outcome: "accepted" | "rejected" | "unknown") {
      if (!native || outcome !== "accepted") return;
      const latest = withPendingSessionSettings({}, agentId, settingsId)
        .requestBody.request_context as Record<string, unknown> | undefined;
      const unchanged = (field: string) =>
        pendingContext[field] !== undefined &&
        JSON.stringify(latest?.[field]) ===
          JSON.stringify(pendingContext[field]);
      if (
        unchanged("session_thinking") &&
        (model
          ? `${model.provider_id}:${model.model}`
          : readPendingThinkingModelKey(agentId, settingsId)) === thinkingKey &&
        JSON.stringify(latest?.session_model) ===
          JSON.stringify(pendingContext.session_model)
      )
        setPendingThinking(agentId, settingsId, null, thinkingKey);
      if (unchanged("session_project_dirs")) {
        setPendingProjectDirectory(agentId, settingsId, null);
        notifyProjectDirectoryChanged(
          {
            kind: "session",
            agentId,
            sessionId: settingsId,
            chatId: ownerChatId ?? undefined,
          },
          { preserveTabs: true },
        );
      }
    },
  };
}
