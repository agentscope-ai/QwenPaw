import ReactDOM from "react-dom";
import type {
  IAgentScopeRuntimeWebUIRef,
  IAgentScopeRuntimeWebUIMessage,
} from "@agentscope-ai/chat";
import { useTurnUsageStore } from "./turnUsageStore";
import type { TurnUsageToken } from "./turnUsageStore";

import {
  readUsageNumber as readNumber,
  readTurnUsageFromResponseCardData,
  parseTurnUsageSsePayload,
  type ContextUsage,
  type TurnUsageSnapshot,
} from "../../utils/turnUsageSnapshot";
export {
  TURN_USAGE_META_KEY,
  extractTurnUsageFromBackendMetadata,
  extractTurnUsageFromOutputMessages,
  readTurnUsageFromResponseCardData,
  type TurnUsage,
  type ContextUsage,
  type TurnUsageSnapshot,
} from "../../utils/turnUsageSnapshot";

function getResponseCardData(
  cards: IAgentScopeRuntimeWebUIMessage["cards"],
): Record<string, unknown> | null {
  const card = (
    cards as
      | Array<{ code?: string; data?: Record<string, unknown> }>
      | undefined
  )?.find((c) => c?.code === "AgentScopeRuntimeResponseCard");
  return card?.data ?? null;
}

/** Latest turn usage snapshot from assistant response cards (newest first). */
export function extractLatestSnapshotFromCards(
  messages: IAgentScopeRuntimeWebUIMessage[],
): TurnUsageSnapshot | null {
  const assistants = messages.filter((m) => m.role === "assistant");
  for (let i = assistants.length - 1; i >= 0; i--) {
    const data = getResponseCardData(assistants[i].cards);
    if (!data) continue;
    const snap = readTurnUsageFromResponseCardData(data);
    if (snap) return snap;
  }
  return null;
}

function findPatchTargetAssistant(
  messages: IAgentScopeRuntimeWebUIMessage[],
): IAgentScopeRuntimeWebUIMessage | undefined {
  const assistants = messages.filter((m) => m.role === "assistant");
  if (!assistants.length) return undefined;
  // Prefer the latest assistant card that still lacks usage (current turn).
  for (let i = assistants.length - 1; i >= 0; i--) {
    const data = getResponseCardData(assistants[i].cards);
    if (!data) continue;
    const snap = readTurnUsageFromResponseCardData(data);
    if (!snap || !snap.context_usage) {
      return assistants[i];
    }
  }
  for (let i = assistants.length - 1; i >= 0; i--) {
    if (getResponseCardData(assistants[i].cards)) {
      return assistants[i];
    }
  }
  return undefined;
}

export function patchLastResponseCardUsage(
  chatRef: React.RefObject<IAgentScopeRuntimeWebUIRef | null>,
  snapshot: TurnUsageSnapshot,
): boolean {
  const messagesApi = chatRef.current?.messages;
  if (!messagesApi) return false;

  const lastAssistantMsg = findPatchTargetAssistant(
    messagesApi.getMessages() ?? [],
  );
  if (!lastAssistantMsg) return false;

  const data = getResponseCardData(lastAssistantMsg.cards);
  if (!data) return false;

  const prev = readTurnUsageFromResponseCardData(data);
  if (
    prev &&
    readNumber(prev.usage, "total_tokens") ===
      readNumber(snapshot.usage, "total_tokens") &&
    readNumber(prev.usage, "cache_read_tokens") ===
      readNumber(snapshot.usage, "cache_read_tokens") &&
    readNumber(prev.usage, "cache_eligible_input_tokens") ===
      readNumber(snapshot.usage, "cache_eligible_input_tokens") &&
    readNumber(prev.usage, "session_cache_read_tokens") ===
      readNumber(snapshot.usage, "session_cache_read_tokens") &&
    readNumber(prev.usage, "session_cache_eligible_input_tokens") ===
      readNumber(snapshot.usage, "session_cache_eligible_input_tokens") &&
    readNumber(prev.context_usage, "estimated_tokens") ===
      readNumber(snapshot.context_usage, "estimated_tokens")
  ) {
    return true;
  }

  const updatedMsg = JSON.parse(
    JSON.stringify(lastAssistantMsg),
  ) as IAgentScopeRuntimeWebUIMessage;
  const updatedData = getResponseCardData(updatedMsg.cards);
  if (!updatedData) return false;
  if (snapshot.usage) updatedData.usage = snapshot.usage;
  if (snapshot.context_usage) {
    updatedData.context_usage = snapshot.context_usage;
  }
  ReactDOM.flushSync(() => {
    messagesApi.updateMessage(updatedMsg);
  });
  return true;
}

