import { Attachments, Markdown } from "@agentscope-ai/chat";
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
  file: (name: string, url: string) => (
    <Attachments.FileCard item={{ uid: name, name, url, status: "done" }} />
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
