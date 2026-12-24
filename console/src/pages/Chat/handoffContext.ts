import { createContext, useContext, useLayoutEffect } from "react";
import type { IAgentScopeRuntimeWebUIMessage as Message } from "@agentscope-ai/chat";

export type HandoffEndpoint = { harness: string; model: string };

// The picker knows the effective model, including inherited defaults. Use it
// only for the preview. Recorded boundaries must survive later picker changes.
export const SetHandoffTarget = createContext<
  ((target?: HandoffEndpoint) => void) | undefined
>(undefined);

export function useHandoffTarget(harness: string, model: string) {
  const setTarget = useContext(SetHandoffTarget);
  useLayoutEffect(() => {
    if (!setTarget) return;
    setTarget({ harness, model });
    return () => setTarget(undefined);
  }, [harness, model, setTarget]);
}

// Older pages have their own ordered rows. The SDK list can simultaneously
// contain a different, live tail of the same chat.
export const HandoffHistory = createContext<Message[] | undefined>(undefined);
