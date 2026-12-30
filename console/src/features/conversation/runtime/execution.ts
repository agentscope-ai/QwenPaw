import { bindChatSubmission } from "../../../pages/Chat/chatPayload";
import { discardResponseBody } from "../transport/stream";
import { ExecutionIssue } from "./executionIssue";
import {
  conversationActivity,
  type createActivityGate,
} from "../../conversation-host/activityGate";
import {
  attachClientMessageId,
  createClientMessageId,
} from "../../../utils/clientMessageId";
import type { Message } from "../../../api/types/chat";
import {
  PayloadEncodingError,
  type ConversationSession,
  type ExecutionTransport,
} from "../transport/execution";

export interface ExecutionSnapshot {
  runId?: string;
  submission?: {
    requestId: string;
    message: Message;
    outcome: "preparing" | "submitting" | "accepted" | "rejected" | "unknown";
  };
  tracking: "none" | "active" | "settled" | "unresolved";
  connection: "disconnected" | "connecting" | "connected";
  observation: "unknown" | "idle" | "running";
  stopping: boolean;
  stopFailure?: { error?: unknown };
  toolScopeIncomplete?: boolean;
  error?: unknown;
}

export type StreamConsumer = (
  response: Response,
  signal: AbortSignal,
  kind: "submit" | "resume",
) => Promise<"terminal" | "disconnected">;

export type SubmissionPreparation = (context: {
  session: Readonly<ConversationSession>;
  payload: Record<string, unknown>;
  requestId: string;
  signal: AbortSignal;
}) => Promise<Record<string, unknown>>;

