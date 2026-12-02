import { useCallback, useEffect, useRef } from "react";
import { request, ApiError } from "../../api/request";
import { useSteerStore } from "../../stores/steerStore";
import {
  sessionSwitch,
  useSessionSwitchStore,
} from "../../stores/sessionSwitchStore";
import i18n from "../../i18n";
import type { SteerContent, SteerReceipt } from "./steerTimeline";

interface Status {
  scope: string;
  turn_id: string | null;
  needs_sync: boolean;
  receipts: SteerReceipt[];
}
interface Pending {
  scope: string;
  receipt: SteerReceipt;
}

// Older Console versions saved a manual steer whose POST was not acknowledged.
function pendingInput(visit: string): Pending | undefined {
  try {
    return (
      JSON.parse(sessionStorage.getItem(`qwenpaw-steer:${visit}`) || "null") ||
      undefined
    );
  } catch {
    return undefined;
  }
}

function clearPendingInput(visit: string, id: string) {
  if (pendingInput(visit)?.receipt.client_message_id === id)
    sessionStorage.removeItem(`qwenpaw-steer:${visit}`);
}

export function useSteerReceipts(
  chatId: string | undefined,
  agentId: string,
  enabled: boolean,
  running = false,
) {
  const visit = `${agentId}:${chatId || ""}`;
  const currentVisit = useRef(visit);
  currentVisit.current = visit;
  const mounted = useRef(true);
  const syncing = useRef(new Map<string, number>());
  const scope = useRef<string>();
  const active = useRef(running);
  active.current = running;
  const wakePoll = useRef(() => {});
  const refresh = useCallback(
    async (turnId?: string): Promise<Status | null> => {
      if (!chatId || !enabled) return null;
      const query = turnId ? `?turn_id=${encodeURIComponent(turnId)}` : "";
      const result = await request<Status>(
        `/chats/${encodeURIComponent(chatId)}/steer${query}`,
        {
          headers: { "X-Agent-Id": agentId },
          signal: AbortSignal.timeout(10000),
        },
      );
      if (currentVisit.current !== visit || !mounted.current) return result;
      for (const receipt of result.receipts) {
        const key = `${result.scope}:${receipt.client_message_id}`;
        if (receipt.status === "applied" && !receipt.message) {
          const attempts = (syncing.current.get(key) || 0) + 1;
          syncing.current.set(key, attempts);
          if (attempts >= 2) receipt.status = "sync_failed";
        } else syncing.current.delete(key);
      }
      scope.current = result.scope;
      if (!useSteerStore.getState().retry[result.scope]) {
        useSteerStore.getState().bindRetry(result.scope, async (targetTurn) => {
          syncing.current.clear();
          const restored = await refresh(targetTurn);
          wakePoll.current();
          return restored;
        });
      }
      useSteerStore.getState().merge(result.scope, result.receipts);
      const pending = pendingInput(visit);
      if (
        pending?.scope === result.scope &&
        (turnId || result.turn_id) === pending.receipt.turn_id &&
        !result.receipts.some(
          (r) => r.client_message_id === pending.receipt.client_message_id,
        )
      ) {
        useSteerStore
          .getState()
          .merge(result.scope, [{ ...pending.receipt, status: "unknown" }]);
      }
      return result;
    },
    [chatId, agentId, enabled, visit],
  );
  useEffect(() => {
    mounted.current = true;
    if (!enabled || !chatId) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let polling = false;
    let initialPending = pendingInput(visit);
    const needsReceipt = (receipt: SteerReceipt) =>
      receipt.status === "accepted" ||
      receipt.status === "submitting" ||
      (receipt.status === "applied" &&
        !receipt.message &&
        syncing.current.has(`${scope.current}:${receipt.client_message_id}`));

    const poll = async () => {
      if (polling || stopped) return;
      polling = true;
      clearTimeout(timer);
      let needsSync = true;
      try {
        const unresolved = (
          useSteerStore.getState().receipts[scope.current || ""] || []
        ).find(needsReceipt);
        const status = await refresh(
          initialPending?.receipt.turn_id || unresolved?.turn_id,
        );
        initialPending = undefined;
        if (stopped || currentVisit.current !== visit) return;
        // A legacy draft keeps its original identity until its next submission.
        // Its unknown receipt alone need not keep an idle chat polling.
        const unsettled = (
          useSteerStore.getState().receipts[scope.current || ""] || []
        ).some(needsReceipt);
        needsSync = Boolean(status?.needs_sync || active.current || unsettled);
      } catch {
        // Keep retrying uncertain results without discarding the input identity.
      } finally {
        polling = false;
      }
      if (!stopped && needsSync) wakePoll.current();
    };
    wakePoll.current = () => {
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(poll, 1500);
    };
    const hint = useSteerStore.getState().historySync[visit];
    if (hint) {
      scope.current = hint.scope;
      useSteerStore.getState().bindRetry(hint.scope, async (turnId) => {
        const result = await refresh(turnId);
        if (result?.needs_sync || pendingInput(visit)) wakePoll.current();
        return result;
      });
    }
    if (!hint || hint.needs_sync || active.current || pendingInput(visit))
      void poll();
    const unsubscribe = useSteerStore.subscribe((state, previous) => {
      const hint = state.historySync[visit];
      if (hint && hint !== previous.historySync[visit]) {
        scope.current = hint.scope;
        if (hint.needs_sync) wakePoll.current();
      }
      const receipts = state.receipts[scope.current || ""];
      if (
        receipts !== previous.receipts[scope.current || ""] &&
        receipts?.some(needsReceipt)
      )
        wakePoll.current();
    });
    const onFocus = () => void poll();
    window.addEventListener("focus", onFocus);
    return () => {
      stopped = true;
      unsubscribe();
      mounted.current = false;
      clearTimeout(timer);
      window.removeEventListener("focus", onFocus);
      if (scope.current) useSteerStore.getState().bindRetry(scope.current);
    };
  }, [refresh, enabled, chatId, visit]);
  const wasRunning = useRef(running);
  useEffect(() => {
    if (enabled && running !== wasRunning.current) wakePoll.current();
    wasRunning.current = running;
  }, [enabled, running]);

  // New inputs always use session admission. Only a saved legacy submission
  // may retry the old endpoint, with its original turn and idempotency key.
  return useCallback(
    (content: SteerContent): Promise<boolean> | undefined => {
      const previous = enabled && chatId ? pendingInput(visit) : undefined;
      if (!previous) return;
      const switchVersion = useSessionSwitchStore.getState().version;
      if (!sessionSwitch.canSubmit(switchVersion)) return;
      const { receipt } = previous;
      const sameInput =
        JSON.stringify(receipt.content) === JSON.stringify(content);
      return (async () => {
        const status = await refresh(receipt.turn_id);
        if (!sessionSwitch.canSubmit(switchVersion)) return false;
        if (!mounted.current || currentVisit.current !== visit)
          throw new Error(i18n.t("chat.steer.statusUnknown"));
        if (!status || status.scope !== previous.scope)
          throw new Error(i18n.t("chat.steer.resolvePrevious"));
        let known = status.receipts.find(
          (item) => item.client_message_id === receipt.client_message_id,
        );
        if (!known) {
          if (!sameInput && status.turn_id === receipt.turn_id)
            throw new Error(i18n.t("chat.steer.resolvePrevious"));
          try {
            known = await request<SteerReceipt>(
              `/chats/${encodeURIComponent(chatId!)}/steer`,
              {
                method: "POST",
                signal: AbortSignal.timeout(10000),
                headers: { "X-Agent-Id": agentId },
                body: JSON.stringify({
                  turn_id: receipt.turn_id,
                  client_message_id: receipt.client_message_id,
                  content: receipt.content,
                }),
              },
            );
          } catch (error) {
            if (
              !(error instanceof ApiError) ||
              error.status < 400 ||
              error.status >= 500
            )
              throw error;
            known = { ...receipt, status: "failed", reason: error.message };
          }
          useSteerStore.getState().merge(previous.scope, [known]);
          if (currentVisit.current === visit && mounted.current)
            wakePoll.current();
        }
        clearPendingInput(visit, receipt.client_message_id);
        if (sameInput && known.status === "failed")
          throw new Error(i18n.t("chat.steer.failed"));
        return sameInput;
      })();
    },
    [agentId, chatId, enabled, refresh, visit],
  );
}
