import {
  migratePendingBackend,
  pendingBackend,
  withPendingBackend,
} from "./sessionBackend";
import {
  clearPendingModel,
  migratePendingModel,
  readPendingModel,
  saveSessionModel,
  withPendingModel,
} from "./sessionModel";
import {
  getPendingProjectDirs,
  migratePendingProjectDirectory,
  setPendingProjectDirectory,
  withPendingProjectDirectory,
} from "../project-directory/pendingProjectDirectory";
import {
  migratePendingThinking,
  pendingThinkingModelKey,
  readPendingThinking,
  sessionThinkingApi,
  setPendingThinking,
  withPendingThinking,
} from "../thinking/sessionThinkingApi";
import { chatProjectDirectoryApi } from "@/api/modules/chatProjectDirectory";

export function migratePendingSessionSettings(
  agentId: string,
  from: string,
  to: string,
) {
  migratePendingBackend(agentId, from, to);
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
      withPendingThinking(
        withPendingBackend(project.requestBody, agentId, sessionId),
        agentId,
        sessionId,
      ),
      agentId,
      sessionId,
    ),
  };
}

/** What the user picked for a chat that is not saved yet. */
function readPendingSessionSettings(agentId: string, sessionId: string) {
  const modelKey = pendingThinkingModelKey(agentId, sessionId);
  return {
    // The first panel request carries this choice. Check it didn't change
    // while creating the chat, alongside the picks saved below.
    backend: pendingBackend(agentId, sessionId),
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
 * The returned function clears the draft after creation. It throws
 * AbortError if the user changed the picks in the meantime.
 */
export async function savePendingSessionSettings(
  agentId: string,
  sessionId: string,
  chatId: string,
) {
  const saved = readPendingSessionSettings(agentId, sessionId);
  const { dirs, model, thinking, modelKey } = saved;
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

  // The user may edit the draft both while saving and while waiting
  // for other initializers to finish creating the shared chat.
  function requireUnchanged() {
    const now = readPendingSessionSettings(agentId, sessionId);
    if (JSON.stringify(now) !== JSON.stringify(saved))
      throw new DOMException("Picks changed", "AbortError");
  }
  requireUnchanged();
  return function clearSavedDraft() {
    requireUnchanged();
    if (dirs) setPendingProjectDirectory(agentId, sessionId, null);
    if (thinking) setPendingThinking(agentId, sessionId, null, modelKey);
    if (model) clearPendingModel(agentId, sessionId);
  };
}
