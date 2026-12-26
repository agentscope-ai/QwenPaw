import type { ComponentType } from "react";
import { ToolCallControlContext } from "../../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import { useChatListSnapshot } from "../../../../plugins/registry/useChatExtensions";
import type { ChatToolSnapshotProps } from "../../../../plugins/types/qwenpaw";
import {
  toolExecutionStatus,
  toolRendererName,
  type ExecutionEntry,
} from "../../domain/executionEntries";
import { ToolSection } from "../ExecutionViewer";
import { ConversationPluginSurface } from "./ConversationChrome";

// Clone inside the plugin boundary. Uncloneable data must not hide raw evidence.
function SnapshotBody({
  Renderer,
  data,
}: {
  Renderer: ComponentType<ChatToolSnapshotProps>;
  data: ChatToolSnapshotProps;
}) {
  return (
    <ToolSection label={data.toolName}>
      <Renderer {...structuredClone(data)} />
    </ToolSection>
  );
}

export function ReadOnlyToolSnapshot({ entry }: { entry: ExecutionEntry }) {
  const { customToolRender } = useChatListSnapshot();
  const tool = entry.tool;
  if (!tool?.call) return null;
  const name = toolRendererName(tool);
  if (!name) return null;
  // Never fall through to a shadowed registration or an interactive renderer.
  const registration = [...customToolRender]
    .reverse()
    .find(({ item }) => item.toolName === name);
  const Renderer = registration?.item.renderSnapshot;
  if (!registration || !Renderer) return null;
  const scope = tool.call.scope;
  return (
    <ConversationPluginSurface
      entry={registration}
      field="customToolRender.snapshot"
    >
      <ToolCallControlContext.Provider value={null}>
        <SnapshotBody
          Renderer={Renderer}
          data={{
            source:
              "runId" in scope
                ? {
                    kind: "inbox-run",
                    agentId: scope.agentId,
                    runId: scope.runId,
                  }
                : {
                    kind: "chat",
                    agentId: scope.agentId,
                    chatId: scope.chatId,
                  },
            toolName: name,
            status: toolExecutionStatus(tool),
            input: tool.callData?.arguments,
            output: tool.resultData?.output,
          }}
        />
      </ToolCallControlContext.Provider>
    </ConversationPluginSurface>
  );
}
