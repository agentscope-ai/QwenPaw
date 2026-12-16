import type { SteerReceipt } from "../../pages/Chat/steerTimeline";
export type ChatStatus = "idle" | "running";
export type ChatSource = "chat" | "cron" | "subagent";
export type ChatGroupKind = "default" | "cron" | "subagents" | "custom";

export interface ChatGroup {
  id: string;
  name: string;
  order: number;
  kind: ChatGroupKind;
  source?: ChatSource | null;
  pinned: boolean;
}

export interface ChatSpec {
  id: string; // Chat UUID identifier
  session_id: string; // Session identifier (channel:user_id format)
  user_id: string; // User identifier
  channel: string; // Channel name, default: "default"
  name?: string; // Chat display name
  created_at: string | null; // Chat creation timestamp (ISO 8601)
  updated_at: string | null; // Chat last update timestamp (ISO 8601)
  last_finished_at?: string | null; // Most recent task completion timestamp
  meta?: Record<string, unknown>; // Additional metadata
  status?: ChatStatus; // Conversation status: idle or running
  pinned?: boolean; // Whether the chat is pinned to the top
  archived_at?: string | null; // When the chat was archived (ISO 8601), null = active
  archived?: boolean; // Computed: whether the chat is archived
  source?: ChatSource;
  group_id?: string | null;
  parent_session_id?: string | null;
  root_session_id?: string | null;
  parent_chat_id?: string | null;
  fork_turn_id?: string | null;
  fork_turn_seq?: number | null;
}

export function isRealtimeVoiceChat(chat: Pick<ChatSpec, "meta">): boolean {
  const voice = chat.meta?.realtime_voice;
  return typeof voice === "object" && voice !== null && !Array.isArray(voice);
}

export interface Message {
  role: string;
  content: unknown;
  metadata?: unknown;
  [key: string]: unknown;
}

export interface TranscriptPosition {
  turn_id: string;
  turn_seq: number;
  ordinal: number;
}

export interface HistorySteer {
  active_turn_id: string | null;
  needs_sync: boolean;
  receipts_by_turn: Record<string, SteerReceipt[]>;
}

export interface ChatHistory extends Partial<ChatSpec> {
  steer_scope?: string | null;
  steer?: HistorySteer | null;
  turn_fork_capabilities?: Record<string, boolean>;
  messages: Message[];
  status?: ChatStatus; // Conversation status: idle or running
  history?: ChatHistoryMetadata | null;
  context_state?: ChatContextState | null;
}

export interface ChatContextState {
  generation: number;
  usage?: {
    usage?: Record<string, unknown> | null;
    context_usage?: Record<string, unknown> | null;
  } | null;
}

export interface ChatHistoryMetadata {
  migration_pending?: boolean;
  has_more: boolean;
  next_before?: string | null;
  snapshot?: string | null;
}

export interface ChatMessagePage extends ChatHistoryMetadata {
  steer_scope?: string | null;
  steer?: HistorySteer | null;
  turn_fork_capabilities?: Record<string, boolean>;
  messages: Message[];
}

export interface ChatUserMessage {
  client_message_id?: string | null;
  message_id: string;
  preview: string;
  created_at: string;
  anchor: string;
}

export interface ChatUserMessagePage extends ChatHistoryMetadata {
  items: ChatUserMessage[];
  total?: number;
}

export interface ChatResolution {
  agent_id: string;
  chat: ChatSpec;
}

export interface ChatUpdateRequest {
  name?: string;
  pinned?: boolean;
  group_id?: string;
}

export interface ChatDeleteResponse {
  success: boolean;
  chat_id: string;
}

export interface BatchArchiveResult {
  succeeded: string[];
  failed: Array<{
    chat_id: string;
    reason: "not_found" | "in_progress";
    message: string;
  }>;
}

// Legacy Session type alias for backward compatibility
export type Session = ChatSpec;
