import type { IAgentScopeRuntimeWebUIRef } from "@agentscope-ai/chat";
import type { LocalSwitchBlocker } from "./prepareVersionSwitch";

/** State observation only; the original sender remains the owner of its draft. */
export function createLegacyComposerObservation(visit: string) {
  let ready = false;
  let text = "";
  let loading = false;
  let revision = 0;
  let attachmentAttempted = false;
  let editing = false;
  let executionReady = false;
  let retryExecutionLookup: (() => Promise<void>) | undefined;
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((listener) => listener());
  let executionBlocker: LocalSwitchBlocker | undefined;
  let requiresRunResolution = false;
  const isReady = () =>
    ready && executionReady && executionBlocker !== "unresolved-submission";
  return {
    visit,
    isReady,
    subscribeReady(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    attachmentAttempted() {
      attachmentAttempted = true;
      revision += 1;
    },
    setEditing(value: boolean) {
      editing = value;
    },
    observeExecution(
      controller: Pick<
        IAgentScopeRuntimeWebUIRef["execution"],
        "subscribe" | "getActiveRun"
      >,
      sessionId: string,
    ) {
      let active = true;
      // The SDK publishes all runs, but lookup returns only one handle.
      // Terminal events retire their own run, never a concurrent submission.
      const runs = new Map<string, "running" | "unknown" | "disconnected">();
      const unbound = new Set<string>();
      let observedDuringLookup: Set<string> | undefined;
      executionReady = false;
      retryExecutionLookup = undefined;
      notify();
      const update = () => {
        const wasReady = isReady();
        executionReady = !observedDuringLookup && !retryExecutionLookup;
        const states = new Set(runs.values());
        requiresRunResolution = states.has("disconnected");
        executionBlocker = states.has("running")
          ? "running"
          : states.size
          ? "unresolved-submission"
          : undefined;
        if (wasReady !== isReady()) notify();
      };
      const classify = (runId: string, state: string, acceptance?: string) => {
        if (state === "disconnected" && acceptance !== "unknown")
          runs.set(runId, "disconnected");
        else if (
          !["completed", "failed", "canceled", "disconnected"].includes(state)
        )
          runs.set(runId, "running");
        else if (acceptance === "unknown") runs.set(runId, "unknown");
        else runs.delete(runId);
        if (!runs.has(runId)) unbound.delete(runId);
        update();
      };
      const lookup = async () => {
        if (!active || observedDuringLookup) return;
        retryExecutionLookup = undefined;
        observedDuringLookup = new Set();
        try {
          const run = await controller.getActiveRun(sessionId);
          if (!active) return;
          const unseen = run && !observedDuringLookup.has(run.runId);
          observedDuringLookup = undefined;
          if (unseen) classify(run.runId, run.getState());
          else update();
        } catch {
          if (!active) return;
          // A failed SDK read says nothing about submission acceptance.
          observedDuringLookup = undefined;
          retryExecutionLookup = lookup;
          update();
        }
      };
      const unsubscribe = controller.subscribe((event) => {
        if (!active) return;
        const { runId, state, backendAcceptance } = event;
        if (event.sessionId && event.sessionId !== sessionId) {
          // A new SDK run can publish preparing before resolving its session.
          if (unbound.delete(runId)) {
            runs.delete(runId);
            update();
          }
          return;
        }
        if (event.sessionId) unbound.delete(runId);
        else if (!runs.has(runId)) unbound.add(runId);
        observedDuringLookup?.add(runId);
        classify(runId, state, backendAcceptance);
      });
      void lookup();
      return () => {
        active = false;
        retryExecutionLookup = undefined;
        unsubscribe();
        executionReady = false;
        notify();
      };
    },
    input(value: string, busy: boolean) {
      const changed = !ready;
      ready = true;
      if (value !== text) revision += 1;
      text = value;
      loading = busy;
      if (changed) notify();
    },
    detachInput() {
      ready = false;
      notify();
    },
    read() {
      return {
        ready,
        loading,
        executionReady,
        retryExecutionLookup,
        executionBlocker,
        requiresRunResolution,
        editing,
        possibleAttachments: attachmentAttempted,
        hasUnsentContent: Boolean(text.trim() || attachmentAttempted),
        contentRevision: revision,
      };
    },
  };
}
export type LegacyComposerObservation = ReturnType<
  typeof createLegacyComposerObservation
>;
