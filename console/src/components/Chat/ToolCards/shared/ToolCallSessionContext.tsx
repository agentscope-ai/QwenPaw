import { useContext } from "react";
import { ToolCallControlContext } from "./ToolCallControlContext";
import { resolveBackendSessionId } from "../../../../utils/resolveBackendSessionId";

/** Backend session_id for tool-call control APIs (never a bare local library id). */
export function useToolCallSessionId(): string {
  const owner = useContext(ToolCallControlContext);
  if (owner === null) return "";
  return owner ? owner.runtimeSessionId : resolveBackendSessionId();
}
