import { useEffect } from "react";
import type { createConversationActivation } from "../runtime/activation";

/** Main-chat receipt reconciliation; never mounted by a read-only viewer. */
export function useSteerSync(
  activation: ReturnType<typeof createConversationActivation>,
  enabled: boolean,
  chatId?: string,
) {
  useEffect(() => {
    if (!enabled || !chatId) return;
    let stopped = false;
    let polling = false;
    let failures = 0;
    let idleAttempts = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      if (stopped || timer !== undefined) return;
      timer = setTimeout(() => {
        timer = undefined;
        void poll();
      }, 1500);
    };
    const poll = async () => {
      if (stopped || polling) return;
      polling = true;
      try {
        const result = await activation.refreshSteer();
        if (stopped) return;
        failures = result ? 0 : failures + 1;
        const current = activation.getSnapshot().conversation;
        const busy =
          current?.execution.tracking === "active" ||
          (current && current.execution.connection !== "disconnected");
        idleAttempts = busy ? 0 : idleAttempts + 1;
        const unsettled =
          current?.steer.pending ||
          current?.steer.receipts.some(
            (receipt) =>
              receipt.status === "accepted" ||
              receipt.status === "unknown" ||
              (receipt.status === "applied" && !receipt.message),
          );
        if (
          failures < 3 &&
          (busy || idleAttempts < 3) &&
          (busy || result?.needs_sync || unsettled)
        )
          schedule();
      } finally {
        polling = false;
      }
    };
    let previous = "";
    const unsubscribe = activation.subscribe(() => {
      const current = activation.getSnapshot().conversation;
      const key = JSON.stringify([
        current?.execution.connection,
        current?.steer.submitting,
        current?.steer.pending?.receipt.client_message_id,
      ]);
      if (key !== previous) {
        previous = key;
        failures = 0;
        idleAttempts = 0;
        if (!polling) schedule();
      }
    });
    const focus = () => {
      failures = 0;
      idleAttempts = 0;
      clearTimeout(timer);
      timer = undefined;
      void poll();
    };
    window.addEventListener("focus", focus);
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
      unsubscribe();
      window.removeEventListener("focus", focus);
    };
  }, [activation, enabled, chatId]);
}
