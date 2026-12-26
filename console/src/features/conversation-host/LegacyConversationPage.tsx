import { Markdown } from "@agentscope-ai/chat";
import { LegacyToolRenderers } from "../../components/Chat/ToolCards/shared/ToolDetailContext";
import { ChatAnywhereSessionsContext } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereSessionsContext";
import ChatRouteGate from "../../pages/Chat/ChatRouteGate";
import {
  LegacySessionSource,
  legacySessionReader,
} from "../../plugins/hostSdk/conversationSession";

const sessionSource = legacySessionReader(ChatAnywhereSessionsContext);

const legacyTools = {
  markdown: (content: string, baseFontSize: number) => (
    <Markdown content={content} baseFontSize={baseFontSize} />
  ),
};

export default function LegacyConversationPage() {
  return (
    <LegacySessionSource value={sessionSource}>
      <LegacyToolRenderers.Provider value={legacyTools}>
        <ChatRouteGate />
      </LegacyToolRenderers.Provider>
    </LegacySessionSource>
  );
}
