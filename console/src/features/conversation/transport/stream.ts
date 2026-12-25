export type ConversationStreamEvent = Record<string, unknown>;

/** Cancel locally without waiting for the underlying source to acknowledge.
 * Cleanup failures must not mask the request outcome or block navigation.
 */
export function discardResponseBody(response: Response) {
  void response.body?.cancel().catch(() => {});
}

/** Sequence numbers are only meaningful within one named response. */
export function repeatedSequence(
  seen: Set<string>,
  responseId: string | undefined,
  event: ConversationStreamEvent,
) {
  const sequence = event.sequence_number;
  if (!responseId || !Number.isInteger(sequence) || Number(sequence) <= 0)
    return false;
  const key = JSON.stringify([responseId, sequence]);
  if (seen.has(key)) return true;
  seen.add(key);
  return false;
}

/** Decode the existing SSE wire protocol without SDK builders or auto-retry. */
export async function consumeConversationStream(
  response: Response,
  signal: AbortSignal,
  onEvent: (event: ConversationStreamEvent) => void,
  onOpen?: () => void,
): Promise<"terminal" | "disconnected"> {
  if (signal.aborted) {
    discardResponseBody(response);
    signal.throwIfAborted();
  }
  if (!response.body) return "disconnected";
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let data: string[] = [];
  let terminal = false;
  const headers = new Set<string>();
  let reconnectRequired = false;
  const abort = () => {
    void reader.cancel().catch(() => {});
  };
  signal.addEventListener("abort", abort, { once: true });

  const line = (value: string) => {
    if (value === "") {
      if (!data.length) return;
      const json = data.join("\n");
      data = [];
      if (json === "[DONE]") return;
      const event: unknown = JSON.parse(json);
      if (!event || typeof event !== "object" || Array.isArray(event))
        throw new Error("Invalid conversation event");
      const payload = event as ConversationStreamEvent;
      if (
        payload.object === "response" &&
        typeof payload.id === "string" &&
        repeatedSequence(headers, payload.id, payload)
      )
        return;
      onEvent(payload);
      // A single network chunk may contain several frames for the old page.
      signal.throwIfAborted();
      if (!payload.object && payload.error !== undefined) {
        throw new Error(
          typeof payload.error === "string"
            ? payload.error
            : JSON.stringify(payload.error),
        );
      }
      if (payload.type === "reconnect_required") reconnectRequired = true;
      if (payload.object === "response" && typeof payload.status === "string")
        terminal = ["completed", "failed", "canceled", "cancelled"].includes(
          payload.status,
        );
      return;
    }
    if (value.startsWith("data:")) data.push(value.slice(5).replace(/^ /, ""));
  };

  const flushLines = (final: boolean) => {
    let start = 0;
    for (let index = 0; index < buffer.length; index++) {
      const char = buffer[index];
      if (char !== "\r" && char !== "\n") continue;
      if (char === "\r" && index === buffer.length - 1 && !final) break;
      line(buffer.slice(start, index));
      if (char === "\r" && buffer[index + 1] === "\n") index++;
      start = index + 1;
    }
    buffer = buffer.slice(start);
  };

  try {
    onOpen?.();
    for (;;) {
      const { done, value } = await reader.read();
      signal.throwIfAborted();
      if (done) {
        buffer += decoder.decode();
        flushLines(true);
        // An unterminated SSE frame is not evidence of a completed execution.
        return terminal && !reconnectRequired ? "terminal" : "disconnected";
      }
      buffer += decoder.decode(value, { stream: true });
      flushLines(false);
    }
  } finally {
    signal.removeEventListener("abort", abort);
    if (!signal.aborted) abort();
    reader.releaseLock();
  }
}
