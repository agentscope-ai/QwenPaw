import type { SessionBackendView } from "@/features/session-settings/sessionBackend";
import { request } from "../request";
import { getApiUrl, getApiToken } from "../config";
import { buildAuthHeaders } from "../authHeaders";
import type {
  ChatSpec,
  ChatHistory,
  ChatMessagePage,
  ChatUserMessagePage,
  ChatResolution,
  ChatDeleteResponse,
  ChatUpdateRequest,
  ChatGroup,
  BatchArchiveResult,
  Session,
} from "../types";

/** Response from POST /console/upload. url = filename only; agent_id from header. */
export interface ChatUploadResponse {
  url: string;
  file_name: string;
  stored_name?: string;
}

export interface ChatSubscription extends Record<string, unknown> {
  id: string;
  source: string;
  topic: string;
  target: "session" | "inbox";
  mode: "inject" | "follow_up" | null;
  parameters?: Record<string, unknown>;
  match?: Record<string, unknown>;
  once?: boolean;
  expires_at?: number;
  status: "active" | "pending" | "failed" | "unavailable" | "expired";
}

export type SessionCommand =
  | { action: "stop" | "stop_all" | "cancel_all" | "list" | "invalid" }
  | { action: "cancel" | "promote"; label: string }
  | { action: "steer" | "interrupt" | "follow_up"; text: string };

export interface InputReceipt {
  run_id?: string | null;
  disposition: string;
  status: string;
  reason?: string;
}

export interface ConsoleQueueInput {
  queue_label?: string;
  input_id: string;
  status: "pending" | "paused";
  text: string;
  attachments: { url: string; name?: string | null; type?: string | null }[];
  approval_level?: string | null;
  // What the input was written for, in a chat a user opened in the Console.
  expected_session_backend?: string;
  expected_approval?: string;
  received_at: string;
}

export interface ChatStatusResponse {
  private_reply_id?: string;
  status: "idle" | "running";
  run_id?: string | null;
}

export interface HarnessReplacement {
  revision: string;
  project: string;
}

const FILES_PREVIEW = "/files/preview";
const chatInputPath = (chatId: string, inputId: string) =>
  `/console/chat/input/${encodeURIComponent(
    chatId,
  )}?input_id=${encodeURIComponent(inputId)}`;

export interface RegenerationInput {
  effective_harness: string;
  message_id: string;
  client_message_id: string | null;
  content: Array<Record<string, unknown>>;
}

