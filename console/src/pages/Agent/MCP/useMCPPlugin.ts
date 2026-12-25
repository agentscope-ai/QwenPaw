import { useCallback, useEffect, useRef, useState } from "react";
import { request } from "../../../api/request";
import { useAgentStore } from "../../../stores/agentStore";
import { ensureFrontendPlugin } from "../../../plugins/usePluginLoader";
import { subscribeToPluginChanges } from "../../../utils/pluginChangeEvents";

export interface MCPPluginState {
  id: "qwenpaw-mcp";
  installed: boolean;
  enabled: boolean;
  available?: boolean;
  status: "not_installed" | "disabled" | "active" | "inactive" | "failed";
  diagnostics: string[];
  legacy_mcp_archived?: boolean;
  workspace?: {
    id: string;
    status: "unused" | "configured" | "needs_review";
    eligible: boolean;
    diagnostics: string[];
  };
}

export function useMCPPlugin(mounted: boolean) {
  const { selectedAgent } = useAgentStore();
  const [state, setState] = useState<MCPPluginState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [revision, setRevision] = useState(0);
  const operation = useRef(false);
  const alive = useRef(true);
  const agent = useRef(selectedAgent);
  agent.current = selectedAgent;
  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setState(null);
    setLoadError("");
    request<MCPPluginState>("/mcp-plugin", { signal: controller.signal })
      .then(async (value) => {
        if (controller.signal.aborted) return;
        setState(value);
        if (value.status === "active" && !mounted) {
          await ensureFrontendPlugin("qwenpaw-mcp");
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setLoadError(String(failure));
      });
    return () => controller.abort();
  }, [selectedAgent, revision, mounted]);

  useEffect(() => setError(""), [selectedAgent]);

  useEffect(() => {
    window.addEventListener("qwenpaw:mcp-plugin-changed", refresh);
    const unsubscribe = subscribeToPluginChanges(refresh);
    return () => {
      window.removeEventListener("qwenpaw:mcp-plugin-changed", refresh);
      unsubscribe();
    };
  }, [refresh]);

  const mutate = async (action: () => Promise<void>) => {
    if (operation.current || !alive.current) return;
    operation.current = true;
    const owner = selectedAgent;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (failure) {
      if (alive.current && agent.current === owner) setError(String(failure));
    } finally {
      operation.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const activate = () =>
    mutate(async () => {
      if (
        !state?.installed ||
        state.status === "failed" ||
        state.diagnostics.length > 0 ||
        (state.workspace?.diagnostics.length ?? 0) > 0
      ) {
        await request("/mcp-plugin/install", { method: "POST" });
      } else {
        await request("/plugins/qwenpaw-mcp/enabled", {
          method: "POST",
          body: JSON.stringify({ enabled: true }),
        });
      }
      if (alive.current) refresh();
    });

  return { state, busy, error: error || loadError, activate, refresh };
}
