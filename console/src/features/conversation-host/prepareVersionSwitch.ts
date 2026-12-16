import type {
  ConversationScope,
  SwitchPermit,
  createActivityGate,
} from "./activityGate";

export type LocalSwitchBlocker =
  | "composing"
  | "running"
  | "unresolved-submission"
  | "uploading"
  | "recording"
  | "editing-attachment"
  | "session-transition";

export interface LocalSwitchState {
  blocker?: LocalSwitchBlocker;
  retryExecutionLookup?: () => Promise<void>;
  hasUnsentContent: boolean;
  /** Changes whenever the content covered by a discard confirmation changes. */
  contentRevision: number;
  /** Legacy SDK cannot reliably report attachment removal. */
  possibleAttachments?: boolean;
  hasUnsavedFiles?: boolean;
  workspaceRevision?: number;
  /** Only a finished, disconnected ordinary execution may be abandoned. */
  canAbandonTracking?: boolean;
}

type SwitchInterruption =
  | {
      status: "blocked";
      reason:
        | LocalSwitchBlocker
        | "busy"
        | "status-unavailable"
        | "content-changed";
    }
  | { status: "canceled" };

export type SwitchCheckResult =
  | SwitchInterruption
  | {
      status: "ready";
      permit: SwitchPermit;
      recheck: () => SwitchInterruption | undefined;
    };

interface SwitchCheckOptions {
  gate: ReturnType<typeof createActivityGate>;
  scope: ConversationScope;
  signal: AbortSignal;
  isCurrent(): boolean;
  readLocal(): LocalSwitchState;
  readStatus(
    scope: ConversationScope,
    signal: AbortSignal,
  ): Promise<"idle" | "running">;
  confirmDiscard(signal: AbortSignal): Promise<boolean>;
  confirmAbandon?(signal: AbortSignal): Promise<boolean>;
}

/** No data transfer or unmounting. The caller owns the returned permit. */
export async function prepareVersionSwitch({
  gate,
  scope,
  signal,
  isCurrent,
  readLocal,
  readStatus,
  confirmDiscard,
  confirmAbandon,
}: SwitchCheckOptions): Promise<SwitchCheckResult> {
  if (signal.aborted || !isCurrent()) return { status: "canceled" };
  const capturedScope = { ...scope };
  const lease = gate.tryFreeze(capturedScope);
  if (!lease) return { status: "blocked", reason: "busy" };

  let retained = false;
  const release = () => {
    signal.removeEventListener("abort", release);
    lease.release();
  };
  signal.addEventListener("abort", release, { once: true });
  const current = () => !signal.aborted && lease.isCurrent() && isCurrent();
  const wait = async <T>(operation: Promise<T>): Promise<T> => {
    let onAbort: () => void = () => {};
    try {
      return await Promise.race([
        operation,
        new Promise<never>((_, reject) => {
          onAbort = () =>
            reject(new DOMException("Switch canceled", "AbortError"));
          signal.addEventListener("abort", onAbort, { once: true });
          if (signal.aborted) onAbort();
        }),
      ]);
    } finally {
      signal.removeEventListener("abort", onAbort);
    }
  };

  try {
    // Freezing synchronously notifies observers that can replace this page.
    if (!current()) return { status: "canceled" };
    let local = readLocal();
    if (
      !confirmAbandon &&
      local.blocker === "session-transition" &&
      local.retryExecutionLookup
    ) {
      await wait(local.retryExecutionLookup());
      if (!current()) return { status: "canceled" };
      local = readLocal();
    }
    const abandoning = Boolean(
      confirmAbandon &&
        capturedScope.chatId &&
        local.blocker === "unresolved-submission" &&
        local.canAbandonTracking,
    );
    const blocker = (state: LocalSwitchState) =>
      abandoning &&
      state.canAbandonTracking &&
      state.blocker === "unresolved-submission"
        ? undefined
        : state.blocker;
    const initialBlocker = blocker(local);
    if (initialBlocker) return { status: "blocked", reason: initialBlocker };
    // History can settle the submission while the separate exit is visible.
    // A stale exit must never become an ordinary switch without confirmation.
    if (confirmAbandon && !abandoning) return { status: "canceled" };
    let confirmedRevision: number | undefined;
    let confirmedWorkspaceRevision: number | undefined;
    if (abandoning) {
      const status = await wait(readStatus(capturedScope, signal));
      if (!current()) return { status: "canceled" };
      if (status !== "idle")
        return {
          status: "blocked",
          reason: status === "running" ? "running" : "status-unavailable",
        };
      local = readLocal();
      const beforeConfirm = blocker(local);
      if (beforeConfirm) return { status: "blocked", reason: beforeConfirm };
      if (local.blocker !== "unresolved-submission")
        return { status: "canceled" };
      const revision = local.contentRevision;
      const workspaceRevision = local.workspaceRevision;
      if (!(await wait(confirmAbandon!(signal))) || !current())
        return { status: "canceled" };
      confirmedRevision = revision;
      confirmedWorkspaceRevision = workspaceRevision;
    } else if (local.hasUnsentContent || local.hasUnsavedFiles) {
      const revision = local.contentRevision;
      const workspaceRevision = local.workspaceRevision;
      if (!(await wait(confirmDiscard(signal))) || !current()) {
        return { status: "canceled" };
      }
      confirmedRevision = revision;
      confirmedWorkspaceRevision = workspaceRevision;
    }
    // The host also checks synchronously when it receives the async result.
    // Once the old page unmounts, only permit ownership can still be checked.
    const recheck = (): SwitchInterruption | undefined => {
      if (!current()) return { status: "canceled" };
      let state: LocalSwitchState;
      try {
        state = readLocal();
      } catch {
        return { status: "blocked", reason: "status-unavailable" };
      }
      if (!current()) return { status: "canceled" };
      const reason = blocker(state);
      if (reason) return { status: "blocked", reason };
      if (abandoning && state.blocker !== "unresolved-submission")
        return { status: "canceled" };
      if (
        (state.hasUnsentContent &&
          state.contentRevision !== confirmedRevision) ||
        (state.hasUnsavedFiles &&
          (confirmedWorkspaceRevision === undefined ||
            state.workspaceRevision !== confirmedWorkspaceRevision))
      ) {
        return { status: "blocked", reason: "content-changed" };
      }
    };
    const beforeStatus = recheck();
    if (beforeStatus) return beforeStatus;

    // An empty chatId denotes the current uncreated composer, not a backend ID.
    if (capturedScope.chatId) {
      const status = await wait(readStatus(capturedScope, signal));
      if (!current()) return { status: "canceled" };
      if (status === "running") return { status: "blocked", reason: "running" };
      if (status !== "idle")
        return { status: "blocked", reason: "status-unavailable" };
    }

    const afterStatus = recheck();
    if (afterStatus) return afterStatus;
    retained = true;
    return {
      status: "ready",
      permit: { isCurrent: current, release },
      recheck,
    };
  } catch {
    return current()
      ? { status: "blocked", reason: "status-unavailable" }
      : { status: "canceled" };
  } finally {
    if (!retained) release();
  }
}