export const chatApi = {
  getRegenerationInput: (chatId: string, turnId: string, agentId: string) =>
    request<RegenerationInput>(
      `/chats/${encodeURIComponent(
        chatId,
      )}/regeneration-input?${new URLSearchParams({ turn_id: turnId })}`,
      { headers: { "X-Agent-Id": agentId } },
    ),
  // With `draft`, the answer also says whether a first choice still applies.
  getChatHarness: (chatId: string, agentId: string, draft = false) =>
    request<SessionBackendView>(
      `/chats/${encodeURIComponent(chatId)}/harness${
        draft ? "?draft=true" : ""
      }`,
      { headers: { "X-Agent-Id": agentId } },
    ),
  getHarnessAdmission: (
    chatId: string,
    agentId: string,
    expected: string,
    approval?: string,
  ) => {
    const params = new URLSearchParams({ expected });
    if (approval) params.set("expected_approval", approval);
    return request<{
      harness: string;
      effective_approval?: string | null;
      issue: {
        code: string;
        message: string;
        action?:
          | "update_plugin"
          | "replace_diverged_thread"
          | "replace_incomplete_thread";
        previous_project?: string;
        replacement?: HarnessReplacement;
      } | null;
    }>(`/chats/${encodeURIComponent(chatId)}/harness/admission?${params}`, {
      headers: { "X-Agent-Id": agentId },
    });
  },
  authorizeHarnessReplacement: (
    chatId: string,
    agentId: string,
    harness: string,
    replacement: HarnessReplacement,
  ) =>
    request<void>(`/chats/${encodeURIComponent(chatId)}/harness/replacement`, {
      method: "POST",
      headers: { "X-Agent-Id": agentId },
      body: JSON.stringify({ harness, ...replacement }),
    }),
  resolveChat: (
    chatId: string,
    options?: { currentAgentId?: string; signal?: AbortSignal },
  ) => {
    const params = new URLSearchParams({ chat_id: chatId });
    if (options?.currentAgentId)
      params.set("current_agent_id", options.currentAgentId);
    return request<ChatResolution>(`/chats/resolve?${params}`, {
      signal: options?.signal,
    });
  },

  /** Upload a file for chat attachment. Returns URL path for content. */
  uploadFile: async (
    file: File,
    agentId?: string,
  ): Promise<ChatUploadResponse> => {
    const formData = new FormData();
    formData.append("file", file);
    const response = await fetch(getApiUrl("/console/upload"), {
      method: "POST",
      headers: {
        ...buildAuthHeaders(),
        ...(agentId ? { "X-Agent-Id": agentId } : {}),
      },
      body: formData,
    });
    if (!response.ok) {
      const text = await response.text().catch(() => "");
      throw new Error(
        `Upload failed: ${response.status} ${response.statusText}${
          text ? ` - ${text}` : ""
        }`,
      );
    }
    return response.json();
  },

  filePreviewUrl: (filename: string): string => {
    if (!filename) return "";
    if (filename.startsWith("http://") || filename.startsWith("https://"))
      return filename;
    const cleaned = filename.replace(/^\/+/, "");
    const path = `${FILES_PREVIEW}/${cleaned}`;
    const url = getApiUrl(path);

    const token = getApiToken();
    if (token) {
      return `${url}?token=${encodeURIComponent(token)}`;
    }

    return url;
  },
  listChats: (params?: {
    user_id?: string;
    channel?: string;
    archived?: boolean;
    include_app_owned?: boolean;
    agentId?: string;
  }) => {
    const searchParams = new URLSearchParams();
    if (params?.user_id) searchParams.append("user_id", params.user_id);
    if (params?.channel) searchParams.append("channel", params.channel);
    if (params?.archived !== undefined)
      searchParams.append("archived", String(params.archived));
    if (params?.include_app_owned !== undefined)
      searchParams.append(
        "include_app_owned",
        String(params.include_app_owned),
      );
    const query = searchParams.toString();
    const path = `/chats${query ? `?${query}` : ""}`;
    return params?.agentId
      ? request<ChatSpec[]>(path, {
          headers: { "X-Agent-Id": params.agentId },
        })
      : request<ChatSpec[]>(path);
  },

  createChat: (chat: Partial<ChatSpec>) =>
    request<ChatSpec>("/chats", {
      method: "POST",
      body: JSON.stringify(chat),
    }),

  forkCapability: (chatId: string, turnId: string, agentId?: string) =>
    request<{ can_fork: boolean; reason: string | null }>(
      `/chats/${encodeURIComponent(
        chatId,
      )}/fork-capability?turn_id=${encodeURIComponent(turnId)}`,
      { headers: agentId ? { "X-Agent-Id": agentId } : undefined },
    ),

  forkChat: (chatId: string, turnId: string, agentId?: string) =>
    request<ChatSpec>(`/chats/${encodeURIComponent(chatId)}/fork`, {
      method: "POST",
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
      body: JSON.stringify({ turn_id: turnId }),
    }),

  getChat: (
    chatId: string,
    options?: {
      signal?: AbortSignal;
      include_app_owned?: boolean;
      agentId?: string;
    },
  ) => {
    const searchParams = new URLSearchParams({ full_history: "false" });
    if (options?.include_app_owned !== undefined)
      searchParams.append(
        "include_app_owned",
        String(options.include_app_owned),
      );
    const query = searchParams.toString();
    return request<ChatHistory>(
      `/chats/${encodeURIComponent(chatId)}${query ? `?${query}` : ""}`,
      {
        signal: options?.signal,
        headers: options?.agentId
          ? { "X-Agent-Id": options.agentId }
          : undefined,
      },
    );
  },

  getSubscriptions: (chatId: string, agentId: string) =>
    request<{
      subscriptions: ChatSubscription[];
    }>(`/console/chat/${encodeURIComponent(chatId)}/subscriptions`, {
      headers: { "X-Agent-Id": agentId },
    }),

  unsubscribe: (chatId: string, agentId: string, id: string) =>
    request<{ removed: string }>(
      `/console/chat/${encodeURIComponent(
        chatId,
      )}/subscriptions/${encodeURIComponent(id)}`,
      { method: "DELETE", headers: { "X-Agent-Id": agentId } },
    ),

  getChatStatus: (
    chatId: string,
    options?: { signal?: AbortSignal; agentId?: string; replyChannel?: string },
  ) => {
    const query = options?.replyChannel
      ? "?reply_channel=" + encodeURIComponent(options.replyChannel)
      : "";
    return request<ChatStatusResponse>(
      `/chats/${encodeURIComponent(chatId)}/status${query}`,
      {
        signal: options?.signal,
        headers: options?.agentId
          ? { "X-Agent-Id": options.agentId }
          : undefined,
      },
    );
  },

  getChatMessages: (
    chatId: string,
    options?: {
      before?: string;
      wait_for_migration?: boolean;
      agentId?: string;
      after_message_id?: string;
      before_message_id?: string;
      limit?: number;
      signal?: AbortSignal;
      include_app_owned?: boolean;
    },
  ) => {
    const searchParams = new URLSearchParams();
    if (options?.before) searchParams.append("before", options.before);
    if (options?.before_message_id)
      searchParams.append("before_message_id", options.before_message_id);
    if (options?.after_message_id)
      searchParams.append("after_message_id", options.after_message_id);
    if (options?.limit !== undefined)
      searchParams.append("limit", String(options.limit));
    if (options?.include_app_owned !== undefined)
      searchParams.append(
        "include_app_owned",
        String(options.include_app_owned),
      );
    if (options?.wait_for_migration)
      searchParams.append("wait_for_migration", "true");
    const query = searchParams.toString();
    return request<ChatMessagePage>(
      `/chats/${encodeURIComponent(chatId)}/messages${
        query ? `?${query}` : ""
      }`,
      {
        signal: options?.signal,
        headers: options?.agentId
          ? { "X-Agent-Id": options.agentId }
          : undefined,
      },
    );
  },

  getChatUserMessageText: (
    chatId: string,
    messageId: string,
    signal?: AbortSignal,
  ) =>
    request<{ text: string }>(
      `/chats/${encodeURIComponent(chatId)}/user-messages/${encodeURIComponent(
        messageId,
      )}`,
      { signal },
    ),

  getChatUserMessages: (
    chatId: string,
    options?: {
      before?: string;
      limit?: number;
      signal?: AbortSignal;
      include_app_owned?: boolean;
    },
  ) => {
    const searchParams = new URLSearchParams();
    if (options?.before) searchParams.append("before", options.before);
    if (options?.limit !== undefined) {
      searchParams.append("limit", String(options.limit));
    }
    if (options?.include_app_owned !== undefined) {
      searchParams.append(
        "include_app_owned",
        String(options.include_app_owned),
      );
    }
    const query = searchParams.toString();
    return request<ChatUserMessagePage>(
      `/chats/${encodeURIComponent(chatId)}/user-messages${
        query ? `?${query}` : ""
      }`,
      { signal: options?.signal },
    );
  },

  updateChat: (chatId: string, chat: ChatUpdateRequest) =>
    request<ChatSpec>(`/chats/${encodeURIComponent(chatId)}`, {
      method: "PUT",
      body: JSON.stringify(chat),
    }),

  deleteChat: (chatId: string) =>
    request<ChatDeleteResponse>(`/chats/${encodeURIComponent(chatId)}`, {
      method: "DELETE",
    }),

  batchDeleteChats: (chatIds: string[]) =>
    request<{ success: boolean; deleted_count: number }>(
      "/chats/batch-delete",
      {
        method: "POST",
        body: JSON.stringify(chatIds),
      },
    ),

  archiveChat: (chatId: string, agentId?: string) =>
    request<ChatSpec>(`/chats/${encodeURIComponent(chatId)}/archive`, {
      method: "POST",
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
    }),

  unarchiveChat: (chatId: string, agentId?: string) =>
    request<ChatSpec>(`/chats/${encodeURIComponent(chatId)}/unarchive`, {
      method: "POST",
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
    }),

  batchArchiveChats: (chatIds: string[], agentId?: string) =>
    request<BatchArchiveResult>("/chats/actions/batch-archive", {
      method: "POST",
      body: JSON.stringify({ chat_ids: chatIds }),
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
    }),

  batchUnarchiveChats: (chatIds: string[], agentId?: string) =>
    request<BatchArchiveResult>("/chats/actions/batch-unarchive", {
      method: "POST",
      body: JSON.stringify({ chat_ids: chatIds }),
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
    }),

  listGroups: () => request<ChatGroup[]>("/chats/groups"),

  createGroup: (name: string) =>
    request<ChatGroup>("/chats/groups", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),

  updateGroup: (groupId: string, update: { name?: string; pinned?: boolean }) =>
    request<ChatGroup>(`/chats/groups/${encodeURIComponent(groupId)}`, {
      method: "PUT",
      body: JSON.stringify(update),
    }),

  reorderGroups: (groupIds: string[]) =>
    request<ChatGroup[]>("/chats/groups/order", {
      method: "PUT",
      body: JSON.stringify({ group_ids: groupIds }),
    }),

  deleteGroup: (groupId: string) =>
    request<{ success: boolean; group_id: string }>(
      `/chats/groups/${encodeURIComponent(groupId)}`,
      { method: "DELETE" },
    ),

  submitChatInput: (
    chatId: string,
    inputId: string,
    content: Array<Record<string, unknown>>,
    agentId: string,
    admission: {
      intent: "auto" | "follow_up" | "steer" | "interrupt";
      approvalLevel?: string;
      // What the page showed of the chat when the input was written.
      expectedHarness?: string;
      expectedApproval?: string;
      duringRunId?: string;
    },
  ) =>
    request<InputReceipt>("/console/chat/input", {
      method: "POST",
      headers: { "X-Agent-Id": agentId },
      body: JSON.stringify({
        chat_id: chatId,
        intent: admission.intent,
        ...(admission.intent === "steer" || admission.intent === "interrupt"
          ? { expected_run_id: admission.duringRunId }
          : { submitted_during_run_id: admission.duringRunId }),
        approval_level: admission.approvalLevel,
        expected_session_backend: admission.expectedHarness,
        expected_approval: admission.expectedApproval,
        input_id: inputId,
        input: [
          {
            role: "user",
            content,
            metadata: { qwenpaw_client_message_id: inputId },
          },
        ],
      }),
    }),

  parseSessionCommand: (query: string, rich: boolean) =>
    request<SessionCommand | null>("/console/chat/command/parse", {
      method: "POST",
      body: JSON.stringify({ query, rich }),
    }),

  queueLabels: (chatId: string, agentId: string, ids: string[]) =>
    request<Record<string, string>>(
      `/console/chat/queue/${encodeURIComponent(chatId)}/labels`,
      {
        method: "POST",
        headers: { "X-Agent-Id": agentId },
        body: JSON.stringify(ids),
      },
    ),

  getChatQueue: (chatId: string, agentId: string, signal?: AbortSignal) =>
    request<ConsoleQueueInput[]>(
      `/console/chat/queue/${encodeURIComponent(chatId)}`,
      {
        headers: { "X-Agent-Id": agentId },
        signal,
      },
    ),

  getInputReceipts: (
    chatId: string,
    inputIds: string[],
    agentId: string,
    signal?: AbortSignal,
  ) =>
    request<(InputReceipt | null)[]>(
      `/console/chat/queue/${encodeURIComponent(chatId)}/receipts`,
      {
        method: "POST",
        headers: { "X-Agent-Id": agentId },
        body: JSON.stringify(inputIds),
        signal,
      },
    ),

  withdrawChatInput: (chatId: string, inputId: string, agentId: string) =>
    request<InputReceipt>(chatInputPath(chatId, inputId), {
      method: "DELETE",
      headers: { "X-Agent-Id": agentId },
    }),

  deleteChatInput: (chatId: string, inputId: string, agentId: string) =>
    request<InputReceipt>(`${chatInputPath(chatId, inputId)}&discard=true`, {
      method: "DELETE",
      headers: { "X-Agent-Id": agentId },
    }),

  pauseChatQueue: (chatId: string, agentId: string) =>
    request<string[]>(
      `/console/chat/queue/${encodeURIComponent(chatId)}/pause`,
      {
        method: "POST",
        headers: { "X-Agent-Id": agentId },
      },
    ),

  resumeChatQueue: (
    chatId: string,
    inputId: string,
    agentId: string,
    scope: "input" | "next" | "queue" = "queue",
    expectedIds?: string[],
    expectedRunId?: string,
  ) =>
    request<InputReceipt>(
      `/console/chat/queue/${encodeURIComponent(
        chatId,
      )}/resume?input_id=${encodeURIComponent(inputId)}&scope=${scope}${
        expectedRunId === undefined
          ? ""
          : `&expected_run_id=${encodeURIComponent(expectedRunId)}`
      }`,
      {
        method: "POST",
        body: JSON.stringify(expectedIds),
        headers: { "X-Agent-Id": agentId },
      },
    ),

  clearChatQueue: (
    chatId: string,
    agentId: string,
    runId: string | undefined,
    stop: boolean,
  ) => {
    const params = new URLSearchParams({ stop: String(stop) });
    if (runId) params.set("expected_run_id", runId);
    return request<{ stopped: boolean; cleared_input_ids: string[] }>(
      `/console/chat/queue/${encodeURIComponent(chatId)}/cancel?${params}`,
      { method: "POST", headers: { "X-Agent-Id": agentId } },
    );
  },

  stopChat: (chatId: string, agentId?: string, runId?: string) =>
    request<{ stopped: boolean }>(
      `/console/chat/stop?chat_id=${encodeURIComponent(chatId)}${
        runId ? `&expected_run_id=${encodeURIComponent(runId)}` : ""
      }`,
      {
        method: "POST",
        ...(agentId ? { headers: { "X-Agent-Id": agentId } } : {}),
      },
    ),
};

