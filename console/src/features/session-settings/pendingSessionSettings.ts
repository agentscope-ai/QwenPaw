import {
  clearPendingModel,
  migratePendingModel,
  readPendingModel,
  saveSessionModel,
  withPendingModel,
  type SessionModel,
} from "./sessionModel";
import {
  getPendingProjectDirs,
  migratePendingProjectDirectory,
  setPendingProjectDirectory,
  withPendingProjectDirectory,
  type PendingProjectDirEntry,
} from "../project-directory/pendingProjectDirectory";
import {
  migratePendingThinking,
  pendingThinkingModelKey,
  readPendingThinking,
  sessionThinkingApi,
  setPendingThinking,
  withPendingThinking,
} from "../thinking/sessionThinkingApi";
import type { ThinkingPreference } from "../thinking/types";
import { chatProjectDirectoryApi } from "@/api/modules/chatProjectDirectory";

export function migratePendingSessionSettings(
  agentId: string,
  from: string,
  to: string,
) {
  migratePendingProjectDirectory(agentId, from, to);
  migratePendingThinking(agentId, from, to);
  migratePendingModel(agentId, from, to);
}

export function withPendingSessionSettings(
  body: Record<string, unknown>,
  agentId: string,
  sessionId: string,
) {
  const project = withPendingProjectDirectory(body, agentId, sessionId);
  return {
    ...project,
    requestBody: withPendingModel(
      withPendingThinking(project.requestBody, agentId, sessionId),
      agentId,
      sessionId,
    ),
  };
}

/** What the user picked for a chat that is not saved yet. */
export interface PendingSessionSettings {
  dirs: PendingProjectDirEntry[] | null;
  model: SessionModel | null;
  thinking: ThinkingPreference | null;
  /** The model that `thinking` was picked for. */
  modelKey: string;
}

export function readPendingSessionSettings(
  agentId: string,
  sessionId: string,
): PendingSessionSettings {
  const modelKey = pendingThinkingModelKey(agentId, sessionId);
  return {
    dirs: getPendingProjectDirs(agentId, sessionId)?.dirs ?? null,
    model: readPendingModel(agentId, sessionId),
    thinking: readPendingThinking(agentId, sessionId, modelKey),
    modelKey,
  };
}

/**
 * Store a draft's picks on its saved chat. They ride on the first typed
 * request only, so a first turn that sends none stores them itself. The
 * model comes before the thinking level that was picked for it.
 */
export async function savePendingSessionSettings(
  agentId: string,
  chatId: string,
  { dirs, model, thinking, modelKey }: PendingSessionSettings,
) {
  if (dirs) await chatProjectDirectoryApi.setProjectDirs(chatId, dirs, agentId);
  // Scoped to the chat: the draft keeps its picks until all are stored.
  if (model)
    await saveSessionModel(agentId, { sessionId: chatId, chatId }, model);
  if (thinking)
    await sessionThinkingApi.set(
      agentId,
      chatId,
      thinking,
      modelKey || undefined,
    );
}

/** Drop the stored picks from the draft, except those changed meanwhile. */
export function clearSavedSessionSettings(
  agentId: string,
  sessionId: string,
  saved: PendingSessionSettings,
) {
  const now = readPendingSessionSettings(agentId, sessionId);
  const kept = (key: "dirs" | "model" | "thinking") =>
    saved[key] && JSON.stringify(now[key]) === JSON.stringify(saved[key]);
  if (kept("dirs")) setPendingProjectDirectory(agentId, sessionId, null);
  if (kept("thinking") && now.modelKey === saved.modelKey)
    setPendingThinking(agentId, sessionId, null, saved.modelKey);
  if (kept("model")) clearPendingModel(agentId, sessionId);
}
