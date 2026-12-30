import { historyTurnState } from "./history";
import {
  executionGroupKey,
  executionTurnTimingKey,
  type ExecutionRecord,
} from "./executionRecord";
import { getTranscriptTurnId } from "./historyFragments";

export type TurnOutcome = "failed" | "canceled";
export type ExecutionStatus =
  | "running"
  | "completed"
  | "failed"
  | "interrupted"
  | "cancelled"
  | "unknown";

export function normalizeTurnStatus(
  status: unknown,
): ExecutionStatus | undefined {
  switch (status) {
    case "created":
    case "in_progress":
    case "running":
      return "running";
    case "canceled":
    case "cancelled":
      return "cancelled";
    case "completed":
    case "failed":
    case "interrupted":
      return status;
  }
}

export function projectTurnStatuses(records: readonly ExecutionRecord[]) {
  const statuses = new Map<string, ExecutionStatus>();
  for (const { message, scope } of records) {
    const turn = getTranscriptTurnId(message);
    const status = normalizeTurnStatus(historyTurnState(message)?.status);
    if (turn && status)
      statuses.set(executionTurnTimingKey(scope, turn), status);
  }
  return statuses;
}

function collectTurns(records: readonly ExecutionRecord[]) {
  const turns = new Map<string, { keys: string[]; status?: string }>();
  for (const record of records) {
    const turnId = getTranscriptTurnId(record.message);
    const identity = JSON.stringify([
      executionGroupKey(record),
      turnId ? ["turn", turnId] : ["record", record.key],
    ]);
    const state = historyTurnState(record.message);
    const status = state?.status;
    const previous = turns.get(identity);
    const keys = previous?.keys ?? [];
    keys.push(record.key);
    turns.set(identity, {
      keys,
      status:
        typeof status === "string" &&
        ["running", "completed", "failed", "canceled"].includes(status)
          ? status
          : previous?.status,
    });
  }
  return turns;
}

/** Only explicit durable turn state can end a tool without a result. */
export function projectEndedRecordKeys(
  records: readonly ExecutionRecord[],
): ReadonlySet<string> {
  const ended = new Set<string>();
  for (const { keys, status } of collectTurns(records).values()) {
    if (status && ["completed", "failed", "canceled"].includes(status))
      keys.forEach((key) => ended.add(key));
  }
  return ended;
}

/** Attach an abnormal turn result to its last visible record, not each step. */
export function projectTurnOutcomes(
  records: readonly ExecutionRecord[],
): ReadonlyMap<string, TurnOutcome> {
  const outcomes = new Map<string, TurnOutcome>();
  for (const { keys, status } of collectTurns(records).values()) {
    if (status === "failed" || status === "canceled")
      outcomes.set(keys[keys.length - 1], status);
  }
  return outcomes;
}
