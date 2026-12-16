import {
  parseTurnUsageSsePayload,
  TURN_USAGE_META_KEY,
  type TurnUsageSnapshot,
} from "../../../utils/turnUsageSnapshot";

const object = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};

function metadata(payload: Record<string, unknown>) {
  const outer = object(payload.metadata);
  return { ...outer, ...object(outer.metadata) };
}

export function hasContextReset(payload: Record<string, unknown>): boolean {
  return metadata(payload).context_reset === true;
}

/** Merge only observed metadata; null after a reset must not revive older usage. */
export function updateConversationUsage(
  previous: TurnUsageSnapshot | undefined,
  payload: Record<string, unknown>,
  applyReset = true,
): TurnUsageSnapshot | undefined {
  let next = previous;
  if (applyReset && hasContextReset(payload)) {
    next = {
      usage: null,
      context_usage: {
        estimated_tokens: 0,
        max_input_length: previous?.context_usage?.max_input_length ?? 0,
        context_usage_ratio: 0,
      },
    };
  }
  const observed =
    payload.type === "turn_usage"
      ? parseTurnUsageSsePayload(payload)
      : parseTurnUsageSsePayload({
          ...object(metadata(payload)[TURN_USAGE_META_KEY]),
          type: "turn_usage",
        });
  if (!observed) return next;
  return {
    usage: observed.usage ?? next?.usage ?? null,
    context_usage: observed.context_usage ?? next?.context_usage ?? null,
  };
}
