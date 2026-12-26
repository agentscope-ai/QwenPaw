import { hasChatIdentity } from "../domain/chatIdentity";
import { chatApi } from "../../../api/modules/chat";
import type { ChatSpec } from "../../../api/types/chat";
import { ApiError } from "../../../api/request";
import { createClientMessageId } from "../../../utils/clientMessageId";
import {
  conversationActivity,
  type createActivityGate,
  type ConversationScope,
} from "../../conversation-host/activityGate";

export type CreationSnapshot =
  | { outcome: "idle" | "creating" }
  | { outcome: "confirmed"; chat: ChatSpec }
  | { outcome: "unknown" | "rejected"; error: unknown };

/** Allocate metadata only; this controller never dispatches an execution. */
export function createConversationDraft(
  agentId: string,
  create = chatApi.createChat,
  gate: ReturnType<typeof createActivityGate> = conversationActivity,
) {
  let snapshot: CreationSnapshot = { outcome: "idle" };
  let pending: Promise<ChatSpec> | undefined;
  const controller = new AbortController();
  const { signal } = controller;
  const listeners = new Set<() => void>();
  const publish = (next: CreationSnapshot) => {
    if (!signal.aborted) {
      snapshot = next;
      listeners.forEach((listener) => listener());
    }
  };
  async function createOnce(name: string): Promise<ChatSpec> {
    const lease = gate.begin({ agentId, chatId: "" }, "create");
    if (!lease)
      throw new DOMException("Conversation version is switching", "AbortError");
    try {
      publish({ outcome: "creating" });
      signal.throwIfAborted();
      const placeholder = name.slice(0, 10) || "Media Message";
      const chat = await create(
        {
          session_id: createClientMessageId(),
          user_id: "default",
          channel: "console",
          name: placeholder,
          meta: { console_placeholder_name: placeholder },
        },
        { agentId, signal },
      );
      if (!hasChatIdentity(chat))
        throw new Error("Chat creation returned no identity");
      signal.throwIfAborted();
      publish({ outcome: "confirmed", chat });
      return chat;
    } catch (error) {
      const rejected =
        error instanceof ApiError &&
        error.status >= 400 &&
        error.status < 500 &&
        error.status !== 408;
      publish({ outcome: rejected ? "rejected" : "unknown", error });
      throw error;
    } finally {
      lease.release();
    }
  }

  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    ensure(name: string): Promise<ChatSpec> {
      if (signal.aborted)
        return Promise.reject(
          new DOMException("Composer disposed", "AbortError"),
        );
      if (snapshot.outcome === "confirmed")
        return Promise.resolve(snapshot.chat);
      if (pending) return pending;
      if (snapshot.outcome === "unknown") return Promise.reject(snapshot.error);
      // Both gate.begin and publish can synchronously notify another caller.
      // Share the promise before either notification without delaying the POST.
      let start!: (task: Promise<ChatSpec>) => void;
      pending = new Promise<ChatSpec>((resolve) => {
        start = resolve;
      }).finally(() => {
        pending = undefined;
      });
      start(createOnce(name));
      return pending;
    },
    dispose() {
      controller.abort();
      listeners.clear();
    },
  };
}

/** Fork creation has no idempotency key; an uncertain POST must not be repeated. */
export function createConversationFork(
  scope: ConversationScope,
  api = chatApi,
  gate: ReturnType<typeof createActivityGate> = conversationActivity,
) {
  const owner = Object.freeze({ ...scope });
  const outcomes = new Map<string, { chat: ChatSpec } | { error: Error }>();
  let pending = false;
  const lifetime = new AbortController();
  const assertCurrent = () => {
    lifetime.signal.throwIfAborted();
  };
  async function check(turnId: string, trigger?: AbortSignal) {
    assertCurrent();
    trigger?.throwIfAborted();
    const previous = outcomes.get(turnId);
    if (previous && "error" in previous) throw previous.error;
    const read = new AbortController();
    const abort = () => read.abort();
    lifetime.signal.addEventListener("abort", abort, { once: true });
    trigger?.addEventListener("abort", abort, { once: true });
    try {
      const capability = await api.forkCapability(
        owner.chatId,
        turnId,
        owner.agentId,
        read.signal,
      );
      read.signal.throwIfAborted();
      if (capability.can_fork !== true)
        throw new Error(capability.reason || "This reply cannot be forked");
    } finally {
      lifetime.signal.removeEventListener("abort", abort);
      trigger?.removeEventListener("abort", abort);
    }
  }
  return {
    check,
    async create(turnId: string): Promise<ChatSpec> {
      assertCurrent();
      const previous = outcomes.get(turnId);
      if (previous) {
        if ("error" in previous) throw previous.error;
        return previous.chat;
      }
      if (pending) throw new Error("A fork is already being created");
      pending = true;
      let lease: ReturnType<typeof gate.begin> = null;
      try {
        lease = gate.begin(owner, "create");
        if (!lease)
          throw new DOMException("Conversation is busy", "AbortError");
        await check(turnId);
        assertCurrent();
        let chat: ChatSpec;
        try {
          chat = await api.forkChat(owner.chatId, turnId, owner.agentId);
          if (!hasChatIdentity(chat) || chat.id === owner.chatId)
            throw new Error("Fork returned no identity");
        } catch (cause) {
          // Even a server error may follow a persisted child conversation.
          const error = Object.assign(
            new Error(
              "The fork result is unconfirmed; check the conversation list before retrying.",
            ),
            { cause, code: "fork_result_unknown" },
          );
          outcomes.set(turnId, { error });
          throw error;
        }
        outcomes.set(turnId, { chat });
        assertCurrent();
        return chat;
      } finally {
        pending = false;
        lease?.release();
      }
    },
    dispose() {
      lifetime.abort();
    },
  };
}
