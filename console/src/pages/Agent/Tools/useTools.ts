import { useCallback, useEffect, useRef, useState } from "react";
import { useAppMessage } from "../../../hooks/useAppMessage";
import api from "../../../api";
import type { ToolInfo } from "../../../api/modules/tools";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "../../../stores/agentStore";

type SwitchField = "enabled" | "async_execution";
type SwitchEdit = { name: string; field: SwitchField };

type Recovery = {
  enabled: boolean;
  scope: string[];
  names: string[];
  failed: string[];
  denied: string[];
};

// Count the entire original scope, but never promote a confirmed write back
// into the retry set. A partial update changes only the supplied tool.
function reconcile(
  batch: Recovery,
  snapshot: ToolInfo[],
  {
    partial = false,
    protectedNames,
  }: { partial?: boolean; protectedNames?: Set<string> } = {},
) {
  const state = new Map(snapshot.map((tool) => [tool.name, tool.enabled]));
  // Ignore stale fields on the same rows as the card refresh. Missing
  // rows in a full read still need verification.
  const names = batch.scope.filter((name) => {
    if (!state.has(name)) return !partial || batch.names.includes(name);
    if (protectedNames?.has(name)) return batch.names.includes(name);
    return state.get(name) !== batch.enabled;
  });
  if (!names.length) return undefined;
  return {
    ...batch,
    names,
    failed: batch.failed.filter((name) => names.includes(name)),
    denied: batch.denied.filter((name) => names.includes(name)),
  };
}

function canRetry(batch: Recovery, tool: ToolInfo) {
  return (
    batch.failed.includes(tool.name) &&
    !batch.denied.includes(tool.name) &&
    tool.enabled === !batch.enabled
  );
}

// A toggle can outlive its page. A new instance must not read a stale
// snapshot and reverse that toggle again when returning to the same agent.
const pendingWrites = new Map<string, Set<Promise<ToolInfo>>>();

async function trackWrite(owner: string, request: Promise<ToolInfo>) {
  const writes = pendingWrites.get(owner) ?? new Set<Promise<ToolInfo>>();
  pendingWrites.set(owner, writes);
  writes.add(request);
  try {
    return await request;
  } finally {
    writes.delete(request);
    if (!writes.size) pendingWrites.delete(owner);
  }
}

function currentAgentId() {
  return useAgentStore.getState().selectedAgent || "default";
}

