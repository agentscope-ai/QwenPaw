/**
 * Ordinary fetches retain byte batching and their idle flush. A known
 * materialized reconnect instead folds runtime events with the SDK builder
 * and publishes one response at replay_end. Partial replay must not replace
 * the answer already on screen. Control events pass through immediately;
 * live events after the boundary retain their original order.
 */
import AgentScopeRuntimeResponseBuilder from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Builder";
import { AgentScopeRuntimeRunStatus } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/types";

/** Exact SSE event emitted by the backend at the end of a replay. */
const REPLAY_END_EVENT = 'data: {"type": "replay_end"}';

const DEFAULT_IDLE_FLUSH_MS = 300;

/** Unique sentinel for the idle-timeout race. */
const IDLE_TIMEOUT = Symbol("idle-timeout");

const isMarker = (event: string): boolean => event.trim() === REPLAY_END_EVENT;

function isReconnectRequired(event: string): boolean {
  if (!event.includes("reconnect_required")) return false;
  const data = event.trim().replace(/^data:\s*/, "");
  try {
    return JSON.parse(data)?.type === "reconnect_required";
  } catch {
    return false;
  }
}

/** Split buffered text into complete SSE events and the partial tail. */
function splitEvents(buf: string): { events: string[]; rest: string } {
  const parts = buf.split(/\r?\n\r?\n/);
  const rest = parts.pop() ?? "";
  return { events: parts.filter((e) => e.length > 0), rest };
}

export function wrapReplayFastForward(
  response: Response,
  idleFlushMs: number | "materialized" = DEFAULT_IDLE_FLUSH_MS,
  onReconnectRequired?: () => void,
): Response {
  const body = response.body;
  if (!response.ok || !body) return response;

  const reader = body.getReader();
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  /** Decoded text still missing its `\n\n` event terminator. */
  let textBuf = "";
  /** Complete replayed events awaiting the single fast-forward flush. */
  let replayEvents: string[] = [];
  let buffering = true;
  let reconnectNotified = false;
  let cancelled = false;
  const materialized = idleFlushMs === "materialized";
  let sawPrefix = false;
  let sawRuntime = false;
  // A fresh builder folds only this replay, never the old SDK display. Joining
  // SSE frames into one byte chunk still lets the SDK publish partial output.
  let builder = materialized
    ? new AgentScopeRuntimeResponseBuilder({
        id: "",
        status: AgentScopeRuntimeRunStatus.Created,
        created_at: 0,
      })
    : undefined;

  const observeEvents = (events: string[]) => {
    if (
      !reconnectNotified &&
      events.some((event) => isReconnectRequired(event))
    ) {
      reconnectNotified = true;
      onReconnectRequired?.();
    }
  };

  const encodeEvents = (events: string[]): Uint8Array =>
    encoder.encode(events.map((e) => `${e}\n\n`).join(""));

  const stream = new ReadableStream<Uint8Array>({
    async start(controller) {
      const acceptMaterialized = (event: string) => {
        if (!buffering) {
          observeEvents([event]);
          if (!isMarker(event)) controller.enqueue(encodeEvents([event]));
          return;
        }
        const payload = JSON.parse(event.trim().replace(/^data:\s*/, ""));
        // The console reports a failed durable-prefix read as an error SSE
        // envelope. It is not a complete failed response or a control event.
        if (!payload.object && !payload.type && "error" in payload) {
          throw new Error(String(payload.error));
        }
        if (payload.type === "replay_end") {
          buffering = false;
          if (sawRuntime) {
            controller.enqueue(
              encodeEvents([`data: ${JSON.stringify(builder!.data)}`]),
            );
          }
          builder = undefined;
          return;
        }
        sawPrefix = true;
        if (
          ["response", "message", "content"].includes(payload.object) &&
          payload.type !== "heartbeat"
        ) {
          builder!.handle(payload);
          sawRuntime = true;
        } else {
          // Usage/notices must retain their order, and resync must run even
          // when an overflowing stream cannot supply a replay_end marker.
          observeEvents([event]);
          controller.enqueue(encodeEvents([event]));
        }
      };
      const flushReplay = () => {
        buffering = false;
        const out = replayEvents.filter((e) => !isMarker(e));
        replayEvents = [];
        if (out.length > 0) controller.enqueue(encodeEvents(out));
      };

      // Held across loop iterations so an idle-timeout never leaves a
      // dangling read() racing a second concurrent read() call.
      let pendingRead: Promise<ReadableStreamReadResult<Uint8Array>> | null =
        null;

      try {
        for (;;) {
          const readPromise: Promise<ReadableStreamReadResult<Uint8Array>> =
            pendingRead ?? reader.read();
          pendingRead = readPromise;

          let result: ReadableStreamReadResult<Uint8Array>;
          if (buffering && typeof idleFlushMs === "number") {
            let timer: ReturnType<typeof setTimeout> | undefined;
            const timeout = new Promise<typeof IDLE_TIMEOUT>((resolve) => {
              timer = setTimeout(() => resolve(IDLE_TIMEOUT), idleFlushMs);
            });
            const winner = await Promise.race([readPromise, timeout]);
            clearTimeout(timer);
            if (winner === IDLE_TIMEOUT) {
              // No marker within the window (old backend or the replay
              // already reached the live edge): degrade to passthrough.
              flushReplay();
              continue;
            }
            result = winner;
          } else {
            result = await readPromise;
          }
          pendingRead = null;
          if (cancelled) return;

          if (result.done) {
            // Emit everything still held: buffered replay events, any
            // complete events in the tail, and the partial tail as-is.
            textBuf += decoder.decode();
            const { events, rest } = splitEvents(textBuf);
            if (materialized) {
              events.forEach(acceptMaterialized);
              if (buffering && (sawPrefix || rest.trim())) {
                throw new Error("Materialized replay ended before replay_end");
              }
              if (rest) controller.enqueue(encoder.encode(rest));
              break;
            }
            observeEvents(events);
            const out = [...replayEvents, ...events].filter(
              (e) => !isMarker(e),
            );
            replayEvents = [];
            const payload = out.map((e) => `${e}\n\n`).join("") + rest;
            if (payload) controller.enqueue(encoder.encode(payload));
            break;
          }

          textBuf += decoder.decode(result.value, { stream: true });
          const { events, rest } = splitEvents(textBuf);
          textBuf = rest;
          if (materialized) {
            events.forEach(acceptMaterialized);
            continue;
          }
          observeEvents(events);

          if (buffering) {
            let sawMarker = false;
            for (const event of events) {
              if (isMarker(event)) sawMarker = true;
              else replayEvents.push(event);
            }
            if (sawMarker) flushReplay();
          } else {
            const out = events.filter((e) => !isMarker(e));
            if (out.length > 0) controller.enqueue(encodeEvents(out));
          }
        }
        controller.close();
      } catch (err) {
        if (!cancelled) controller.error(err);
      } finally {
        builder = undefined;
        await reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }
    },
    cancel(reason) {
      cancelled = true;
      return reader.cancel(reason);
    },
  });

  return new Response(stream, {
    status: response.status,
    statusText: response.statusText,
    headers: response.headers,
  });
}
