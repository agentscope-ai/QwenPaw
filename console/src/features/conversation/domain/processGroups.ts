import {
  isToolMessage,
  projectExecutionEntries,
  type ExecutionEntry,
} from "./executionEntries";
import { getTranscriptTurnId } from "./historyFragments";
import { executionGroupKey, type ExecutionRecord } from "./executionRecord";
import { retainViewGroupKeys } from "./viewGroupKeys";

export type ProcessEntry<R extends ExecutionRecord> = ExecutionEntry<R> & {
  viewKey?: string;
};

export interface ProcessGroup<R extends ExecutionRecord = ExecutionRecord> {
  key: string;
  process: boolean;
  entries: ProcessEntry<R>[];
  records: R[];
  turnId?: string;
}

/** Tool records can be disclosed together even when pairing would be unsafe. */
export function isProcessStep(entry: ExecutionEntry) {
  const first = entry.records[0];
  return first.message.type === "reasoning" || isToolMessage(first);
}

/** Fold intermediate prose only when later execution establishes the same turn. */
export function projectProcessGroups<R extends ExecutionRecord>(
  records: readonly R[],
  previous: readonly ProcessGroup<R>[] = [],
): ProcessGroup<R>[] {
  const groups: ProcessGroup<R>[] = [];
  const entries = projectExecutionEntries(records);
  const intermediate = new Set<ExecutionEntry<R>>();
  let laterProcess: string | undefined;
  for (let index = entries.length - 1; index >= 0; index--) {
    const entry = entries[index];
    const first = entry.records[0];
    const turnId = getTranscriptTurnId(first.message);
    const identity = turnId
      ? JSON.stringify([executionGroupKey(first), turnId])
      : undefined;
    const process = isProcessStep(entry);
    const { content } = first.message;
    const prose =
      first.message.role === "assistant" &&
      (first.message.type === undefined || first.message.type === "message") &&
      (typeof content === "string" ||
        (Array.isArray(content) &&
          content.every(
            (block) => typeof block === "string" || block?.type === "text",
          )));
    if (!identity || (!process && !prose)) {
      laterProcess = undefined;
      continue;
    }
    if (identity !== laterProcess) laterProcess = undefined;
    if (process) laterProcess = identity;
    else if (laterProcess) intermediate.add(entry);
  }
  for (const entry of entries) {
    const first = entry.records[0];
    const process = isProcessStep(entry) || intermediate.has(entry);
    const turnId = getTranscriptTurnId(first.message);
    const last = groups[groups.length - 1];
    if (
      process &&
      last?.process &&
      executionGroupKey(last.records[0]) === executionGroupKey(first) &&
      !(last.turnId && turnId && last.turnId !== turnId)
    ) {
      last.entries.push(entry);
      last.records.push(...entry.records);
      last.turnId ??= turnId;
    } else
      groups.push({
        key: entry.key,
        process,
        entries: [entry],
        records: [...entry.records],
        turnId,
      });
  }
  if (!previous.length) return groups;

  // Prose can move into or out of a process when turn metadata arrives.
  // Only actual steps should carry disclosure state across that boundary.
  const steps = (group: ProcessGroup<R>) => ({
    key: group.key,
    records: group.entries.flatMap((entry) =>
      isProcessStep(entry) ? entry.records : [],
    ),
  });
  const processes = groups.filter((group) => group.process);
  const prior = previous.filter((group) => group.process);
  const anchors = retainViewGroupKeys(processes.map(steps), prior.map(steps));
  processes.forEach((group, index) => {
    group.key = anchors[index].key;
  });

  // Pairing can change the canonical entry key from result to call. Keep
  // React identity separate from the keys used by plugins and timing.
  const tools = (group: ProcessGroup<R>) =>
    group.entries.filter((entry) => entry.tool);
  const current = processes.flatMap(tools);
  const stable = retainViewGroupKeys(
    current,
    prior.flatMap(tools).map((entry) => ({
      key: entry.viewKey ?? entry.key,
      records: entry.records,
    })),
  );
  current.forEach((entry, index) => {
    entry.viewKey = stable[index].key;
  });
  return groups;
}
