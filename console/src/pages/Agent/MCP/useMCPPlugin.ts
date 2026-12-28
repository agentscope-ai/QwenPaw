import { useCallback, useEffect, useRef, useState } from "react";
import { usePlugins } from "../../../plugins/PluginContext";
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
  version?: string | null;
  update?: {
    installed_version: string;
    version: string;
    source: string;
  } | null;
  update_diagnostics?: string[];
  upgrade?: { status: string; diagnostics: string[] };
  workspace?: {
    id: string;
    status: "unused" | "configured" | "needs_review";
    eligible: boolean;
    diagnostics: string[];
  };
}

export function useMCPPlugin(mounted: boolean) {
  const { loading: initializing } = usePlugins();
  const { selectedAgent } = useAgentStore();
  const [state, setState] = useState<MCPPluginState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [revision, setRevision] = useState(0);
  const recheckOwner = useRef<number | null>(null);
  const operation = useRef(false);
  const alive = useRef(true);
  const agent = useRef(selectedAgent);
  const generation = useRef(0);
  if (agent.current !== selectedAgent) {
    agent.current = selectedAgent;
    generation.current += 1;
  }
  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    // The route wrapper needs host hooks installed by PluginProvider.
    if (initializing && !mounted) return;
    const controller = new AbortController();
    // A diagnostics-only recheck must not unmount admitted editors.
    if (recheckOwner.current !== generation.current) setState(null);
    recheckOwner.current = null;
    setLoadError("");
    request<MCPPluginState>("/mcp-plugin", { signal: controller.signal })
      .then(async (value) => {
        if (controller.signal.aborted) return;
        // Keep the read-only loading state until the route wrapper resolves.
        try {
          if (value.status === "active" && !mounted) {
            await ensureFrontendPlugin("qwenpaw-mcp");
          }
        } finally {
          if (!controller.signal.aborted) setState(value);
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) {
          setLoadError(String(failure));
          if (
            (failure &&
              typeof failure === "object" &&
              "status" in failure &&
              (failure.status === 401 || failure.status === 403)) ||
            (failure instanceof Error &&
              failure.message === "Not authenticated")
          )
            setState(null);
        }
      });
    return () => controller.abort();
  }, [selectedAgent, revision, mounted, initializing]);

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
    const owner = generation.current;
    setBusy(true);
    setError("");
    try {
      await action();
      if (alive.current && generation.current === owner) refresh();
    } catch (failure) {
      if (alive.current && generation.current === owner)
        setError(String(failure));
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
    });

  const recheckVersion = () => {
    recheckOwner.current = generation.current;
    refresh();
  };
  return {
    state,
    busy,
    error: error || loadError,
    activate,
    refresh,
    recheckVersion,
  };
}
