import { ToolDetailContext } from "../../../../components/Chat/ToolCards/shared/ToolDetailContext";
import { useMemo, type ReactNode } from "react";
import { usePlugins } from "../../../../plugins/PluginContext";
import { ConversationPluginSurface } from "./ConversationChrome";

/** Loaded only for an expanded tool in a host with explicit command ownership. */
export default function ConversationLegacyToolRenderer({
  toolName,
  cardProps,
  fallback,
}: {
  toolName: string;
  cardProps: Record<string, unknown>;
  fallback: ReactNode;
}) {
  const { toolRenderConfig } = usePlugins();
  const Renderer = toolRenderConfig[toolName];
  const registration = useMemo(
    () => ({ pluginId: `legacy-tool:${toolName}`, Renderer }),
    [toolName, Renderer],
  );
  if (!Renderer) return fallback;
  return (
    <ConversationPluginSurface
      entry={registration}
      field="toolRenderConfig"
      fallback={fallback}
    >
      <ToolDetailContext.Provider value={true}>
        <Renderer {...cardProps} />
      </ToolDetailContext.Provider>
    </ConversationPluginSurface>
  );
}
