import { ExecutionIssue } from "./executionIssue";
import { chatApi } from "../../../api/modules/chat";
import { createClientMessageId } from "../../../utils/clientMessageId";
import type { ConversationRow } from "../domain/conversationRows";
import { draftKey, queueAttempt } from "../domain/inputDraft";
import { conversationActivity } from "../../conversation-host/activityGate";
import type { SubmissionPreparation } from "./execution";
import { createConversationAttachments } from "./attachments";
import { createConversationRuntime } from "./conversation";
import { createConversationDraft, createConversationFork } from "./creation";
import { submitForComposer, type SubmissionOutcome } from "./submissionReceipt";
import type { ConversationSession } from "../transport/execution";
import type { ChatUserMessage } from "../../../api/types/chat";
import { navigationRowKey, type NavigationItem } from "../domain/navigation";

export type ConversationTarget =
  | { kind: "new"; agentId: string; draftId: string }
  | { kind: "chat"; session: ConversationSession };

export function conversationTargetKey(target: ConversationTarget): string {
  return target.kind === "new"
    ? JSON.stringify(["new", target.agentId, target.draftId])
    : JSON.stringify([
        "chat",
        target.session.agentId,
        target.session.chatId,
        target.session.runtimeSessionId,
        target.session.userId,
        target.session.channel,
      ]);
}

