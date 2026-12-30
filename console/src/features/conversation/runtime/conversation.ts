import { createToolCallControls } from "./toolControls";
import { projectSteerRecords } from "../domain/steerProjection";
import { createConversationSteer } from "./steer";
import type { SteerTransport } from "../transport/steer";
import {
  historyClientMessageId,
  historyTurnState,
  readHistoryRecords,
  type HistoryRecord,
} from "../domain/history";
import { reconcileConversationRecords } from "../domain/reconcile";
import {
  conversationHistorySource,
  type ReadOnlyHistorySource,
} from "../transport/history";
import {
  executionTransport,
  type ConversationSession,
  type ExecutionTransport,
} from "../transport/execution";
import {
  consumeConversationStream,
  type ConversationStreamEvent,
} from "../transport/stream";
import { createHistoryWindow } from "./historyWindow";
import { createLiveProjection } from "./liveProjection";
import {
  createExecutionRuntime,
  type SubmissionPreparation,
} from "./execution";
import type { TurnUsageSnapshot } from "../../../utils/turnUsageSnapshot";
import { updateConversationUsage } from "../domain/usage";
import {
  projectExecutionEntries,
  toolDisplayTitle,
} from "../domain/executionEntries";
import { getTranscriptTurnId } from "../domain/historyFragments";
import { createBackgroundTaskTransport } from "../transport/backgroundTasks";
import { createBackgroundTasks } from "./backgroundTasks";

function hasTerminalState(record: HistoryRecord) {
  const state = historyTurnState(record.message);
  return (
    typeof state?.status === "string" &&
    ["completed", "failed", "canceled", "cancelled"].includes(state.status)
  );
}

