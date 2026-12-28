import { getHost, type Disposable } from "@qwenpaw/plugin-sdk";

const sdk = getHost();
const React = sdk.host.React;
const { useEffect, useState } = React;
const { Alert, Button } = sdk.host.antd;
const pluginId = "qwenpaw-mcp";
// Startup loading and an explicit page retry can overlap. Own one wrapper.
sdk.modules ??= {};
const ownModule = (sdk.modules[pluginId] ??= {});
(ownModule.management as Disposable | undefined)?.dispose();

const registration = sdk.route.wrap(pluginId, "core.mcp", (Inner) => {
  function MCPWorkspaceGate() {
    const agent = sdk.host.useSelectedAgent();
    const chinese = sdk.host.useLocale().startsWith("zh");
    const [admitted, setAdmitted] = useState("");
    const [error, setError] = useState("");
    const [revision, setRevision] = useState(0);

    const unavailable = chinese
      ? "当前 Agent 暂时无法连接 MCP 管理服务。"
      : "MCP management is temporarily unavailable for this agent.";
    useEffect(() => {
      const controller = new AbortController();
      setAdmitted("");
      setError("");
      sdk.host
        .fetch(
          `/qwenpaw-mcp/management?agent_id=${encodeURIComponent(agent.id)}`,
          { signal: controller.signal },
        )
        .then(async (response) => {
          if (!response.ok) throw new Error(unavailable);
          const result = await response.json();
          if (
            result.workspace_id !== agent.id ||
            result.plugin_id !== pluginId
          ) {
            if (!controller.signal.aborted)
              setError(chinese ? "MCP 工作区已更改" : "MCP workspace changed");
            return;
          }
          if (!controller.signal.aborted) setAdmitted(agent.id);
        })
        .catch(() => {
          if (!controller.signal.aborted) setError(unavailable);
        });
      return () => controller.abort();
    }, [agent.id, chinese, revision, unavailable]);

    return (
      <>
        {error && (
          <Alert
            type="error"
            showIcon
            message={error}
            action={
              <Button size="small" onClick={() => setRevision((n) => n + 1)}>
                {chinese ? "重试" : "Retry"}
              </Button>
            }
          />
        )}
        <Inner
          admissionFailed={!!error}
          managementMounted
          managementAvailable={admitted === agent.id}
        />
      </>
    );
  }
  return MCPWorkspaceGate;
});
ownModule.management = registration;
