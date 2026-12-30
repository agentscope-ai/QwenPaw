import { createContext } from "react";
import type {
  ToolCallInfo,
  toolCallsApi,
} from "../../../../api/modules/toolCalls";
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
  background?: {
    subscribe(listener: () => void): () => void;
    getTask(
      id: string,
      name: string,
    ): { info: ToolCallInfo; available: boolean; title?: string } | undefined;
    openOutput(id: string): Promise<void>;
  };
}

/** undefined selects the legacy page. null explicitly disables all controls. */
export const ToolCallControlContext = createContext<
  ToolCallControlOwner | null | undefined
>(undefined);