/** One frontend visit, including the transition from draft to confirmed chat. */
export function createConversationActivation(
  target: ConversationTarget,
  dependencies: {
    createRuntime?: typeof createConversationRuntime;
    createDraft?: typeof createConversationDraft;
  } = {},
) {
  const originalKey = conversationTargetKey(target);
  const settingsId =
    target.kind === "new"
      ? `conversation-next:${target.draftId}`
      : `conversation-next:${target.session.chatId}`;
  const agentId =
    target.kind === "new" ? target.agentId : target.session.agentId;
  const makeRuntime = dependencies.createRuntime ?? createConversationRuntime;
  let session =
    target.kind === "chat" ? Object.freeze({ ...target.session }) : undefined;
  let runtime = session ? makeRuntime(session) : undefined;
  const draft =
    target.kind === "new"
      ? (dependencies.createDraft ?? createConversationDraft)(agentId)
      : undefined;
  const attachments = createConversationAttachments({
    getScope: () => ({ agentId, chatId: session?.chatId ?? "" }),
  });
  const listeners = new Set<() => void>();
  let disposed = false;
  let releaseStartupWait: (() => void) | undefined;
  const copyRequests = new Set<AbortController>();
  let fork: ReturnType<typeof createConversationFork> | undefined;
  const forkFor = (row: ConversationRow) => {
    if (
      disposed ||
      !session ||
      row.kind !== "response" ||
      !row.turnId ||
      !row.records.length ||
      row.records.some(
        (record) =>
          record.scope.agentId !== agentId ||
          record.scope.chatId !== session!.chatId,
      )
    )
      throw new Error("Conversation changed before forking");
    fork ??= createConversationFork({ agentId, chatId: session.chatId });
    return { controller: fork, turnId: row.turnId };
  };
  let submitting = false;
  let admitting = false;
  let error: unknown;
  const inputBlocked = () => {
    const current = runtime?.read.getSnapshot();
    return Boolean(
      disposed ||
        submitting ||
        admitting ||
        draft?.getSnapshot().outcome === "unknown" ||
        current?.steer.pending ||
        current?.steer.submitting ||
        current?.execution.stopping ||
        current?.execution.tracking === "unresolved" ||
        current?.execution.submission?.outcome === "unknown",
    );
  };
  const derive = () => ({
    settingsId,
    session,
    conversation: runtime?.read.getSnapshot(),
    backgroundTasks: runtime?.backgroundTasks,
    toolControl: runtime?.toolControl,
    creation: draft?.getSnapshot(),
    attachments: attachments.getSnapshot(),
    submitting: submitting || admitting,
    inputBlocked: inputBlocked(),
    error,
  });
  let snapshot = derive();
  const publish = () => {
    if (disposed) return;
    snapshot = derive();
    listeners.forEach((listener) => listener());
  };
  let unsubscribeRuntime = runtime?.read.subscribe(publish);
  const unsubscribeDraft = draft?.subscribe(publish);
  const unsubscribeAttachments = attachments.subscribe(publish);
  async function submit(
    payload: Record<string, unknown>,
    name: string,
    prepare?: SubmissionPreparation,
  ): Promise<{ outcome: SubmissionOutcome }> {
    if (disposed || submitting) return { outcome: "rejected" };
    if (
      conversationActivity.hasPendingSettings({
        agentId,
        chatId: session?.chatId ?? "",
      })
    )
      return { outcome: "rejected" };
    const frozen = structuredClone(payload);
    submitting = true;
    error = undefined;
    publish();
    try {
      if (!runtime && draft) {
        const chat = await draft.ensure(name);
        if (disposed) return { outcome: "rejected" };
        session = Object.freeze({
          agentId,
          chatId: chat.id,
          runtimeSessionId: chat.session_id,
          userId: chat.user_id,
          channel: chat.channel,
        });
        runtime = makeRuntime(session);
        unsubscribeRuntime = runtime.read.subscribe(publish);
        publish();
      }
      if (!runtime || disposed) return { outcome: "rejected" };
      return await submitForComposer(runtime, frozen, prepare);
    } catch (cause) {
      // Creation never dispatches an execution, so its failure keeps the input.
      error = cause;
      publish();
      return { outcome: "rejected" };
    } finally {
      submitting = false;
      publish();
    }
  }
  let recovering = false;
  async function recoverStartup(
    owner: ReturnType<typeof createConversationRuntime>,
    retry = false,
  ) {
    if (disposed || recovering || admitting || submitting) return;
    recovering = true;
    try {
      if (retry) {
        await owner.refreshStatus();
        if (
          !disposed &&
          error instanceof ExecutionIssue &&
          error.reason === "status" &&
          owner.read.getSnapshot().execution.observation !== "unknown"
        ) {
          error = undefined;
          publish();
        }
      }
      while (!disposed && !admitting && !submitting) {
        const run = owner.read.getSnapshot().execution;
        if (
          run.observation !== "running" ||
          run.tracking !== "none" ||
          run.connection !== "disconnected" ||
          run.stopping ||
          run.submission
        )
          return;
        if (!conversationActivity.isFrozen()) {
          await owner.resume();
          return;
        }
        // A switch check can outlast both startup reads. Wait for its release,
        // then verify the run again before opening a stream on the same visit.
        await new Promise<void>((resolve) => {
          const unsubscribe = conversationActivity.subscribe(() => {
            if (!conversationActivity.isFrozen()) release();
          });
          const release = () => {
            unsubscribe();
            releaseStartupWait = undefined;
            resolve();
          };
          releaseStartupWait = release;
        });
        if (disposed || admitting || submitting) return;
        if (!conversationActivity.isFrozen()) await owner.refreshStatus();
      }
    } finally {
      recovering = false;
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
    matches(candidate: ConversationTarget) {
      return (
        !disposed &&
        (conversationTargetKey(candidate) === originalKey ||
          Boolean(
            session &&
              candidate.kind === "chat" &&
              conversationTargetKey(candidate) ===
                conversationTargetKey({ kind: "chat", session }),
          ))
      );
    },
    async start() {
      if (!runtime || disposed) return;
      await Promise.all([runtime.read.refresh(), runtime.refreshStatus()]);
      await recoverStartup(runtime);
    },
    async submitInput(
      text: string,
      attachmentIds: readonly string[],
      native: boolean,
      prepared: {
        text: string;
        prepare?: SubmissionPreparation;
        requireIdle?: boolean;
        approvalLevel?: string;
      },
    ): Promise<{ outcome: SubmissionOutcome; steered: boolean }> {
      if (inputBlocked()) return { outcome: "rejected", steered: false };
      const before = runtime?.read.getSnapshot();
      const ids = [...attachmentIds];
      const files = attachments.capture(ids);
      const scope = { agentId, chatId: session?.chatId ?? "" };
      if (
        conversationActivity
          .getOperations(scope)
          .some((operation) => operation !== "upload")
      )
        return { outcome: "rejected", steered: false };
      const lease = conversationActivity.begin(scope, "prepare");
      if (!lease) return { outcome: "rejected", steered: false };
      admitting = true;
      error = undefined;
      publish();
      let steered = false;
      try {
        if (native && runtime) {
          steered =
            before?.execution.tracking === "active" ||
            before?.execution.connection !== "disconnected";
          if (!steered) {
            await runtime.refreshStatus();
            if (disposed) return { outcome: "rejected", steered: false };
            const latest = runtime.read.getSnapshot().execution;
            if (latest.observation === "unknown")
              throw new ExecutionIssue("status");
            steered =
              latest.observation === "running" || latest.tracking === "active";
          }
        }
        if (steered && session?.channel !== "console")
          throw new ExecutionIssue("busy");
        if (steered && prepared.requireIdle)
          throw new Error("Context management requires an idle conversation");
        if (disposed) return { outcome: "rejected", steered };
        const body = (value: string) => [
          ...(value ? [{ type: "text", text: value }] : []),
          ...files,
        ];
        // Dispatch synchronously after releasing our admission lease; the selected path takes its own lease.
        lease.release();
        const result =
          steered && runtime
            ? await runtime.steer(body(text), before?.steer.status, {
                intent: "auto",
                approvalLevel: prepared.approvalLevel,
              })
            : await submit(
                { input: [{ role: "user", content: body(prepared.text) }] },
                prepared.text,
                prepared.prepare,
              );
        attachments.settle(ids, result.outcome);
        if (
          steered &&
          runtime?.read.getSnapshot().steer.queuedId ===
            before?.steer.queuedId &&
          result.outcome === "accepted" &&
          !disposed &&
          runtime?.read.getSnapshot().execution.connection === "disconnected"
        )
          void runtime.resume();
        return { ...result, steered };
      } catch (cause) {
        error = cause;
        return { outcome: "rejected", steered };
      } finally {
        lease.release();
        admitting = false;
        publish();
      }
    },
    async enqueueInput(
      text: string,
      attachmentIds: readonly string[],
      approvalLevel?: string,
    ): Promise<{ outcome: SubmissionOutcome; queuedId?: string }> {
      if (!session || session.channel !== "console" || inputBlocked())
        return { outcome: "rejected" };
      const owner = session;
      const lease = conversationActivity.begin(owner, "prepare");
      if (!lease) return { outcome: "rejected" };
      admitting = true;
      publish();
      try {
        const files = attachments.capture(attachmentIds);
        const content = [
          ...(text.trim() ? [{ type: "text", text }] : []),
          ...files,
        ];
        // Approval settings may still be loading when the draft reappears.
        const attempt = queueAttempt(
          draftKey(owner.agentId, owner.chatId, ""),
          text,
          files,
        );
        const previous = attempt.previous;
        const inputId = previous ?? createClientMessageId();
        const known = previous
          ? (
              await chatApi.getInputReceipts(
                owner.chatId,
                [previous],
                owner.agentId,
              )
            )[0]
          : null;
        if (disposed) return { outcome: "rejected" };
        attempt.remember(inputId);
        const receipt =
          known ??
          (await chatApi.submitChatInput(
            owner.chatId,
            inputId,
            content,
            owner.agentId,
            { intent: "follow_up", approvalLevel },
          ));
        if (receipt.disposition === "accepted_pending")
          throw new Error(receipt.reason || "Queue submission is unconfirmed");
        if (
          (receipt.disposition !== "followup_queued" &&
            receipt.disposition !== "started") ||
          !["pending", "paused", "claimed", "applied", "completed"].includes(
            receipt.status,
          )
        ) {
          if (!disposed) attempt.forget(inputId);
          throw new Error(receipt.reason || "Queue submission was rejected");
        }
        if (!disposed) {
          attempt.confirm(inputId);
          attachments.settle(attachmentIds, "accepted");
          if (
            receipt.disposition === "started" &&
            runtime?.read.getSnapshot().execution.connection === "disconnected"
          ) {
            void runtime.resume();
            return { outcome: "accepted" };
          }
        }
        return { outcome: "accepted", queuedId: inputId };
      } finally {
        lease.release();
        admitting = false;
        publish();
      }
    },
    refreshSteer: () => runtime?.refreshSteer(),
    releasePending: (id: string, restore?: (text: string) => boolean) =>
      runtime?.releasePending(id, restore),
    async loadCopyText(row: ConversationRow, signal?: AbortSignal) {
      signal?.throwIfAborted();
      if (
        disposed ||
        !session ||
        row.records.some(
          (record) =>
            record.scope.agentId !== agentId ||
            record.scope.chatId !== session!.chatId,
        )
      )
        throw new Error("Conversation changed before copying");
      const controller = new AbortController();
      const abort = () => controller.abort();
      signal?.addEventListener("abort", abort, { once: true });
      copyRequests.add(controller);
      try {
        const { readCompleteCopyText } = await import(
          "../transport/copyHistory"
        );
        controller.signal.throwIfAborted();
        return await readCompleteCopyText(row, controller.signal);
      } finally {
        signal?.removeEventListener("abort", abort);
        copyRequests.delete(controller);
      }
    },
    checkFork(row: ConversationRow, signal?: AbortSignal) {
      const { controller, turnId } = forkFor(row);
      return controller.check(turnId, signal);
    },
    fork(row: ConversationRow) {
      const { controller, turnId } = forkFor(row);
      return controller.create(turnId);
    },
    addFile: attachments.add,
    importUploadedFiles: attachments.importUploaded,
    removeAttachment: attachments.remove,
    retryAttachment: attachments.retry,
    loadOlder: () => runtime?.read.loadOlder(),
    loadNewer: () => runtime?.read.loadNewer(),
    seek: (item: ChatUserMessage, nearby = false) =>
      runtime?.read.seek(item, nearby),
    async locateLatest(item: NavigationItem) {
      const current = runtime;
      if (
        !current ||
        !(await current.read.returnToLatest()) ||
        disposed ||
        current !== runtime
      )
        return;
      return navigationRowKey(item, current.read.getSnapshot().records);
    },
    cancelNavigation: (includePaging = false) =>
      runtime?.read.cancelNavigation(includePaging),
    async refresh() {
      const current = runtime;
      if (!current || disposed) return false;
      const run = current.read.getSnapshot().execution;
      const issue = run.error;
      if (
        issue instanceof ExecutionIssue &&
        issue.reason === "status" &&
        !conversationActivity.isFrozen()
      )
        void recoverStartup(current, true);
      else if (
        run.observation === "running" &&
        run.connection === "disconnected" &&
        !run.stopping &&
        !submitting &&
        !admitting &&
        !recovering &&
        !conversationActivity.isFrozen()
      )
        void current.refreshStatus();
      await current.read.refresh();
      return (
        !disposed &&
        current === runtime &&
        !current.read.getSnapshot().history.hasNewer &&
        current.read.getSnapshot().history.phase === "ready"
      );
    },
    resume: () => runtime?.resume(),
    stop: () => runtime?.stop(),
    dispose() {
      disposed = true;
      releaseStartupWait?.();
      copyRequests.forEach((controller) => controller.abort());
      copyRequests.clear();
      unsubscribeRuntime?.();
      unsubscribeDraft?.();
      unsubscribeAttachments();
      attachments.dispose();
      fork?.dispose();
      draft?.dispose();
      runtime?.dispose();
      listeners.clear();
    },
  };
}