export function useTools() {
  const { t } = useTranslation();
  const { selectedAgent } = useAgentStore();
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [refreshState, setRefreshState] = useState<
    "idle" | "failed" | "retrying"
  >("idle");
  const [loadedAgent, setLoadedAgent] = useState<string | null>(null);
  const [batchLoading, setBatchLoading] = useState(false);
  const session = useRef(0);
  const batchLock = useRef(false);
  const [editing, setEditing] = useState(false);
  // The endpoint toggles rather than setting a value. A lost receipt
  // blocks another write even when the tool was never in a batch.
  const [unverified, setUnverified] = useState<string[]>([]);
  const unverifiedRef = useRef(unverified);
  const updateUnverified = useCallback((names: string[]) => {
    unverifiedRef.current = names;
    setUnverified(names);
  }, []);
  const [recovery, setRecovery] = useState<Recovery>();
  const recoveryRef = useRef<Recovery | undefined>(undefined);
  const updateRecovery = useCallback((next?: Recovery) => {
    recoveryRef.current = next;
    setRecovery(next);
  }, []);
  const { message } = useAppMessage();
  const requestGeneration = useRef(0);
  const verifying = useRef(false);
  const loadedAgentRef = useRef<string | null>(null);
  const pendingSwitchEdits = useRef(new Set<SwitchEdit>());
  const refreshSwitchEdits = useRef<Set<SwitchEdit> | null>(null);

  const trackSwitchEdit = useCallback((name: string, field: SwitchField) => {
    const edit = { name, field };
    const pending = pendingSwitchEdits.current;
    pending.add(edit);
    setEditing(true);
    refreshSwitchEdits.current?.add(edit);
    return () => {
      if (pending.delete(edit)) setEditing(pending.size > 0);
    };
  }, []);

  const ownsCurrentAgent = useCallback(
    (agentId: string | null) =>
      agentId !== null &&
      loadedAgentRef.current === agentId &&
      currentAgentId() === agentId,
    [],
  );

  const loadToolsForAgent = useCallback(
    async (requestedAgent: string, background: boolean) => {
      if (currentAgentId() !== requestedAgent) return;
      if (background && !ownsCurrentAgent(requestedAgent)) return;
      if (!background && batchLock.current && ownsCurrentAgent(requestedAgent))
        return;
      // Only coalesce checks of an uncertain snapshot. Ordinary background
      // reads must still be superseded by a newer request.
      const verify = background && unverifiedRef.current.length > 0;
      if (verify && verifying.current) return;
      verifying.current = verify;
      const generation = ++requestGeneration.current;
      const isCurrentRequest = () =>
        generation === requestGeneration.current &&
        currentAgentId() === requestedAgent;
      // Include edits already in flight and any that start during this read.
      const overlappingEdits = background
        ? new Set(pendingSwitchEdits.current)
        : null;
      refreshSwitchEdits.current = overlappingEdits;

      if (background) {
        setRefreshState((state) =>
          verify || state === "failed" ? "retrying" : state,
        );
      } else {
        loadedAgentRef.current = null;
        setLoadedAgent(null);
        setLoading(true);
        setBatchLoading(false);
        setError(null);
        setRefreshState("idle");
      }
      try {
        if (!background) {
          while (pendingWrites.has(requestedAgent)) {
            await Promise.allSettled(pendingWrites.get(requestedAgent) ?? []);
            if (!isCurrentRequest()) return;
          }
        }
        const data = await api.listTools(requestedAgent);
        if (!isCurrentRequest()) return;
        if (
          (recoveryRef.current || unverifiedRef.current.length > 0) &&
          (!Array.isArray(data) ||
            data.some(
              (tool) => !tool?.name || typeof tool.enabled !== "boolean",
            ) ||
            new Set(data.map((tool) => tool.name)).size !== data.length)
        )
          throw new Error("Invalid tool snapshot");
        const protectedFields = {
          enabled: new Set<string>(),
          async_execution: new Set<string>(),
        };
        if (overlappingEdits?.size) {
          for (const { name, field } of overlappingEdits) {
            protectedFields[field].add(name);
          }
          setTools((previous) => {
            const current = new Map(previous.map((tool) => [tool.name, tool]));
            return data.map((tool) => {
              const local = current.get(tool.name);
              return local
                ? {
                    ...tool,
                    enabled: protectedFields.enabled.has(tool.name)
                      ? local.enabled
                      : tool.enabled,
                    async_execution: protectedFields.async_execution.has(
                      tool.name,
                    )
                      ? local.async_execution
                      : tool.async_execution,
                  }
                : tool;
            });
          });
        } else {
          setTools(data);
        }
        // Only a current, valid read started after the write can unlock it.
        // Tools omitted from a full snapshot can no longer be toggled.
        if (unverifiedRef.current.length) {
          updateUnverified(
            unverifiedRef.current.filter((name) =>
              protectedFields.enabled.has(name),
            ),
          );
        }
        const previous = recoveryRef.current;
        if (previous)
          updateRecovery(
            reconcile(previous, data, {
              protectedNames: protectedFields.enabled,
            }),
          );
        if (background) {
          setRefreshState("idle");
        } else {
          loadedAgentRef.current = requestedAgent;
          setLoadedAgent(requestedAgent);
        }
        return data;
      } catch (error) {
        if (!isCurrentRequest()) return;
        console.error("Failed to load tools");
        if (background) {
          setRefreshState("failed");
        } else {
          loadedAgentRef.current = null;
          setLoadedAgent(null);
          setError(
            error instanceof Error ? error : new Error("Failed to load tools"),
          );
        }
      } finally {
        if (generation === requestGeneration.current) verifying.current = false;
        if (refreshSwitchEdits.current === overlappingEdits) {
          refreshSwitchEdits.current = null;
        }
        if (!background && isCurrentRequest()) setLoading(false);
      }
    },
    [ownsCurrentAgent, updateRecovery, updateUnverified],
  );

  const loadTools = useCallback(
    async ({ background = false }: { background?: boolean } = {}) => {
      await loadToolsForAgent(selectedAgent || "default", background);
    },
    [loadToolsForAgent, selectedAgent],
  );

  useEffect(() => {
    const pending = pendingSwitchEdits.current;
    batchLock.current = false;
    setEditing(false);
    updateRecovery();
    updateUnverified([]);
    loadTools();
    return () => {
      session.current += 1;
      requestGeneration.current += 1;
      loadedAgentRef.current = null;
      pending.clear();
      refreshSwitchEdits.current = null;
    };
  }, [loadTools, updateRecovery, updateUnverified]);

  const toggleEnabled = useCallback(
    async (tool: ToolInfo) => {
      const owner = loadedAgentRef.current;
      if (!owner || !ownsCurrentAgent(owner)) return;
      if (
        batchLock.current ||
        unverifiedRef.current.length ||
        Array.from(pendingSwitchEdits.current).some(
          (edit) => edit.name === tool.name,
        )
      )
        return;
      const epoch = session.current;
      const finish = trackSwitchEdit(tool.name, "enabled");
      const batch = recoveryRef.current;
      // A pending switch is not evidence of reaching the requested state.
      if (
        batch?.scope.includes(tool.name) &&
        !batch.names.includes(tool.name)
      ) {
        updateRecovery({
          ...batch,
          names: batch.scope.filter(
            (name) => name === tool.name || batch.names.includes(name),
          ),
        });
      }
      setTools((prev) =>
        prev.map((t) =>
          t.name === tool.name ? { ...t, enabled: !t.enabled } : t,
        ),
      );

      try {
        const result = await trackWrite(
          owner,
          api.toggleTool(tool.name, owner),
        );
        if (epoch !== session.current || !ownsCurrentAgent(owner)) return;
        if (result.name !== tool.name || typeof result.enabled !== "boolean")
          throw new Error("Unexpected toggle response");
        const unresolved = recoveryRef.current;
        if (unresolved)
          updateRecovery(reconcile(unresolved, [result], { partial: true }));
        if (result.enabled === tool.enabled)
          message.error(t("tools.toggleError"));
        else
          message.success(
            tool.enabled ? t("tools.disableSuccess") : t("tools.enableSuccess"),
          );
        setTools((prev) =>
          prev.map((t) =>
            t.name === result.name ? { ...t, enabled: result.enabled } : t,
          ),
        );
      } catch {
        if (epoch !== session.current || !ownsCurrentAgent(owner)) return;
        updateUnverified([...unverifiedRef.current, tool.name]);
        setTools((prev) =>
          prev.map((t) =>
            t.name === tool.name ? { ...t, enabled: tool.enabled } : t,
          ),
        );
        message.error(t("tools.toggleError"));
      } finally {
        finish();
      }
    },
    [
      message,
      ownsCurrentAgent,
      t,
      trackSwitchEdit,
      updateRecovery,
      updateUnverified,
    ],
  );

  const toggleAsyncExecution = useCallback(
    async (tool: ToolInfo) => {
      const owner = loadedAgentRef.current;
      if (!owner || !ownsCurrentAgent(owner)) return;
      if (
        batchLock.current ||
        unverifiedRef.current.length ||
        Array.from(pendingSwitchEdits.current).some(
          (edit) => edit.name === tool.name,
        )
      )
        return;
      const epoch = session.current;
      const finish = trackSwitchEdit(tool.name, "async_execution");
      // Optimistic update
      setTools((prev) =>
        prev.map((t) =>
          t.name === tool.name
            ? { ...t, async_execution: !t.async_execution }
            : t,
        ),
      );

      try {
        const result = await trackWrite(
          owner,
          api.updateAsyncExecution(tool.name, !tool.async_execution, owner),
        );
        if (epoch !== session.current || !ownsCurrentAgent(owner)) return;
        message.success(
          result.async_execution
            ? t("tools.asyncExecutionEnabled")
            : t("tools.asyncExecutionDisabled"),
        );
        setTools((prev) =>
          prev.map((t) =>
            t.name === result.name
              ? { ...t, async_execution: result.async_execution }
              : t,
          ),
        );
      } catch {
        if (epoch !== session.current || !ownsCurrentAgent(owner)) return;
        // Revert optimistic update on error
        setTools((prev) =>
          prev.map((t) =>
            t.name === tool.name
              ? { ...t, async_execution: tool.async_execution }
              : t,
          ),
        );
        message.error(t("tools.toggleError"));
      } finally {
        finish();
      }
    },
    [message, ownsCurrentAgent, t, trackSwitchEdit],
  );

  const runBatch = async (enabled: boolean, names: string[], retry = false) => {
    const owner = loadedAgentRef.current;
    const epoch = session.current;
    if (
      owner !== (selectedAgent || "default") ||
      !owner ||
      !ownsCurrentAgent(owner) ||
      batchLock.current ||
      pendingSwitchEdits.current.size ||
      unverifiedRef.current.length ||
      refreshState !== "idle"
    )
      return;
    const previous = recoveryRef.current;
    const expected = tools.filter(
      (tool) =>
        tool.enabled !== enabled &&
        (!retry || (previous?.enabled === enabled && canRetry(previous, tool))),
    );
    const ids = new Set(names);
    if (
      !ids.size ||
      ids.size !== names.length ||
      expected.length !== ids.size ||
      expected.some((tool) => !ids.has(tool.name))
    )
      return;

    const scope = retry && previous ? previous.scope : names;
    const current = () => session.current === epoch && ownsCurrentAgent(owner);
    const reportState = () =>
      message.success(
        t("tools.batchResult", {
          action: t(enabled ? "tools.enableAll" : "tools.disableAll"),
          done: scope.length,
          total: scope.length,
        }),
      );
    batchLock.current = true;
    setBatchLoading(true);
    try {
      let retained: Recovery | undefined;
      if (retry && previous) {
        // PATCH toggles rather than setting a value. Another window may
        // already have reached the target since the last reconciliation.
        updateUnverified([...ids]);
        const fresh = await loadToolsForAgent(owner, true);
        if (!fresh || !current()) return;
        const remaining = recoveryRef.current;
        if (!remaining) {
          reportState();
          return;
        }
        for (const name of ids) {
          const match = fresh.filter((tool) => tool.name === name);
          if (match.length !== 1 || !canRetry(remaining, match[0]))
            ids.delete(name);
        }
        if (!ids.size) return;
        const excluded = remaining.names.filter((name) => !ids.has(name));
        if (excluded.length)
          retained = {
            ...remaining,
            names: excluded,
            failed: remaining.failed.filter((name) => !ids.has(name)),
          };
      }
      const targets = [...ids];
      updateRecovery();
      setTools((prev) =>
        prev.map((tool) => (ids.has(tool.name) ? { ...tool, enabled } : tool)),
      );
      const results = await Promise.allSettled(
        targets.map(async (name) => {
          const finish = trackSwitchEdit(name, "enabled");
          try {
            const result = await trackWrite(owner, api.toggleTool(name, owner));
            if (result.name !== name || result.enabled !== enabled)
              throw new Error("Unexpected toggle response");
          } finally {
            finish();
          }
        }),
      );
      if (!current()) return;
      if (results.some((result) => result.status === "rejected")) {
        // Never retry a confirmed write, even if a later read is stale.
        const unresolved = targets.filter(
          (_, index) => results[index].status === "rejected",
        );
        const denied = targets.filter((_, index) => {
          const result = results[index];
          return (
            result.status === "rejected" &&
            (result.reason?.status === 403 || result.reason?.status === 401)
          );
        });
        updateRecovery({
          enabled,
          scope,
          names: [...unresolved, ...(retained?.names ?? [])],
          failed: [...unresolved, ...(retained?.failed ?? [])],
          denied: [...denied, ...(retained?.denied ?? [])],
        });
        updateUnverified(unresolved);
        await loadTools({ background: true });
        // A read confirms only the observed state, not who changed it.
        if (current() && !recoveryRef.current) reportState();
      } else if (retry) {
        updateRecovery(retained);
        if (!retained) reportState();
      } else {
        message.success(
          t(enabled ? "tools.enableAllSuccess" : "tools.disableAllSuccess"),
        );
      }
    } finally {
      if (session.current === epoch) {
        batchLock.current = false;
        setBatchLoading(false);
      }
    }
  };

  const setAllEnabled = async (enabled: boolean) => {
    if (!ownsCurrentAgent(loadedAgentRef.current)) return;
    const names = tools
      .filter((tool) => tool.enabled !== enabled)
      .map((tool) => tool.name);
    if (!names.length) {
      message.info(t(enabled ? "tools.allEnabled" : "tools.allDisabled"));
      return;
    }
    await runBatch(enabled, names);
  };
  const retryNames =
    recovery && !unverified.length
      ? tools
          .filter((tool) => canRetry(recovery, tool))
          .map((tool) => tool.name)
      : [];
  const enableAll = () => setAllEnabled(true);
  const disableAll = () => setAllEnabled(false);

  const saveToolConfig = useCallback(
    async (
      toolName: string,
      config: Record<string, unknown>,
      agentId = selectedAgent || "default",
    ) => {
      try {
        await api.updateToolConfig(toolName, config, agentId);
      } catch (error) {
        console.error("Failed to save tool config:", error);
        message.error(t("tools.configSaveError"));
        throw error;
      }
    },
    [message, t, selectedAgent],
  );

  return {
    tools,
    loading,
    error,
    refreshState,
    ready: !loading && !error && loadedAgent === (selectedAgent || "default"),
    batchLoading,
    batchBlocked:
      editing ||
      batchLoading ||
      unverified.length > 0 ||
      refreshState !== "idle",
    unverified,
    needsRefresh: unverified.length > 0,
    applyBatch: (enabled: boolean, names: string[]) => runBatch(enabled, names),
    retryNames,
    recovery: recovery && {
      ...recovery,
      unknown: unverified.length > 0,
      total: recovery.scope.length,
    },
    retryCount: retryNames.length,
    retryBatch:
      recovery && retryNames.length
        ? () => runBatch(recovery.enabled, retryNames, true)
        : undefined,
    toggleEnabled,
    toggleAsyncExecution,
    enableAll,
    disableAll,
    loadTools,
    saveToolConfig,
  };
}