export function createExecutionRuntime(
  session: ConversationSession,
  transport: ExecutionTransport,
  consume: StreamConsumer,
  gate: ReturnType<typeof createActivityGate> = conversationActivity,
  onAutoResume?: (result: boolean) => Promise<void>,
) {
  const target = Object.freeze({ ...session });
  let snapshot: ExecutionSnapshot = {
    tracking: "none",
    connection: "disconnected",
    observation: "unknown",
    stopping: false,
  };
  const listeners = new Set<() => void>();
  let connection: AbortController | undefined;
  let attachedRunId: string | undefined;
  let observedRunId: string | undefined;
  let retryTimer: ReturnType<typeof setTimeout> | undefined;
  let probe: AbortController | undefined;
  let attempts = 0;
  let stopRequested = false;
  // A resume may follow a different run while the last submitted message
  // is still retained for display. Only the tracked run owns its receipt.
  let trackedReceipt: string | undefined;
  let pendingOpen: Promise<void> | undefined;
  let statusRequest: AbortController | undefined;
  let disposed = false;
  // Gate subscribers run synchronously before the caller can install its controller.
  let acquiring = false;
  function begin(operation: "submit" | "resume" | "stop") {
    if (acquiring) return null;
    acquiring = true;
    try {
      const lease = gate.begin(target, operation);
      if (!disposed) return lease;
      lease?.release();
      return null;
    } finally {
      acquiring = false;
    }
  }
  function validateObservation(
    result: Awaited<ReturnType<ExecutionTransport["status"]>>,
  ) {
    if (result?.status !== "idle" && result?.status !== "running")
      throw new Error("Invalid conversation status");
    return result;
  }
  const publish = (patch: Partial<ExecutionSnapshot>) => {
    if (disposed) return;
    snapshot = { ...snapshot, ...patch };
    if (snapshot.tracking === "settled" || patch.connection === "connecting")
      delete snapshot.stopFailure;
    if (patch.connection === "connecting") delete snapshot.toolScopeIncomplete;
    listeners.forEach((listener) => listener());
  };

  const confirmedByHistory = () =>
    trackedReceipt !== undefined &&
    snapshot.submission?.requestId === trackedReceipt &&
    snapshot.submission.outcome === "accepted" &&
    snapshot.tracking === "settled";

  function cancelRetry() {
    clearTimeout(retryTimer);
    retryTimer = undefined;
    if (typeof window !== "undefined")
      window.removeEventListener("online", retry);
    probe?.abort();
    probe = undefined;
  }

  function canRetry() {
    return (
      !disposed &&
      !stopRequested &&
      !snapshot.stopping &&
      snapshot.tracking === "unresolved" &&
      !connection
    );
  }

  function scheduleRetry() {
    const delays = [1000, 2000, 4000, 8000];
    if (!canRetry() || attempts >= delays.length) return;
    if (typeof window !== "undefined") window.addEventListener("online", retry);
    retryTimer = setTimeout(retry, delays[attempts]);
  }

  async function retry() {
    if (typeof navigator !== "undefined" && navigator.onLine === false) return;
    cancelRetry();
    if (!canRetry()) return;
    attempts++;
    const controller = new AbortController();
    probe = controller;
    const timeout = setTimeout(() => controller.abort(), 5000);
    try {
      const result = validateObservation(
        await transport.status(target, controller.signal),
      );
      if (probe !== controller || !canRetry()) return;
      if (controller.signal.aborted) return scheduleRetry();
      const expected = attachedRunId ?? observedRunId;
      if (
        result.status !== "running" ||
        (expected && result.run_id && expected !== result.run_id)
      )
        return;
      probe = undefined;
      if (gate.isFrozen()) return scheduleRetry();
      const resultPromise = connect(
        undefined,
        undefined,
        result.run_id ?? expected,
        true,
      );
      if (onAutoResume) void resultPromise.then(onAutoResume);
    } catch (cause) {
      if (probe !== controller || !canRetry()) return;
      publish({ error: ExecutionIssue.statusFailure(cause) });
      const status = (cause as { status?: number } | null)?.status;
      if (status !== 401 && status !== 403) scheduleRetry();
    } finally {
      clearTimeout(timeout);
      if (probe === controller) probe = undefined;
    }
  }

  async function connect(
    payload?: Record<string, unknown>,
    prepare?: SubmissionPreparation,
    expectedRunId?: string,
    automatic = false,
  ) {
    if (disposed || connection || snapshot.stopping) return false;
    if (payload && gate.hasPendingSettings(target)) return false;
    if (
      payload &&
      (snapshot.tracking === "active" ||
        snapshot.tracking === "unresolved" ||
        snapshot.submission?.outcome === "unknown")
    )
      return false;
    const lease = begin(payload ? "submit" : "resume");
    if (!lease) return false;
    cancelRetry();
    if (!automatic) attempts = 0;
    stopRequested = false;
    const controller = new AbortController();
    connection = controller;
    let settleOpen!: () => void;
    const opening = new Promise<void>((resolve) => {
      settleOpen = resolve;
    });
    pendingOpen = opening;
    if (
      payload ||
      (snapshot.tracking !== "unresolved" &&
        snapshot.submission?.outcome !== "unknown")
    )
      trackedReceipt = undefined;
    let accepted = false;
    try {
      // Clone before awaiting anything; later composer edits cannot alter this request.
      let body = payload ? structuredClone(payload) : undefined;
      if (body) {
        const requestId = createClientMessageId();
        if (!Array.isArray(body.input) || !body.input.length)
          throw new Error("Chat input is empty");
        const last = body.input[body.input.length - 1];
        if (!last || last.role !== "user")
          throw new Error("Expected a user submission");
        body.input[body.input.length - 1] = attachClientMessageId(
          last,
          requestId,
        );
        // A plugin may edit its working copy in place before returning or throwing.
        const initial = body.input[body.input.length - 1] as Message;
        const submission = {
          requestId,
          message: prepare ? structuredClone(initial) : initial,
        };
        publish({
          submission: { ...submission, outcome: "preparing" },
          error: undefined,
        });
        if (controller.signal.aborted) return false;
        if (prepare) {
          let cancelPreparation = () => {};
          try {
            body = structuredClone(
              await Promise.race([
                prepare({
                  session: target,
                  payload: body,
                  requestId,
                  signal: controller.signal,
                }),
                new Promise<never>((_, reject) => {
                  const abort = () =>
                    reject(
                      new DOMException(
                        "Submission preparation canceled",
                        "AbortError",
                      ),
                    );
                  controller.signal.addEventListener("abort", abort, {
                    once: true,
                  });
                  cancelPreparation = () =>
                    controller.signal.removeEventListener("abort", abort);
                  if (controller.signal.aborted) abort();
                }),
              ]),
            );
          } finally {
            cancelPreparation();
          }
          if (disposed || controller.signal.aborted) return false;
          let userIndex = -1;
          if (Array.isArray(body.input)) {
            for (let index = body.input.length - 1; index >= 0; index--) {
              if (body.input[index]?.role === "user") {
                userIndex = index;
                break;
              }
            }
          }
          if (userIndex < 0)
            throw new Error("Prepared request requires a user submission");
          const input = body.input as Message[];
          input[userIndex] = attachClientMessageId(
            input[userIndex],
            requestId,
          ) as Message;
          submission.message = input[userIndex];
          publish({ submission: { ...submission, outcome: "preparing" } });
          if (controller.signal.aborted) return false;
        }
        // An earlier background read must not overwrite this admission check.
        statusRequest?.abort();
        let observation;
        try {
          observation = validateObservation(
            await transport.status(target, controller.signal),
          );
        } catch (cause) {
          if (!controller.signal.aborted) publish({ observation: "unknown" });
          throw ExecutionIssue.statusFailure(cause);
        }
        if (disposed || controller.signal.aborted) return false;
        publish({ observation: observation.status });
        if (controller.signal.aborted) return false;
        if (observation.status !== "idle") throw new ExecutionIssue("busy");
        if (target.channel === "console") {
          delete body.private_reply_id;
          delete body.private_reply_question;
        } else {
          const question = Array.isArray(initial.content)
            ? initial.content.find((part) => part.type === "text")?.text
            : initial.content;
          body = bindChatSubmission(
            { ...body, session_id: target.runtimeSessionId },
            target.runtimeSessionId,
            target.chatId,
            observation.private_reply_id,
            typeof question === "string" ? question : undefined,
          );
        }
        trackedReceipt = requestId;
        attachedRunId = observedRunId = undefined;
        // The previous stream's terminal event cannot settle a new request.
        publish({
          submission: { ...submission, outcome: "submitting" },
          tracking: "none",
          runId: undefined,
        });
      }
      // A refresh started before reconnect cannot describe the new stream.
      // Retire it only after admission, so a denied resume leaves it intact.
      if (!body) statusRequest?.abort();
      publish({ connection: "connecting", error: undefined });
      if (controller.signal.aborted) return false;
      const response = body
        ? await transport.send(target, body, controller.signal)
        : expectedRunId || (attachedRunId && snapshot.tracking === "unresolved")
        ? await transport.resume(
            target,
            controller.signal,
            expectedRunId ?? attachedRunId,
          )
        : await transport.resume(target, controller.signal);
      settleOpen();
      lease.release();
      if (disposed || controller.signal.aborted || confirmedByHistory()) {
        discardResponseBody(response);
        return false;
      }
      if (!response.ok) {
        const definiteRejection =
          response.status >= 400 &&
          response.status < 500 &&
          response.status !== 408;
        if (body && snapshot.submission?.outcome === "submitting")
          publish({
            submission: {
              ...snapshot.submission,
              outcome: definiteRejection ? "rejected" : "unknown",
            },
          });
        discardResponseBody(response);
        throw new ExecutionIssue("request", response.status);
      }
      accepted = true;
      attachedRunId = response.headers.get("X-QwenPaw-Run-Id") ?? expectedRunId;
      if (body && snapshot.submission)
        publish({
          submission: { ...snapshot.submission, outcome: "accepted" },
        });
      publish({
        connection: "connected",
        tracking: "active",
        runId: attachedRunId,
      });
      // Either publication can synchronously detach the page before a reader
      // takes ownership of the response.
      if (controller.signal.aborted) {
        discardResponseBody(response);
        return false;
      }
      const result = await consume(
        response,
        controller.signal,
        body ? "submit" : "resume",
      );
      if (!disposed && !controller.signal.aborted && !confirmedByHistory())
        publish({ tracking: result === "terminal" ? "settled" : "unresolved" });
      return true;
    } catch (error) {
      if (!disposed && !controller.signal.aborted && !confirmedByHistory()) {
        const submission = snapshot.submission;
        const encodingFailed =
          submission?.outcome === "submitting" &&
          error instanceof PayloadEncodingError;
        publish({
          error: encodingFailed ? new ExecutionIssue("payload") : error,
          ...(submission?.outcome === "submitting" ||
          submission?.outcome === "preparing"
            ? {
                submission: {
                  ...submission,
                  outcome:
                    submission.outcome === "preparing" || encodingFailed
                      ? ("rejected" as const)
                      : ("unknown" as const),
                },
              }
            : {}),
          // A failed resume can precede the first response on a newly opened chat.
          ...(!payload || accepted || snapshot.tracking === "active"
            ? { tracking: "unresolved" as const }
            : {}),
        });
      }
      return false;
    } finally {
      settleOpen();
      if (pendingOpen === opening) pendingOpen = undefined;
      lease.release();
      if (connection === controller) {
        connection = undefined;
        publish({ connection: "disconnected" });
        const issue = snapshot.error;
        const status =
          issue instanceof ExecutionIssue ? issue.status : undefined;
        if (
          (!payload || accepted) &&
          (!status || status === 408 || status >= 500)
        )
          scheduleRetry();
      }
    }
  }

  async function refreshStatus() {
    if (disposed) return;
    statusRequest?.abort();
    const controller = new AbortController();
    statusRequest = controller;
    try {
      const result = validateObservation(
        await transport.status(target, controller.signal),
      );
      if (statusRequest === controller && !controller.signal.aborted) {
        if (snapshot.tracking !== "unresolved")
          observedRunId = result.run_id ?? undefined;
        publish({
          observation: result.status,
          ...(snapshot.error instanceof ExecutionIssue &&
          (snapshot.error.reason === "status" ||
            (snapshot.error.reason === "busy" && result.status === "idle"))
            ? { error: undefined }
            : {}),
        });
      }
    } catch (cause) {
      if (statusRequest === controller && !controller.signal.aborted)
        publish({
          observation: "unknown",
          error:
            snapshot.error instanceof ExecutionIssue &&
            snapshot.error.reason === "busy"
              ? ExecutionIssue.statusFailure(cause)
              : snapshot.error ?? ExecutionIssue.statusFailure(cause),
        });
    } finally {
      if (statusRequest === controller) statusRequest = undefined;
    }
  }
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    submit: (
      payload: Record<string, unknown>,
      prepare?: SubmissionPreparation,
    ) => connect(payload, prepare),
    resume: () => connect(),
    confirmPersistedSubmission(requestId: string, terminal: boolean) {
      const submission = snapshot.submission;
      if (
        !submission ||
        trackedReceipt !== requestId ||
        submission.requestId !== requestId ||
        submission.outcome === "preparing" ||
        submission.outcome === "rejected"
      )
        return;
      if (terminal) cancelRetry();
      publish({
        ...(terminal ? { error: undefined } : {}),
        submission: { ...submission, outcome: "accepted" },
        tracking:
          terminal || snapshot.tracking === "settled"
            ? "settled"
            : snapshot.tracking === "active"
            ? "active"
            : "unresolved",
      });
    },
    async stop() {
      if (disposed || snapshot.stopping || connection?.signal.aborted)
        return false;
      const lease = begin("stop");
      if (!lease) return false;
      stopRequested = true;
      cancelRetry();
      const opening = pendingOpen;
      const clientId =
        target.channel === "console" ? trackedReceipt : undefined;
      const runAtClick =
        attachedRunId ?? (!clientId ? observedRunId : undefined);
      const dispatching = snapshot.submission?.outcome === "submitting";
      try {
        // Before dispatch only this page's preparation can be canceled.
        if (snapshot.submission?.outcome === "preparing") {
          connection?.abort();
          publish({
            submission: { ...snapshot.submission, outcome: "rejected" },
          });
          return true;
        }
        publish({ stopping: true, stopFailure: undefined });
        // A rejected or already completed submission has no remaining run to stop.
        await opening;
        // A queued stop is still local. The endpoint targets a chat, so a
        // detached owner must not stop a later visit's execution.
        if (disposed) return false;
        // A terminal receipt can arrive while either send or reconnect
        // is opening. A chat-level stop could now hit a later run.
        if (
          (dispatching && snapshot.submission?.outcome === "rejected") ||
          (opening && confirmedByHistory())
        )
          return false;
        const runId = runAtClick ?? attachedRunId;
        if (!runId && !clientId) {
          await refreshStatus();
          publish({ stopFailure: {} });
          return false;
        }
        const result = runId
          ? await transport.stop(target, runId)
          : await transport.stop(target, undefined, clientId);
        // A stop acknowledgment is not evidence that a particular turn settled.
        const stopped = result?.stopped === true;
        publish({
          toolScopeIncomplete: result?.tool_scope_incomplete === true,
          stopFailure: stopped ? undefined : {},
        });
        return stopped;
      } catch (error) {
        publish({ stopFailure: { error } });
        return false;
      } finally {
        lease.release();
        publish({ stopping: false });
      }
    },
    refreshStatus,
    dispose() {
      disposed = true;
      cancelRetry();
      connection?.abort();
      statusRequest?.abort();
      listeners.clear();
    },
  };
}
