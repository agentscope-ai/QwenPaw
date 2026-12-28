import React from "react";
import { SessionTitle } from "./SessionTitle";
import { useChatAnywhereSessionsState } from "@agentscope-ai/chat";
import { useNavigate } from "react-router-dom";
import type { ExtendedSession } from "../../../../stores/sessionListStore";
import { buildChatPath } from "../../../../utils/sessionRoute";
import sessionApi from "../../sessionApi";
import { chatApi } from "../../../../api/modules/chat";
import { syncSessionsGlobal } from "../../../../stores/sessionListStore";
import { getBackendId } from "../../../../layouts/useSidebarSessionListData";

const ChatHeaderTitle: React.FC<{ actions?: React.ReactNode }> = ({
  actions,
}) => {
  const { sessions, currentSessionId } = useChatAnywhereSessionsState();
  const navigate = useNavigate();
  const active = (sessions as ExtendedSession[]).find(
    (item) => item.id === currentSessionId || item.realId === currentSessionId,
  );
  return (
    <SessionTitle
      actions={actions}
      sessions={sessions}
      currentSessionId={currentSessionId}
      backendId={active && getBackendId(active)}
      onSelect={({ id }) => {
        navigate(buildChatPath(sessionApi.getEffectiveSessionId(id)), {
          replace: true,
        });
      }}
      onRename={async (id, name) => {
        const owner = sessionApi.getActiveOwner();
        try {
          await chatApi.updateChat(id, { name });
          if (!sessionApi.isActiveOwner(owner)) return;
          const list = await sessionApi.getSessionList();
          if (sessionApi.isActiveOwner(owner))
            syncSessionsGlobal(list as ExtendedSession[]);
        } catch (error) {
          if (sessionApi.isActiveOwner(owner)) throw error;
        }
      }}
    />
  );
};

export default ChatHeaderTitle;