const PATCH_RETRY_MS = 50;
const PATCH_MAX_ATTEMPTS = 40;

export function schedulePatchLastResponseCardUsage(
  chatRef: React.RefObject<IAgentScopeRuntimeWebUIRef | null>,
  snapshot: TurnUsageSnapshot,
  turn?: TurnUsageToken,
): void {
  const isCurrentTurn = () =>
    !turn || useTurnUsageStore.getState().isTurnActive(turn);
  const tryPatch = () =>
    isCurrentTurn() && patchLastResponseCardUsage(chatRef, snapshot);
  if (!isCurrentTurn()) return;
  if (tryPatch()) return;
  let attempt = 0;
  const retry = () => {
    if (!isCurrentTurn()) return;
    if (tryPatch() || attempt >= PATCH_MAX_ATTEMPTS) return;
    attempt += 1;
    window.setTimeout(retry, PATCH_RETRY_MS);
  };
  window.setTimeout(retry, 0);
}

/** Re-calculate context ring denominator after model switch. */
export function patchContextMaxInputLength(
  chatRef: React.RefObject<IAgentScopeRuntimeWebUIRef | null>,
  newMaxInputLength: number,
): void {
  const messagesApi = chatRef.current?.messages;
  if (!messagesApi || newMaxInputLength <= 0) return;

  const allMessages = messagesApi.getMessages() ?? [];
  for (let i = allMessages.length - 1; i >= 0; i--) {
    const msg = allMessages[i];
    if (msg.role !== "assistant") continue;
    const data = getResponseCardData(msg.cards);
    if (!data) continue;
    const snap = readTurnUsageFromResponseCardData(data);
    if (!snap?.context_usage) continue;

    const estimatedTokens = readNumber(snap.context_usage, "estimated_tokens");
    if (
      readNumber(snap.context_usage, "max_input_length") === newMaxInputLength
    ) {
      return;
    }

    const newRatio = Math.min((estimatedTokens / newMaxInputLength) * 100, 100);
    const updatedMsg = JSON.parse(
      JSON.stringify(msg),
    ) as IAgentScopeRuntimeWebUIMessage;
    const updatedData = getResponseCardData(updatedMsg.cards);
    if (!updatedData) return;
    const updatedContext: ContextUsage = {
      estimated_tokens: estimatedTokens,
      max_input_length: newMaxInputLength,
      context_usage_ratio: newRatio,
    };
    updatedData.context_usage = updatedContext;
    ReactDOM.flushSync(() => {
      messagesApi.updateMessage(updatedMsg);
    });
    useTurnUsageStore.getState().setSnapshot({
      usage: snap.usage,
      context_usage: updatedContext,
    });
    return;
  }

  const storeSnap = useTurnUsageStore.getState().snapshot;
  if (
    storeSnap?.context_usage &&
    readNumber(storeSnap.context_usage, "max_input_length") !==
      newMaxInputLength
  ) {
    const estimatedTokens = readNumber(
      storeSnap.context_usage,
      "estimated_tokens",
    );
    const newRatio = Math.min((estimatedTokens / newMaxInputLength) * 100, 100);
    useTurnUsageStore.getState().setSnapshot({
      usage: storeSnap.usage,
      context_usage: {
        estimated_tokens: estimatedTokens,
        max_input_length: newMaxInputLength,
        context_usage_ratio: newRatio,
      },
    });
  }
}

function parseSseDataLines(buffer: string): {
  events: string[];
  rest: string;
} {
  const events: string[] = [];
  let rest = buffer;
  for (;;) {
    const sep = rest.indexOf("\n\n");
    if (sep < 0) break;
    const block = rest.slice(0, sep);
    rest = rest.slice(sep + 2);
    for (const line of block.split("\n")) {
      if (line.startsWith("data: ")) {
        events.push(line.slice(6));
      }
    }
  }
  return { events, rest };
}

function snapshotFromSsePayload(raw: string): TurnUsageSnapshot | null {
  // Fast path: skip the (second) JSON.parse for the vast majority of SSE
  // events — only `type: "turn_usage"` payloads are relevant here.
  if (!raw.includes("turn_usage")) return null;
  try {
    return parseTurnUsageSsePayload(JSON.parse(raw) as Record<string, unknown>);
  } catch {
    return null;
  }
}

