import { createContext, useContext } from "react";
import { IconButton } from "@agentscope-ai/design";
import { RotateCcw } from "lucide-react";
import { useChatAnywhereCommandDispatcher } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/useChatAnywhereEventEmitter";
import { extractTranscriptTurnId, type CopyableResponse } from "./utils";

export const LastResponseId = createContext<string | undefined>(undefined);

export function TurnRegenerateAction({
  data,
  title,
  onRegenerate,
}: {
  data: CopyableResponse;
  title: string;
  onRegenerate: (turnId: string, replace: () => Promise<void>) => void;
}) {
  const id = useContext(LastResponseId);
  const dispatch = useChatAnywhereCommandDispatcher();
  const turn = extractTranscriptTurnId(data);
  if (!id || !turn) return null;
  return (
    <IconButton
      aria-label={title}
      title={title}
      bordered={false}
      size="small"
      iconSize={16}
      icon={<RotateCcw />}
      onClick={() =>
        onRegenerate(turn, () => dispatch("handleReplace", { id }))
      }
    />
  );
}
