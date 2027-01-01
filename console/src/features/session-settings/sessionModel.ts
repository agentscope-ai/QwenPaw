import { clearPendingThinking } from "./pendingThinking";
import { pendingBackend } from "./sessionBackend";
import { request } from "@/api/request";
import type { ActiveModelsInfo } from "@/api/types";
import type { ThinkingView } from "../thinking/types";

export interface SessionModelScope {
  sessionId: string;
  chatId?: string | null;
}
export interface SessionModel {
  provider_id: string;
  model: string;
}
const key = (agent: string, session: string) =>
  `qwenpaw-session-model:${agent}:${session}`;
type PendingModelSettings = Partial<SessionModel>;
function readPendingSettings(
  agent: string,
  session: string,
): PendingModelSettings {
  return JSON.parse(sessionStorage.getItem(key(agent, session)) || "{}");
}
function updatePendingSettings(
  agent: string,
  session: string,
  changes: PendingModelSettings,
) {
  sessionStorage.setItem(
    key(agent, session),
    JSON.stringify({ ...readPendingSettings(agent, session), ...changes }),
  );
}
export function readPendingModel(
  agent: string,
  session: string,
): SessionModel | null {
  const { provider_id, model } = readPendingSettings(agent, session);
  return provider_id && model ? { provider_id, model } : null;
}
export function clearPendingModel(agent: string, session: string) {
  sessionStorage.removeItem(key(agent, session));
}
export function migratePendingModel(agent: string, from: string, to: string) {
  if (from === to) return;
  const raw = sessionStorage.getItem(key(agent, from));
  if (raw) {
    sessionStorage.setItem(key(agent, to), raw);
    sessionStorage.removeItem(key(agent, from));
  }
}
export function withPendingModel(
  body: Record<string, unknown>,
  agent: string,
  session: string,
) {
  const model = readPendingModel(agent, session);
  if (!model) return body;
  return {
    ...body,
    request_context: {
      ...((body.request_context as Record<string, unknown>) || {}),
      session_model: model,
    },
  };
}
function nativeModelPreviewUrl(model: SessionModel | null) {
  return `/chats/thinking-default?${new URLSearchParams({
    harness: "qwenpaw",
    ...model,
  })}`;
}

// Until its first message has saved the Harness, a chat answers for the
// Agent's default one. A draft that selects the built-in agent is therefore
// read as a new chat's is.
function readsDraft(agent: string, scope: SessionModelScope) {
  return (
    !scope.chatId ||
    pendingBackend(agent, scope.sessionId)?.backend_id === "qwenpaw"
  );
}

export function modelViewUrl(agent: string, scope: SessionModelScope) {
  if (scope.chatId && !readsDraft(agent, scope))
    return `/chats/${encodeURIComponent(scope.chatId)}/thinking`;
  return nativeModelPreviewUrl(readPendingModel(agent, scope.sessionId));
}
function activeModels(view: ThinkingView): ActiveModelsInfo {
  return {
    active_llm:
      view.provider_id && view.model
        ? {
            provider_id: view.provider_id,
            model: view.model,
          }
        : null,
    effective_max_input_length: view.effective_max_input_length,
  };
}
export async function loadSessionThinkingView(
  agent: string,
  scope: SessionModelScope,
): Promise<ThinkingView> {
  const pending = readPendingModel(agent, scope.sessionId);
  const draft = readsDraft(agent, scope);
  const view = await request<ThinkingView>(modelViewUrl(agent, scope), {
    headers: { "X-Agent-Id": agent },
  });
  // A preview of the draft acknowledges nothing: the model stays pending
  // until the first message has carried it.
  if (draft || !pending) return view;
  // A newly allocated chat can be read before the first turn saves its model.
  // Keep the submitted choice until the server acknowledges that exact model.
  if (
    view.model_source === "session" &&
    view.provider_id === pending.provider_id &&
    view.model === pending.model
  ) {
    const current = readPendingModel(agent, scope.sessionId);
    if (
      current?.model === pending.model &&
      current.provider_id === pending.provider_id
    ) {
      clearPendingModel(agent, scope.sessionId);
    }
    return view;
  }
  const preview = await request<ThinkingView>(nativeModelPreviewUrl(pending), {
    headers: { "X-Agent-Id": agent },
  });
  return { ...preview, model_source: "session" };
}

export async function loadSessionModel(
  agent: string,
  scope: SessionModelScope,
) {
  return activeModels(await loadSessionThinkingView(agent, scope));
}
export async function saveSessionModel(
  agent: string,
  scope: SessionModelScope,
  model: SessionModel | null,
) {
  if (!scope.chatId) {
    if (!model) {
      clearPendingModel(agent, scope.sessionId);
      return loadSessionModel(agent, scope);
    }
    const view = await request<ThinkingView>(nativeModelPreviewUrl(model), {
      headers: { "X-Agent-Id": agent },
    });
    updatePendingSettings(agent, scope.sessionId, model);
    return activeModels(view);
  }
  const view = await request<ThinkingView>(
    `/chats/${encodeURIComponent(scope.chatId)}/model`,
    {
      method: "PUT",
      headers: { "X-Agent-Id": agent },
      body: JSON.stringify(model),
    },
  );
  clearPendingModel(agent, scope.sessionId);
  return activeModels(view);
}

export async function resetSessionModel(
  agent: string,
  scope: SessionModelScope,
) {
  const models = await saveSessionModel(agent, scope, null);
  clearPendingThinking(agent, scope.sessionId);
  return models;
}