function isSuccessfulResponseTerminal(raw: string): boolean {
  try {
    const payload = JSON.parse(raw) as Record<string, unknown>;
    return (
      payload.object === "response" &&
      payload.status === "completed" &&
      !payload.error
    );
  } catch {
    return false;
  }
}

/**
 * Observe usage during streaming and patch the final response card on close.
 *
 * Trailing `turn_usage` SSE arrives after Completed response. The chat SDK
 * stops reading at that terminal, so drain successful streams through EOF
 * before patching usage and notifying that completion metadata is ready.
 */
export function wrapChatResponseUsageStream(
  response: Response,
  chatRef: React.RefObject<IAgentScopeRuntimeWebUIRef | null>,
  turn?: TurnUsageToken,
  onSuccessfulCompletion?: () => void,
): Response {
  if (!response.body) return response;

  const decoder = new TextDecoder();
  let buffer = "";
  let pendingUsage: TurnUsageSnapshot | null = null;
  let completedSuccessfully = false;
  const previousUsage = useTurnUsageStore.getState().snapshot?.usage;
  const displaySnapshot = (snap: TurnUsageSnapshot): TurnUsageSnapshot =>
    !snap.usage && snap.context_usage && previousUsage
      ? { ...snap, usage: previousUsage }
      : snap;

  function publishLive(snap: TurnUsageSnapshot) {
    const usage = snap.usage;
    if (
      usage?.cache_observed !== undefined &&
      usage.session_cache_observed === undefined
    ) {
      const read =
        (previousUsage?.session_cache_read_tokens ?? 0) +
        (usage.cache_read_tokens ?? 0);
      const input =
        (previousUsage?.session_cache_eligible_input_tokens ?? 0) +
        (usage.cache_eligible_input_tokens ?? 0);
      snap = {
        ...snap,
        usage: {
          ...usage,
          session_cache_read_tokens: read,
          session_cache_eligible_input_tokens: input,
          session_cache_observed: !!(
            previousUsage?.session_cache_observed || usage.cache_observed
          ),
          session_cache_hit_rate: input > 0 ? (read / input) * 100 : null,
        },
      };
    }
    pendingUsage = snap;
    const store = useTurnUsageStore.getState();
    if (turn) store.setSnapshotForTurn(displaySnapshot(snap), turn);
    else store.setSnapshot(displaySnapshot(snap));
  }

  const transformed = response.body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        controller.enqueue(chunk);
        buffer += decoder.decode(chunk, { stream: true });
        const parsed = parseSseDataLines(buffer);
        buffer = parsed.rest;
        for (const raw of parsed.events) {
          completedSuccessfully ||= isSuccessfulResponseTerminal(raw);
          const snap = snapshotFromSsePayload(raw);
          if (snap) publishLive(snap);
        }
      },
      flush() {
        buffer += decoder.decode();
        const parsed = parseSseDataLines(`${buffer}\n\n`);
        for (const raw of parsed.events) {
          completedSuccessfully ||= isSuccessfulResponseTerminal(raw);
          const snap = snapshotFromSsePayload(raw);
          if (snap) pendingUsage = snap;
        }
        if (pendingUsage) {
          let accepted = true;
          if (turn) {
            accepted = useTurnUsageStore
              .getState()
              .setSnapshotForTurn(displaySnapshot(pendingUsage), turn);
          } else {
            useTurnUsageStore
              .getState()
              .setSnapshot(displaySnapshot(pendingUsage));
          }
          if (accepted) {
            schedulePatchLastResponseCardUsage(chatRef, pendingUsage, turn);
          }
        }
        if (completedSuccessfully) onSuccessfulCompletion?.();
      },
    }),
  );

  const reader = transformed.getReader();
  let cancelled = false;
  const body = new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const result = await reader.read();
        if (cancelled) return;
        if (result.done) {
          controller.close();
          reader.releaseLock();
        } else {
          controller.enqueue(result.value);
        }
      } catch (error) {
        if (!cancelled) {
          controller.error(error);
          reader.releaseLock();
        }
      }
    },
    async cancel(reason) {
      cancelled = true;
      try {
        if (completedSuccessfully) {
          // The SDK cancels at the terminal before the backend persists
          // completion metadata. Keep observing until the source closes.
          while (!(await reader.read()).done) {
            // The upstream transform consumes usage and notifies on EOF.
          }
        } else {
          await reader.cancel(reason);
        }
      } finally {
        reader.releaseLock();
      }
    },
  });

  return new Response(body, {
    status: response.status,
    statusText: response.statusText,
    headers: response.headers,
  });
}