export function createConversationRuntime(
  session: ConversationSession,
  dependencies: {
    history?: ReadOnlyHistorySource;
    execution?: ExecutionTransport;
    steer?: SteerTransport;
    backgroundTasks?: Parameters<typeof createBackgroundTasks>[1];
    onControl?: (event: ConversationStreamEvent) => void;
  } = {},
) {
  const target = Object.freeze({ ...session });
  const history = createHistoryWindow(
    target,
    dependencies.history ?? conversationHistorySource,
  );
  let privateReplyIssue: "failed" | "unknown" | undefined;
  const live = createLiveProjection(target);
  const toolEvidence = new Map<
    string,
    { name?: string; turn?: string; title?: string } | null
  >();
  function revokeTool(id: string) {
    toolEvidence.set(id, null);
    backgroundTasks.withdraw(id);
  }
  const tools = createBackgroundTaskTransport(
    target,
    (id, name) => {
      const evidence = toolEvidence.get(id);
      return !!evidence && (!name || !evidence.name || evidence.name === name);
    },
    (key) => backgroundTasks.withdraw(key),
  );
  const toolRequests = new AbortController();
  const toolControl = {
    session: target,
    signal: toolRequests.signal,
    ownsToolCall: tools.ownsToolCall,
    commands: createToolCallControls(target, tools),
  };
  const backgroundTasks = createBackgroundTasks(
    target,
    dependencies.backgroundTasks ?? tools,
    undefined,
    // Evidence keys are retained for the lifetime of this runtime.
    () => toolEvidence.size,
    ({ tool_call_id: id, tool_name: name }) => {
      const evidence = toolEvidence.get(id);
      return evidence?.name === name && tools.ownsToolCall(id)
        ? evidence.title
        : undefined;
    },
  );
  const steer = createConversationSteer(target, {
    transport: dependencies.steer,
  });
  let retained: HistoryRecord[] = [];
  let historyCanReplaceLive = false;
  let disposed = false;
  let refreshVersion = 0;
  const execution = createExecutionRuntime(
    target,
    dependencies.execution ?? executionTransport,
    async (response, signal, kind) => {
      // A resumed stream may run for minutes before the terminal refresh.
      // Retry the failed latest window without replacing a reading position.
      if (kind === "resume") {
        const window = history.getSnapshot();
        if (window.phase === "error" && window.operation === "latest")
          void refresh();
      }
      if (kind === "submit") {
        retained = reconcileConversationRecords(
          history.getSnapshot().records,
          [
            ...new Map(
              [...retained, ...live.getSnapshot().records].map((record) => [
                record.key,
                record,
              ]),
            ).values(),
          ],
          historyCanReplaceLive,
        ).unconfirmed;
      }
      if (kind === "submit") privateReplyIssue = undefined;
      const connection = live.begin(
        kind === "resume",
        dependencies.onControl,
        snapshot.usage ?? undefined,
      );
      try {
        return await consumeConversationStream(response, signal, (event) => {
          if (event.type !== "private_reply") return connection.accept(event);
          if (
            !signal.aborted &&
            (event.status === "failed" || event.status === "unknown")
          ) {
            privateReplyIssue = event.status;
            publish();
          }
        });
      } finally {
        connection.finish();
      }
    },
    undefined,
    afterResume,
  );
  let previousOutput: readonly HistoryRecord[] | undefined;
  let submittedMessage: unknown;
  let submittedRecord: HistoryRecord | undefined;
  const submissionRecord = () => {
    const submission = execution.getSnapshot().submission;
    // A definite rejection belongs to the composer, not the transcript.
    if (!submission || submission.outcome === "rejected") return undefined;
    if (submittedMessage !== submission.message) {
      // The old response stays visible until a new stream publishes records.
      previousOutput = live.getSnapshot().records;
      submittedMessage = submission.message;
      submittedRecord = readHistoryRecords(
        target,
        [submission.message],
        `submission:${submission.requestId}`,
      )[0];
    }
    return submittedRecord;
  };
  let usageRecords: readonly HistoryRecord[] | undefined;
  let historicalUsage: TurnUsageSnapshot | null = null;
  const derive = () => {
    const records = history.getSnapshot().records;
    if (!history.getSnapshot().hasNewer && usageRecords !== records) {
      usageRecords = records;
      historicalUsage =
        records.reduce<TurnUsageSnapshot | undefined>(
          (previous, record) =>
            updateConversationUsage(previous, record.message),
          undefined,
        ) ?? null;
    }
    const liveUsage = live.getSnapshot().usage;
    const currentSubmission = submissionRecord();
    const output = live.getSnapshot().records;
    if (previousOutput !== output) previousOutput = undefined;
    const merged = reconcileConversationRecords(
      records,
      [
        ...new Map(
          [
            ...retained,
            ...(previousOutput ?? []),
            ...(currentSubmission ? [currentSubmission] : []),
            ...(previousOutput ? [] : output),
          ].map((record) => [record.key, record]),
        ).values(),
      ],
      historyCanReplaceLive,
    ).records;
    // Retain lightweight identity evidence when older history leaves the window.
    // Plugin presentation transforms never supply command ownership.
    for (const entry of projectExecutionEntries(merged)) {
      if (!entry.tool) continue;
      const { callData, resultData } = entry.tool;
      const id = callData?.call_id ?? resultData?.call_id;
      if (typeof id !== "string" || !id) continue;
      const previous = toolEvidence.get(id);
      if (previous === null) continue;
      const turn = getTranscriptTurnId(entry.records[0].message);
      const names = [callData?.name, resultData?.name].filter(
        (name): name is string => typeof name === "string" && !!name,
      );
      const name = previous?.name ?? names[0];
      if (
        (turn && previous?.turn && turn !== previous.turn) ||
        names.some((value) => value !== name)
      ) {
        revokeTool(id);
        continue;
      }
      toolEvidence.set(id, {
        name,
        turn: turn ?? previous?.turn,
        title: toolDisplayTitle(name, callData?.arguments) ?? previous?.title,
      });
      if (!tools.hasEvidence(id)) revokeTool(id);
    }
    const projected = history.getSnapshot().hasNewer
      ? records
      : projectSteerRecords(target, merged, steer.getSnapshot().receipts);
    return {
      usage: liveUsage ?? historicalUsage,
      navigationRecords: (history.getSnapshot().hasNewer
        ? merged
        : projected
      ).filter((record) => record.message.role === "user"),
      records: projected,
      history: history.getSnapshot(),
      privateReplyIssue,
      steer: steer.getSnapshot(),
      execution: execution.getSnapshot(),
      replaying: live.getSnapshot().replaying,
      needsReconcile: live.getSnapshot().needsReconcile,
      response: live.getSnapshot().response,
      rateLimit: live.getSnapshot().rateLimit,
      endedRecordKeys: live.getSnapshot().endedRecordKeys,
      completedAtByRecord: live.getSnapshot().completedAtByRecord,
      timingByMessage: live.getSnapshot().timingByMessage,
      timingByTurn: live.getSnapshot().timingByTurn,
      statusByTurn: live.getSnapshot().statusByTurn,
    };
  };
  let snapshot = derive();
  const listeners = new Set<() => void>();
  const publish = () => {
    if (disposed) return;
    snapshot = derive();
    listeners.forEach((listener) => listener());
  };
  const unsubscribe = [
    history.subscribe(() => {
      const { steerReceipts, phase, records } = history.getSnapshot();
      const pendingId = steer.getSnapshot().pending?.receipt.client_message_id;
      if (
        phase === "ready" &&
        pendingId &&
        records.some(
          ({ message }) =>
            message.role === "user" &&
            historyClientMessageId(message) === pendingId,
        )
      )
        steer.confirmHistory(pendingId);
      if (phase === "ready" && steerReceipts) steer.hydrate(steerReceipts);
      else publish();
    }),
    steer.subscribe(publish),
    execution.subscribe(publish),
    live.subscribe(() => {
      historyCanReplaceLive = false;
      publish();
    }),
  ];

  async function refresh(returnToLatest = false) {
    if (
      disposed ||
      ((history.getSnapshot().hasNewer || history.isNavigating()) &&
        !returnToLatest)
    )
      return;
    const version = ++refreshVersion;
    const liveAtStart = live.getSnapshot();
    const settledAtStart = execution.getSnapshot().tracking === "settled";
    // Loading and failed reads retain the last history window. Only new
    // live events or a successful read can change its confirmation.
    await history.refresh();
    if (disposed || version !== refreshVersion) return;
    if (history.getSnapshot().phase === "ready") {
      let confirmedTerminal = false;
      const requestId = execution.getSnapshot().submission?.requestId;
      if (requestId) {
        const matches = history
          .getSnapshot()
          .records.filter(
            (record) =>
              record.message.role === "user" &&
              historyClientMessageId(record.message) === requestId,
          );
        // One receipt may appear on multiple fragments of the same user message.
        const identity = matches[0]?.identity;
        if (
          matches.length === 1 ||
          (identity && matches.every((record) => record.identity === identity))
        ) {
          confirmedTerminal = matches.every(hasTerminalState);
          execution.confirmPersistedSubmission(requestId, confirmedTerminal);
        }
      }
      historyCanReplaceLive =
        (settledAtStart || confirmedTerminal) &&
        liveAtStart === live.getSnapshot() &&
        execution.getSnapshot().tracking === "settled";
      publish();
    }
  }

  async function afterResume(result: boolean) {
    if (disposed) return;
    const run = execution.getSnapshot();
    // A terminal response settles this stream, not the whole conversation.
    if (result && run.tracking === "settled" && run.observation !== "idle")
      void execution.refreshStatus();
    await refresh();
  }

  const read = {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh: () => refresh(true),
    loadOlder: () => history.loadOlder(),
    loadNewer: () => history.loadNewer(),
    seek: history.seek,
    returnToLatest: history.returnToLatest,
    cancelNavigation: history.cancelNavigation,
  };
  return {
    read,
    toolControl,
    backgroundTasks,
    steer: steer.submit,
    refreshSteer: steer.refresh,
    releasePending: steer.releasePending,
    async submit(
      payload: Record<string, unknown>,
      prepare?: SubmissionPreparation,
    ) {
      if (steer.getSnapshot().pending || steer.getSnapshot().submitting)
        return false;
      const previous = submissionRecord();
      if (
        previous &&
        execution.getSnapshot().submission?.outcome === "accepted"
      ) {
        retained = [
          ...new Map(
            [...retained, previous].map((record) => [record.key, record]),
          ).values(),
        ];
      }
      const result = await execution.submit(payload, prepare);
      if (!disposed && execution.getSnapshot().tracking === "settled")
        await refresh();
      return result;
    },
    async resume() {
      const result = await execution.resume();
      await afterResume(result);
      return result;
    },
    stop: execution.stop,
    refreshStatus: execution.refreshStatus,
    dispose() {
      disposed = true;
      toolRequests.abort();
      unsubscribe.forEach((remove) => remove());
      execution.dispose();
      live.dispose();
      history.dispose();
      steer.dispose();
      backgroundTasks.dispose();
      toolEvidence.clear();
      tools.clearEvidence();
      listeners.clear();
    },
  };
}