export const sessionApi = {
  listSessions: (params?: { user_id?: string; channel?: string }) => {
    const searchParams = new URLSearchParams();
    if (params?.user_id) searchParams.append("user_id", params.user_id);
    if (params?.channel) searchParams.append("channel", params.channel);
    const query = searchParams.toString();
    return request<Session[]>(`/chats${query ? `?${query}` : ""}`);
  },

  getSession: (sessionId: string) =>
    request<ChatHistory>(`/chats/${encodeURIComponent(sessionId)}`),

  deleteSession: (sessionId: string, agentId?: string) =>
    request<ChatDeleteResponse>(`/chats/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
    }),

  createSession: (session: Partial<Session>) =>
    request<Session>("/chats", {
      method: "POST",
      body: JSON.stringify(session),
    }),

  updateSession: (
    sessionId: string,
    session: ChatUpdateRequest,
    agentId?: string,
  ) =>
    request<Session>(`/chats/${encodeURIComponent(sessionId)}`, {
      method: "PUT",
      body: JSON.stringify(session),
      headers: agentId ? { "X-Agent-Id": agentId } : undefined,
    }),

  batchDeleteSessions: (sessionIds: string[], agentId?: string) =>
    request<{ success: boolean; deleted_count: number }>(
      "/chats/batch-delete",
      {
        method: "POST",
        body: JSON.stringify(sessionIds),
        headers: agentId ? { "X-Agent-Id": agentId } : undefined,
      },
    ),
};
