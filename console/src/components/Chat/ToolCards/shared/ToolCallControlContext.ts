import { createContext } from "react";
import type { toolCallsApi } from "../../../../api/modules/toolCalls";
import type { registerBackgroundTask } from "../../../../hooks/useBackgroundTaskWatcher";

export interface ToolCallControlOwner {
  runtimeSessionId: string;
  api: Pick<
    typeof toolCallsApi,
    | "getInfo"
    | "getOffloadPolicy"
    | "offload"
    | "cancel"
    | "preventOffload"
    | "extendOffload"
    | "extendKill"
  >;
  hasBackgroundTask(id: string): boolean;
  registerBackgroundTask: typeof registerBackgroundTask;
}

/** undefined selects the legacy page. null explicitly disables all controls. */
export const ToolCallControlContext = createContext<
  ToolCallControlOwner | null | undefined
>(undefined);
