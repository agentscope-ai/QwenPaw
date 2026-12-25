import {
  isToolMessage,
  projectExecutionEntries,
  toolExecutionStatus,
  toolOffloadInstance,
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

export function projectProcessGroups<R extends ExecutionRecord>(
  records: readonly R[],
  previous: readonly ProcessGroup<R>[] = [],
): ProcessGroup<R>[] {
  const groups: ProcessGroup<R>[] = [];
  let previousSuccess: string | undefined;
  for (const entry of projectExecutionEntries(records)) {
    const first = entry.records[0];
    const process = first.message.type === "reasoning" || isToolMessage(first);
    const turnId = getTranscriptTurnId(first.message);
    const success =
      turnId &&
      entry.tool &&
      !toolOffloadInstance(entry.tool.result) &&
      toolExecutionStatus(entry.tool) === "completed" &&
      entry.records.every(
        (record) => getTranscriptTurnId(record.message) === turnId,
      )
        ? JSON.stringify([executionGroupKey(first), turnId])
        : undefined;
    const last = groups[groups.length - 1];
    const sameInboxProcess =
      "runId" in first.scope &&
      process &&
      last?.process &&
      executionGroupKey(last.records[0]) === executionGroupKey(first) &&
      !(last.turnId && turnId && last.turnId !== turnId);
    if ((success && success === previousSuccess) || sameInboxProcess) {
      last.entries.push(entry);
      last.records.push(...entry.records);
    } else {
      groups.push({
        key: entry.key,
        process,
        entries: [entry],
        records: [...entry.records],
        turnId,
      });
    }
    previousSuccess = success;
  }
  if (!previous.length) return groups;

  const processes = groups.filter((group) => group.process);
  const prior = previous.filter((group) => group.process);
  const anchors = retainViewGroupKeys(processes, prior);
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
