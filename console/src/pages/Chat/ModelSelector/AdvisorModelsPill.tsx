import { useMemo } from "react";
import { useSyncAdvisorMode } from "@/stores/useSyncAdvisorMode";

import { slotKey, type Slot } from "@/api/modules/advisorMode";
import { useAdvisorMode } from "@/stores/advisorModeStore";
import { ADVISOR_LOOP_MODE_ID } from "@/constants/loopMode";
import { useLoopStore } from "@/stores/loopStore";
import { useEligibleProviders } from "./useEligibleProviders";

/** Whether the current chat is an Advisor conversation (running, or a new
 * one with Advisor picked in the composer). */
export function useIsAdvisorConversation(): boolean {
  return useLoopStore(
    (s) =>
      (s.sessionState !== "idle" &&
        s.activeMode?.id === ADVISOR_LOOP_MODE_ID) ||
      s.selectedModeId === ADVISOR_LOOP_MODE_ID,
  );
}

/** The pair an Advisor conversation runs on, as "advisor → worker". */
export function useAdvisorPairLabel(enabled: boolean): string {
  useSyncAdvisorMode(enabled);
  const { state } = useAdvisorMode();
  const providers = useEligibleProviders(enabled);

  return useMemo(() => {
    const names = new Map<string, string>();
    (providers ?? []).forEach((provider) =>
      provider.models.forEach((model) =>
        names.set(
          slotKey({ provider_id: provider.id, model: model.id }),
          model.name || model.id,
        ),
      ),
    );
    const name = (slot: Slot) =>
      slot ? names.get(slotKey(slot)) ?? slot.model : "-";
    const advisor = name(state.advisor_model);
    const worker = state.worker_model ? name(state.worker_model) : advisor;
    return `${advisor} \u2192 ${worker}`;
  }, [providers, state.advisor_model, state.worker_model]);
}
