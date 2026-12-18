import { buildAuthHeaders } from "../../../api/authHeaders";
import { getApiUrl } from "../../../api/config";
import { chatApi } from "../../../api/modules/chat";
import type { ConversationRef } from "../domain/history";

export interface ConversationSession extends ConversationRef {
  runtimeSessionId: string;
  userId: string;
  channel: string;
}

export interface ExecutionTransport {
  send(
    session: ConversationSession,
    payload: Record<string, unknown>,
    signal: AbortSignal,
  ): Promise<Response>;
  resume(session: ConversationSession, signal: AbortSignal): Promise<Response>;
  stop(session: ConversationSession): Promise<{
    stopped: boolean;
    tool_scope_incomplete?: boolean;
  }>;
  status(
    session: ConversationSession,
    signal: AbortSignal,
  ): Promise<{ status: "idle" | "running" }>;
}

/** Only local encoding failures prove that fetch was never called. */
export class PayloadEncodingError extends Error {}

function openStream(
  session: ConversationSession,
  payload: Record<string, unknown>,
  signal: AbortSignal,
  reconnect: boolean,
) {
  let body: string;
  try {
    body = JSON.stringify({
      ...payload,
      session_id: session.runtimeSessionId,
      user_id: session.userId,
      channel: session.channel,
      stream: true,
      reconnect,
    });
  } catch {
    throw new PayloadEncodingError("Cannot encode chat payload");
  }
  return fetch(
    getApiUrl(
      reconnect ? "/console/chat?materialized_replay=1" : "/console/chat",
    ),
    {
      method: "POST",
      headers: {
        ...buildAuthHeaders(),
        "Content-Type": "application/json",
        "X-Agent-Id": session.agentId,
      },
      signal,
      body,
    },
  );
}

/** Session routing remains the existing backend tuple, never a chatId alias. */
export const executionTransport: ExecutionTransport = {
  send: (session, payload, signal) =>
    openStream(session, payload, signal, false),
  resume: (session, signal) => openStream(session, {}, signal, true),
  stop: (session) => chatApi.stopChat(session.chatId, session.agentId),
  status: (session, signal) =>
    chatApi.getChatStatus(session.chatId, { agentId: session.agentId, signal }),
};
