import type { InboxTrace } from "../../../api/modules/console";
import type { ExecutionTiming } from "./timing";
import type { Message } from "../../../api/types/chat";
import { stripScrollHeadlines } from "../../../pages/Chat/headlineFilter";
import {
  executionSourceKey,
  type ExecutionRecord,
  type InboxExecutionRef,
} from "./executionRecord";

export interface InboxExecutionRecord extends ExecutionRecord {
  scope: Readonly<InboxExecutionRef>;
}

const object = (value: unknown): Record<string, unknown> | undefined =>
  value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;

// Session deltas retain AgentScope DataBlocks before chat history conversion.
function traceBlock(raw: unknown): Record<string, unknown> | undefined {
  const block = object(raw);
  if (block?.type !== "data") return block;
  const source = object(block.source);
  if (
    !source ||
    typeof source.media_type !== "string" ||
    !source.media_type.includes("/") ||
    !(
      (source.type === "url" && typeof source.url === "string") ||
      (source.type === "base64" && typeof source.data === "string")
    )
  )
    return block;
  const family = source.media_type.split("/", 1)[0];
  const type = ["image", "audio", "video"].includes(family) ? family : "file";
  return { ...block, type };
}

function resultStatus(block: Record<string, unknown>, traceStatus: string) {
  if (block.is_error === true || block.state === "failed") return "failed";
  // A partial tool result can outlive the run that produced it.
  if (block.state === "running")
    return traceStatus === "running" ? "in_progress" : undefined;
  return "completed";
}

export function assertInboxTraceIdentity(
  scope: Pick<InboxExecutionRef, "agentId" | "runId">,
  trace: InboxTrace,
) {
  // Heartbeats carry an owner; scheduled job traces can omit it.
  const owner = trace.meta?.agent_id;
  if (
    scope.runId !== trace.run_id ||
    (owner != null && owner !== scope.agentId)
  )
    throw new Error("执行轨迹身份不一致");
}

/** A projection of append-ordered trace events, never canonical chat history. */
export function projectInboxTrace(
  scope: InboxExecutionRef,
  trace: InboxTrace,
): InboxExecutionRecord[] {
  assertInboxTraceIdentity(scope, trace);
  if (
    !Array.isArray(trace.events) ||
    typeof trace.status !== "string" ||
    (trace.error != null && typeof trace.error !== "string")
  )
    throw new Error("Invalid inbox trace");
  const target = Object.freeze({ ...scope });
  const records: InboxExecutionRecord[] = [];
  let userEventIndex: number | undefined;
  trace.events.forEach(({ event }, eventIndex) => {
    if (!object(event)) throw new Error("Invalid inbox trace event");
    const role = typeof event.role === "string" ? event.role : "event";
    if (role === "user" && object(event.metadata)?.input_kind !== "steer")
      userEventIndex = eventIndex;
    const eventType = String(event.type).toLowerCase();
    if (eventType === "response_completed" || eventType === "hint") return;
    const blocks =
      Array.isArray(event.content) && event.content.length
        ? event.content
        : event.content !== undefined && !Array.isArray(event.content)
        ? [event.content]
        : [undefined];
    // A session delta stores one message per event. Keep user text and media
    // together for the shared attachment tray, never across event boundaries.
    let userContent: unknown[] | undefined;
    blocks.forEach((value, blockIndex) => {
      const block = traceBlock(value);
      const raw = block ?? value;
      const kind = block?.type;
      if (typeof kind === "string" && kind.toLowerCase() === "hint") return;
      let message: Message = {
        ...event,
        role,
        content: raw === undefined ? [{ type: "data", data: event }] : [raw],
      };
      if (typeof raw === "string" || kind === "text") {
        const text = typeof raw === "string" ? raw : block?.text;
        if (typeof text === "string") {
          const content =
            role === "assistant" ? stripScrollHeadlines(text) : text;
          if (!content.trim()) return;
          message = {
            ...message,
            type: "message",
            content: [{ type: "text", text: content }],
          };
        }
      } else if (kind === "thinking" && typeof block?.thinking === "string") {
        message = {
          ...message,
          type: "reasoning",
          content: [{ type: "text", text: block.thinking }],
        };
      } else if (
        block &&
        ["tool_use", "tool_call", "tool_result"].includes(String(kind))
      ) {
        const result = kind === "tool_result";
        const rawId =
          block.tool_use_id ?? block.call_id ?? block.id ?? event.tool_call_id;
        const callId = typeof rawId === "string" && rawId ? rawId : undefined;
        message = {
          ...message,
          role: result ? "tool" : "assistant",
          type: result ? "function_call_output" : "function_call",
          name: block.name,
          status:
            event.status ??
            (result ? resultStatus(block, trace.status) : undefined),
          content: [
            {
              type: "data",
              data: {
                ...block,
                ...(callId ? { call_id: callId } : {}),
                ...(result
                  ? {
                      output: block.output ?? block.content,
                      state: block.is_error === true ? "error" : block.state,
                    }
                  : {
                      arguments:
                        block.raw_input ?? block.input ?? block.arguments,
                    }),
              },
            },
          ],
        };
      } else if (
        !block ||
        !["image", "audio", "video", "file", "data"].includes(String(kind))
      ) {
        message = {
          ...message,
          type: String(kind ?? event.type ?? "trace_event"),
          content: [{ type: "data", data: raw ?? event }],
        };
      }
      if (
        message.role === "user" &&
        (message.type === undefined || message.type === "message") &&
        Array.isArray(message.content) &&
        (typeof raw === "string" ||
          ["text", "image", "audio", "video", "file"].includes(String(kind)))
      ) {
        if (userContent) {
          userContent.push(...message.content);
          return;
        }
        userContent = message.content;
      } else {
        userContent = undefined;
      }
      records.push({
        scope: target,
        userEventIndex,
        key: JSON.stringify([
          executionSourceKey(target),
          eventIndex,
          blockIndex,
        ]),
        message,
      });
    });
  });
  return records;
}

// The trace store writes Unix seconds at creation and finalization.
// Individual event timestamps do not establish tool or turn boundaries.
export function inboxTraceTiming(
  trace: InboxTrace,
): ExecutionTiming | undefined {
  const { created_at: start, completed_at: end } = trace;
  if (
    trace.status === "running" ||
    end == null ||
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    start < 0 ||
    end < start
  )
    return;
  const durationMs = Math.round((end - start) * 1000);
  return Number.isSafeInteger(durationMs)
    ? { durationMs, source: "server" }
    : undefined;
}
