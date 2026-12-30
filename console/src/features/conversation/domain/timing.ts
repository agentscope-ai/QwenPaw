import { messageTimestamp } from "./messageTime";

/** Duration with an explicit measurement source; never inferred from turn fallback timestamps. */
export interface ExecutionTiming {
  durationMs: number;
  /** Local monotonic clock origin, valid only while this connection observes execution. */
  observingSinceMs?: number;
  /** Origin of a finished tool observation on the same monotonic clock. */
  observedFromMs?: number;
  source: "server" | "local-observation";
}

export function hasDuration(
  timing?: ExecutionTiming,
): timing is ExecutionTiming {
  return (
    !!timing && Number.isFinite(timing.durationMs) && timing.durationMs >= 0
  );
}

/** Canonical scope protects read-only viewers containing more than one conversation. */
export const turnTimingKey = (
  scope: { agentId: string; chatId: string },
  turnId: string,
) => JSON.stringify([scope.agentId, scope.chatId, turnId]);

export function responseDuration(
  response: Record<string, unknown>,
): ExecutionTiming | undefined {
  const timestamp = (value: unknown) => {
    if (
      typeof value !== "string" ||
      !value.includes("T") ||
      !/(?:Z|[+-]\d{2}:\d{2})$/.test(value)
    )
      return NaN;
    const normalized = messageTimestamp(value);
    return normalized ? Date.parse(normalized) : NaN;
  };
  const start = timestamp(response.created_at);
  const end = timestamp(response.completed_at);
  const durationMs = end - start;
  return Number.isFinite(durationMs) && durationMs >= 0
    ? { durationMs, source: "server" }
    : undefined;
}
