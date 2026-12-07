import { useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { useChatAnywhereSessionsState } from "@agentscope-ai/chat";
import { CHAT_BASE_PATH } from "../../../utils/sessionRoute";
import { useAgentStore } from "../../../stores/agentStore";
import sessionApi from "../sessionApi";
import { rotatePendingComposer } from "../chatInputDraft";
import { clearPendingModel } from "../../../features/session-settings/sessionModel";
import { startBackendDraft } from "@/features/session-settings/sessionBackend";
import { dispatchSessionModelChanged } from "../../../features/session-settings/sessionModelEvents";
import { clearPendingThinking } from "../../../features/thinking/sessionThinkingApi";

/**
 * Open the blank composer. The SDK allocates a backend session on first send;
 * opening this page (including after deletion) must not persist an empty chat.
 */
export function useCreateNewSession(): (backend?: string) => Promise<void> {
  const navigate = useNavigate();
  const { setCurrentSessionId } = useChatAnywhereSessionsState();
  return useCallback(
    async (backend?: string) => {
      rotatePendingComposer(useAgentStore.getState().selectedAgent);
      sessionApi.invalidateSessionCreation();
      sessionApi.finishSessionSwitch();
      sessionApi.lastActiveChatId = null;
      sessionApi.preferredChatId = null;
      const agents = useAgentStore.getState();
      startBackendDraft(agents.selectedAgent, backend);
      clearPendingModel(agents.selectedAgent, "new");
      clearPendingThinking(agents.selectedAgent, "new");
      agents.removeLastChatId(agents.selectedAgent);
      setCurrentSessionId(undefined);
      navigate(CHAT_BASE_PATH, { replace: true });
      dispatchSessionModelChanged({
        agentId: agents.selectedAgent,
        sessionId: "new",
        chatId: null,
      });
    },
    [navigate, setCurrentSessionId],
  );
}
