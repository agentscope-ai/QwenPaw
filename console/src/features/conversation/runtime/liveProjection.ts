import { messageTimestamp } from "../domain/messageTime";
import {
  normalizeTurnStatus,
  type ExecutionStatus,
} from "../domain/turnOutcomes";
import {
  responseDuration,
  turnTimingKey,
  type ExecutionTiming,
} from "../domain/timing";
import {
  getTranscriptPosition,
  getTranscriptTurnId,
} from "../domain/historyFragments";
import type { Message } from "../../../api/types/chat";
import {
  readHistoryRecords,
  type ConversationRef,
  type HistoryRecord,
} from "../domain/history";
import {
  repeatedSequence,
  type ConversationStreamEvent,
} from "../transport/stream";
import type { TurnUsageSnapshot } from "../../../utils/turnUsageSnapshot";
import { hasContextReset, updateConversationUsage } from "../domain/usage";

export interface LiveSnapshot {
  completedAtByRecord: Readonly<Record<string, string>>;
  endedRecordKeys: ReadonlySet<string>;
  records: readonly HistoryRecord[];
  timingByMessage: Readonly<Record<string, ExecutionTiming>>;
  timingByTurn: Readonly<Record<string, ExecutionTiming>>;
  statusByTurn: Readonly<Record<string, ExecutionStatus>>;
  replaying: boolean;
  needsReconcile: boolean;
  response?: ConversationStreamEvent;
  rateLimit?: ConversationStreamEvent;
  usage?: TurnUsageSnapshot;
}

const object = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
const toolInputs = new Set([
  "plugin_call",
  "function_call",
  "tool_call",
  "mcp_call",
  "mcp_tool_call",
]);

/** Each connection owns its fold; an incomplete replay never replaces visible output. */
export function createLiveProjection(
  scope: ConversationRef,
  now: () => number = () => performance.now(),
) {
  const target = Object.freeze({ ...scope });
  let snapshot: LiveSnapshot = {
    completedAtByRecord: {},
    endedRecordKeys: new Set(),
    records: [],
    timingByMessage: {},
    timingByTurn: {},
    statusByTurn: {},
    replaying: false,
    needsReconcile: false,
  };
  const listeners = new Set<() => void>();
  // Scoped to this conversation. Never expose a ticking clock while offline.
  let interrupted:
    | {
        key: string;
        responseId: string;
        createdAt: string;
        timing: ExecutionTiming;
      }
    | undefined;
  let epoch = 0;
  const publish = (patch: Partial<LiveSnapshot>) => {
    snapshot = { ...snapshot, ...patch };
    listeners.forEach((listener) => listener());
  };
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    begin(
      materializedReplay: boolean,
      onControl: (event: ConversationStreamEvent) => void = () => {},
      initialUsage?: TurnUsageSnapshot,
    ) {
      const visit = ++epoch;
      if (!materializedReplay) {
        interrupted = undefined;
        publish({ rateLimit: undefined });
      }
      let replaying = materializedReplay;
      let responseId: string | undefined;
      let responseEnvelope: ConversationStreamEvent | undefined;
      let latestUsage = snapshot.usage ?? initialUsage;
      const messages = new Map<string, Message>();
      const messageOwners = new Map<string, string>();
      const byResponse = new Map<string, Map<string, string>>();
      const records = new Map<string, HistoryRecord>();
      const dirty = new Set<string>();
      let responseMessages = new Map<string, string>();
      const endedMessages = new Set<string>();
      const completedMessages = new Map<string, string>();
      const completedAtByRecord = { ...snapshot.completedAtByRecord };
      const endedRecordKeys = new Set(snapshot.endedRecordKeys);
      const seen = new Set<string>();
      const starts = new Map<string, { at: number; key: string }>();
      const finished = new Set<string>();
      let timings = Object.fromEntries(
        Object.entries(snapshot.timingByMessage).filter(
          ([, timing]) => timing.observingSinceMs === undefined,
        ),
      );
      let turnTimings = Object.fromEntries(
        Object.entries(snapshot.timingByTurn).filter(
          ([, timing]) => timing.observingSinceMs === undefined,
        ),
      );
      const turnIds = new Set<string>();
      let responseEnded = false;
      let responseTiming: ExecutionTiming | undefined;
      let timedTurn: string | undefined;
      let multipleResponses = false;
      const previousStatuses = Object.fromEntries(
        Object.entries(snapshot.statusByTurn).map(([key, status]) => [
          key,
          status === "running" ? "unknown" : status,
        ]),
      ) as Record<string, ExecutionStatus>;
      const turnStatuses = (connected: boolean) => {
        if (!responseId || multipleResponses || turnIds.size !== 1)
          return previousStatuses;
        const status = normalizeTurnStatus(responseEnvelope?.status);
        if (!status) return previousStatuses;
        return {
          ...previousStatuses,
          [turnTimingKey(target, [...turnIds][0])]:
            status === "running" && !connected ? "unknown" : status,
        } satisfies Record<string, ExecutionStatus>;
      };
      const syncTurnTiming = (allowResume = false) => {
        if (timedTurn) {
          turnTimings = { ...turnTimings };
          delete turnTimings[timedTurn];
          timedTurn = undefined;
        }
        if (multipleResponses || turnIds.size !== 1) return;
        if (!responseTiming && !interrupted) return;
        const key = turnTimingKey(target, [...turnIds][0]);
        if (allowResume && interrupted && responseId) {
          if (
            !uncertain &&
            !responseEnded &&
            interrupted.key === key &&
            interrupted.responseId === responseId &&
            interrupted.createdAt === responseEnvelope?.created_at
          ) {
            responseTiming = interrupted.timing;
          }
          interrupted = undefined;
        }
        if (!responseTiming) return;
        timedTurn = key;
        turnTimings = { ...turnTimings, [timedTurn]: responseTiming };
      };
      const clearObservations = (owners?: Map<string, string>) => {
        if (!starts.size) return;
        timings = { ...timings };
        for (const id of owners?.values() ?? starts.keys()) {
          const start = starts.get(id);
          if (start) delete timings[start.key];
          starts.delete(id);
        }
      };
      let uncertain = false;
      publish({
        replaying,
        needsReconcile: false,
        timingByMessage: timings,
        timingByTurn: turnTimings,
        statusByTurn: previousStatuses,
      });
      const readRecord = (id: string, message: Message) => {
        const record = readHistoryRecords(
          target,
          [message],
          `live:${visit}`,
        )[0];
        // Without a transcript position, message IDs are only response-local.
        if (!getTranscriptPosition(message))
          record.key = JSON.stringify([record.key, "response-message", id]);
        return record;
      };
      const commit = () => {
        if (visit !== epoch || replaying) return;
        for (const id of dirty)
          records.set(id, readRecord(id, messages.get(id)!));
        dirty.clear();
        for (const id of endedMessages) {
          const record = records.get(id);
          if (record) {
            endedRecordKeys.add(record.key);
            const completedAt = completedMessages.get(id);
            if (completedAt) completedAtByRecord[record.key] = completedAt;
          }
        }
        syncTurnTiming(materializedReplay);
        publish({
          endedRecordKeys: new Set(endedRecordKeys),
          completedAtByRecord: { ...completedAtByRecord },
          timingByTurn: turnTimings,
          statusByTurn: turnStatuses(true),
          records: [...records.values()],
          replaying: false,
          needsReconcile: uncertain,
          response: responseEnvelope,
          usage: latestUsage,
          timingByMessage: timings,
        });
      };
      const upsert = (event: Record<string, unknown>, observe = false) => {
        if (typeof event.id !== "string" || !event.id) {
          uncertain = true;
          return;
        }
        const id =
          responseMessages.get(event.id) ??
          JSON.stringify([responseId ?? null, event.id]);
        responseMessages.set(event.id, id);
        messageOwners.set(event.id, id);
        const previous = messages.get(id);
        latestUsage = updateConversationUsage(
          latestUsage,
          event,
          !previous || !hasContextReset(previous),
        );
        const content =
          Array.isArray(event.content) && event.content.length
            ? event.content
            : previous?.content ?? [];
        messages.set(id, {
          ...previous,
          ...event,
          role:
            typeof event.role === "string"
              ? event.role
              : previous?.role ?? "assistant",
          content,
        } as Message);
        dirty.add(id);
        const message = messages.get(id)!;
        const turnId = getTranscriptTurnId(message);
        if (turnId) turnIds.add(turnId);
        // The response can supply turn_seq after the tool's live events.
        // Move only this connection's observation, never a replayed timer.
        if (previous && (starts.has(id) || finished.has(id))) {
          const before = object(
            object(previous.metadata).qwenpaw_transcript_position,
          );
          const after = object(
            object(message.metadata).qwenpaw_transcript_position,
          );
          const conflict =
            previous.role !== message.role ||
            previous.type !== message.type ||
            (before.turn_id != null &&
              after.turn_id != null &&
              before.turn_id !== after.turn_id) ||
            (before.ordinal != null &&
              after.ordinal != null &&
              before.ordinal !== after.ordinal);
          if (conflict || event.metadata !== undefined) {
            const oldKey = readRecord(id, previous).key;
            const newKey = readRecord(id, message).key;
            const timing = timings[oldKey];
            if (timing && (conflict || oldKey !== newKey)) {
              timings = { ...timings };
              delete timings[oldKey];
              if (conflict || timings[newKey]) {
                starts.delete(id);
                finished.add(id);
              } else {
                timings[newKey] = timing;
                const start = starts.get(id);
                if (start) start.key = newKey;
              }
            }
          }
        }
        if (
          observe &&
          !materializedReplay &&
          !replaying &&
          /^(plugin_call|function_call|mcp_tool_call)_output$/.test(
            String(message.type),
          ) &&
          !finished.has(id)
        ) {
          if (
            !previous &&
            (event.status === "in_progress" || event.status === "created")
          ) {
            const at = now();
            if (Number.isFinite(at)) {
              const key = readRecord(id, message).key;
              starts.set(id, { at, key });
              timings = {
                ...timings,
                [key]: {
                  durationMs: 0,
                  source: "local-observation",
                  observingSinceMs: at,
                },
              };
            }
          }
          if (
            ["completed", "failed", "canceled", "cancelled"].includes(
              String(event.status),
            )
          ) {
            finished.add(id);
            const start = starts.get(id);
            const durationMs =
              start === undefined ? undefined : now() - start.at;
            if (start) {
              timings = { ...timings };
              delete timings[start.key];
            }
            if (
              durationMs !== undefined &&
              Number.isFinite(durationMs) &&
              durationMs >= 0
            ) {
              const key = readRecord(id, message).key;
              timings = {
                ...timings,
                [key]: {
                  durationMs,
                  observedFromMs: start?.at,
                  source: "local-observation",
                },
              };
            }
            starts.delete(id);
          }
        }
      };
      return {
        accept(event: ConversationStreamEvent) {
          if (visit !== epoch) return;
          if (event.type === "rate_limited") {
            publish({ rateLimit: structuredClone(event) });
            if (visit === epoch) onControl(event);
            return;
          }
          if (event.type === "replay_end") {
            replaying = false;
            if (messages.size === 0 && snapshot.records.length > 0) {
              uncertain = true;
              publish({ replaying: false, needsReconcile: true });
              return;
            }
            commit();
            return;
          }
          if (event.type === "reconnect_required") {
            uncertain = true;
            publish({ needsReconcile: true });
            if (visit === epoch) onControl(event);
            return;
          }
          const headerId =
            event.object === "response" && typeof event.id === "string"
              ? event.id
              : undefined;
          if (repeatedSequence(seen, headerId ?? responseId, event)) return;
          if (headerId !== undefined) {
            if (responseId !== headerId) {
              if (responseId) multipleResponses = true;
              // Adopt pre-header messages once. Returning to a prior response
              // restores its owners without losing unrelated late deltas.
              if (responseId !== undefined) {
                responseMessages = byResponse.get(headerId) ?? new Map();
                responseMessages.forEach((id, messageId) =>
                  messageOwners.set(messageId, id),
                );
              }
              byResponse.set(headerId, responseMessages);
              responseEnvelope = undefined;
              responseEnded = false;
              responseTiming = undefined;
            }
            responseId = headerId;
          }
          if (event.type === "turn_usage") {
            latestUsage = updateConversationUsage(latestUsage, event);
            if (!replaying) publish({ usage: latestUsage });
          }
          if (
            event.type === "heartbeat" ||
            !["response", "message", "content"].includes(String(event.object))
          ) {
            if (visit === epoch) onControl(event);
            return;
          }
          if (event.object === "response") {
            const { output, ...envelope } = event;
            responseEnvelope = { ...responseEnvelope, ...envelope };
            if (
              !materializedReplay &&
              responseId &&
              !responseEnded &&
              !responseTiming &&
              (event.status === "created" || event.status === "in_progress")
            ) {
              const at = now();
              if (Number.isFinite(at)) {
                responseTiming = {
                  durationMs: 0,
                  source: "local-observation",
                  observingSinceMs: at,
                };
              }
            }
            if (
              ["completed", "failed", "canceled", "cancelled"].includes(
                String(event.status),
              )
            ) {
              responseEnded = true;
              interrupted = undefined;
              // A repeated terminal can supply server timestamps, never extra observation time.
              const start = responseTiming?.observingSinceMs;
              const measured = responseDuration(responseEnvelope);
              if (measured) responseTiming = measured;
              else if (start !== undefined) {
                const durationMs = now() - start;
                responseTiming = undefined;
                if (Number.isFinite(durationMs) && durationMs >= 0)
                  responseTiming = { durationMs, source: "local-observation" };
              }
            }
            if (Array.isArray(output))
              output.forEach((message) => upsert(object(message)));
            if (
              ["completed", "failed", "canceled", "cancelled"].includes(
                String(event.status),
              )
            ) {
              if (responseId) {
                const completedAt = messageTimestamp(
                  responseEnvelope.completed_at,
                );
                responseMessages.forEach((id) => {
                  endedMessages.add(id);
                  if (completedAt) completedMessages.set(id, completedAt);
                });
              }
              clearObservations(responseMessages);
            }
          } else if (event.object === "message") {
            upsert(event, true);
          } else {
            const id = messageOwners.get(
              typeof event.msg_id === "string" ? event.msg_id : "",
            );
            const message = id === undefined ? undefined : messages.get(id);
            if (!message || id === undefined) {
              uncertain = true;
              publish({ needsReconcile: true });
              return;
            }
            const blocks = Array.isArray(message.content)
              ? [...message.content]
              : [];
            const last = object(blocks[blocks.length - 1]);
            const index =
              Number.isInteger(event.index) && Number(event.index) >= 0
                ? Number(event.index)
                : blocks.length && (last.delta === true || event.delta !== true)
                ? blocks.length - 1
                : blocks.length;
            const previous = object(blocks[index]);
            let next = { ...previous, ...event };
            if (event.delta === true && previous.type === event.type) {
              if (event.type === "text")
                next.text =
                  String(previous.text ?? "") + String(event.text ?? "");
              if (
                event.type === "data" &&
                toolInputs.has(String(message.type))
              ) {
                const data = { ...object(previous.data) };
                for (const [key, value] of Object.entries(object(event.data)))
                  data[key] =
                    typeof value === "string" && typeof data[key] === "string"
                      ? data[key] + value
                      : value;
                next = { ...next, data };
              }
            }
            blocks[index] = next;
            messages.set(id, { ...message, content: blocks });
            dirty.add(id);
          }
          commit();
        },
        finish() {
          if (visit !== epoch) return;
          clearObservations();
          if (responseTiming?.observingSinceMs !== undefined) {
            const createdAt = responseEnvelope?.created_at;
            if (
              timedTurn &&
              responseId &&
              typeof createdAt === "string" &&
              messageTimestamp(createdAt)
            ) {
              interrupted = {
                key: timedTurn,
                responseId,
                createdAt,
                timing: responseTiming,
              };
            }
            responseTiming = undefined;
          }
          syncTurnTiming();
          publish({
            timingByTurn: turnTimings,
            statusByTurn: turnStatuses(false),
            timingByMessage: timings,
            ...(replaying ? { replaying: false, needsReconcile: true } : {}),
          });
        },
      };
    },
    dispose() {
      interrupted = undefined;
      epoch++;
      listeners.clear();
    },
  };
}
