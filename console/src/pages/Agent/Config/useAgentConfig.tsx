import { useState, useEffect, useCallback, useContext, useRef } from "react";
import { create } from "zustand";
import { Form, Modal } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import api, { agentsApi } from "../../../api";
import type { AgentsRunningConfig } from "../../../api/types";
import { useRuntimeSave } from "./useRuntimeSave";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { useAgentStore } from "../../../stores/agentStore";
import { CONTEXT_MANAGER_BACKEND_MAPPINGS } from "../../../constants/backendMappings";
import type { ToolExecutionLevel } from "./components/ToolExecutionLevelCard";
import { SettingsRuntimeConfigContext } from "../../SettingsCenter/SettingsSearchRequest";

// A keyed editor can disappear while validation or the final PUT is pending.
// Retain only unsettled work and recoverable drafts, never a successful cache.
const pending = new Map<string, Promise<unknown>>();
type Draft = {
  base: string;
  workspace: string | undefined;
  config: AgentsRunningConfig;
};
const drafts = new Map<string, Draft>();

// A deleted ID can be reused with the same directory and defaults.
// Only removals visible to this session are observable without a server ID.
const instances = new Map<string, symbol>();
useAgentStore.subscribe((next, previous) => {
  if (next.agents === previous.agents) return;
  for (const agent of previous.agents) {
    if (!next.agents.some((current) => current.id === agent.id)) {
      drafts.delete(agent.id);
      instances.delete(agent.id);
    }
  }
});

// Compare the full server snapshot, including collapsed settings. Never
// substitute the edited draft for the baseline of a subsequent retry.
function snapshotKey(config: AgentsRunningConfig) {
  return JSON.stringify(config, (_, v) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.keys(v)
            .sort()
            .map((key) => [key, v[key]]),
        )
      : v,
  );
}

// The selected agent and cached directory can outlive a deleted workspace.
async function currentWorkspace(id: string) {
  const { agents } = await agentsApi.listAgents();
  return agents.find((agent) => agent.id === id)?.workspace_dir;
}

function track(agent: string, task: Promise<unknown>) {
  const previous = pending.get(agent);
  if (previous) task = Promise.allSettled([previous, task]);
  pending.set(agent, task);
  const clear = () => {
    if (pending.get(agent) === task) pending.delete(agent);
  };
  void task.then(clear, clear);
}

type Zone = {
  value: string;
  status: "idle" | "draft" | "saving" | "saved" | "failed";
  revision: number;
};
const useZone = create<Zone>(() => ({
  value: "UTC",
  status: "idle",
  revision: 0,
}));
let lastWrite: Promise<void> | undefined;

async function saveZone(revision: number) {
  const current = () => useZone.getState().revision === revision;
  if (!current()) return;
  useZone.setState({ status: "saving" });
  const previous = lastWrite;
  const write = async () => {
    if (previous) await previous.catch(() => undefined);
    if (!current()) return;
    try {
      await api.updateUserTimezone(useZone.getState().value);
      if (current()) useZone.setState({ status: "saved" });
    } catch (error) {
      if (!current()) return;
      useZone.setState({ status: "failed" });
      throw error;
    }
  };
  const task = write();
  lastWrite = task;
  try {
    await task;
  } finally {
    if (lastWrite === task) lastWrite = undefined;
  }
}

export function useAgentConfig(
  onConfigLoaded?: (config: AgentsRunningConfig) => void,
) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { selectedAgent } = useAgentStore();
  const updateSearchConfig = useContext(SettingsRuntimeConfigContext);
  const [form] = Form.useForm();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [language, setLanguage] = useState<string>("zh");
  const [savingLang, setSavingLang] = useState(false);
  const { value: timezone, status: timezoneState } = useZone();
  const [restored, setRestored] = useState(false);
  const owner = selectedAgent || "default";
  const [approvalLevel, setApprovalLevel] =
    useState<ToolExecutionLevel>("AUTO");
  // Monotonic successful-load counter. Consumers that derive local UI state
  // from the loaded config (e.g. the reranker section's default expansion)
  // can resynchronise on every load. Reset reloads the persisted config, so a
  // watched field may come back with the same value and only this counter
  // changes.
  const [configLoadRevision, setConfigLoadRevision] = useState(0);
  const instanceRef = useRef<symbol>();
  const baseline = useRef("");
  const workspaceRef = useRef<string>();
  const originalConfigRef = useRef<AgentsRunningConfig | null>(null);
  const latestConfigRequestRef = useRef(0);

  const fetchConfig = useCallback(async () => {
    const requestId = ++latestConfigRequestRef.current;
    const requestedAgent = selectedAgent || "default";
    const instance = instances.get(requestedAgent) ?? Symbol();
    instances.set(requestedAgent, instance);
    const isCurrentRequest = () =>
      requestId === latestConfigRequestRef.current &&
      (useAgentStore.getState().selectedAgent || "default") === requestedAgent;

    setLoading(true);
    setError(null);
    try {
      const initialZone = useZone.getState();
      const outstanding = pending.get(requestedAgent);
      const [snapshot, langResp, tzResp, initialWorkspace] = await Promise.all([
        api.getAgentRunningConfig(),
        api.getAgentLanguage(),
        api.getUserTimezone(),
        currentWorkspace(requestedAgent).catch(() => undefined),
      ]);
      if (!isCurrentRequest()) return;

      // A GET can finish on either side of a PUT. Never expose a snapshot
      // taken before the outgoing editor drained all of its queued edits.
      let persisted = snapshot;
      let barrier = outstanding ?? pending.get(requestedAgent);
      const barrierAtLoad = !!barrier;
      while (barrier) {
        await barrier.catch(() => undefined);
        if (!isCurrentRequest()) return;
        persisted = await api.getAgentRunningConfig();
        if (!isCurrentRequest()) return;
        barrier = pending.get(requestedAgent);
      }
      const draft = drafts.get(requestedAgent);
      const workspace =
        draft && barrierAtLoad
          ? await currentWorkspace(requestedAgent)
          : initialWorkspace;
      if (!isCurrentRequest()) return;
      if (draft && !workspace) throw Error(t("agentConfig.loadFailed"));
      if (instances.get(requestedAgent) !== instance)
        throw Error(t("agentConfig.loadFailed"));
      instanceRef.current = instance;
      baseline.current = snapshotKey(persisted);
      workspaceRef.current = workspace;
      if (
        draft &&
        (draft.workspace !== workspace || draft.base !== baseline.current)
      )
        drafts.delete(requestedAgent);
      const recovered = drafts.get(requestedAgent);
      const config = recovered?.config ?? persisted;
      setRestored(!!recovered);
      const loadedLevel = (
        config.approval_level || "AUTO"
      ).toUpperCase() as ToolExecutionLevel;
      setApprovalLevel(loadedLevel);
      const contextBackend =
        config.context_manager_backend in CONTEXT_MANAGER_BACKEND_MAPPINGS
          ? config.context_manager_backend
          : "light";
      const memoryBackend = config.memory_manager_backend || "remelight";
      // Match ContextCompactConfig for partial responses and recovered drafts.
      // Populate only the form, preserving the original snapshot for conflicts.
      const compact = config.light_context_config?.context_compact_config;
      form.setFieldsValue({
        shell_command_timeout: config.shell_command_timeout ?? 60.0,
        shell_command_executable: config.shell_command_executable ?? "",
        loop: {
          ...config.loop,
          iteration: {
            ...config.loop?.iteration,
            max_iterations:
              config.loop?.iteration?.max_iterations ?? config.max_iters ?? 100,
          },
        },
        llm_retry_enabled: config.llm_retry_enabled,
        llm_max_retries: config.llm_max_retries,
        llm_backoff_base: config.llm_backoff_base,
        llm_backoff_cap: config.llm_backoff_cap,
        llm_max_concurrent: config.llm_max_concurrent,
        llm_max_qpm: config.llm_max_qpm,
        llm_rate_limit_pause: config.llm_rate_limit_pause,
        llm_rate_limit_jitter: config.llm_rate_limit_jitter,
        llm_acquire_timeout: config.llm_acquire_timeout,
        history_max_length: config.history_max_length,
        context_manager_backend: contextBackend,
        light_context_config: {
          ...config.light_context_config,
          context_compact_config: {
            ...compact,
            enabled: compact?.enabled ?? true,
            compact_threshold_ratio: compact?.compact_threshold_ratio ?? 0.8,
            reserve_threshold_ratio: compact?.reserve_threshold_ratio ?? 0.1,
          },
        },
        memory_manager_backend: memoryBackend,
        memory_backend_configs: config.memory_backend_configs || {},
        reme_light_memory_config: config.reme_light_memory_config,
        auto_title_config: config.auto_title_config ?? {
          enabled: true,
          timeout_seconds: 30.0,
        },
      });

      // Store original config for complete save
      originalConfigRef.current = config;
      updateSearchConfig(selectedAgent, persisted);
      onConfigLoaded?.(persisted);
      setConfigLoadRevision((revision) => revision + 1);

      setLanguage(langResp.language);
      if (
        initialZone === useZone.getState() &&
        (initialZone.status === "idle" || initialZone.status === "saved")
      ) {
        useZone.setState({ value: tzResp.timezone || "UTC", status: "idle" });
      }
    } catch {
      if (!isCurrentRequest()) return;
      setError(t("agentConfig.loadFailed"));
    } finally {
      if (isCurrentRequest()) setLoading(false);
    }
  }, [form, t, selectedAgent, onConfigLoaded, updateSearchConfig]);

  useEffect(() => {
    const requests = latestConfigRequestRef;
    void fetchConfig();
    return () => {
      requests.current++;
    };
  }, [fetchConfig]);

  const persist = useCallback(
    async (automatic = false) => {
      const requestId = latestConfigRequestRef.current;
      try {
        await form.validateFields();
        setSaving(true);

        // Include values written programmatically and fields inside collapsed
        // editors. validateFields() only returns currently registered fields,
        // which can omit custom loop gate identity and parameters.
        const values = form.getFieldsValue(true);

        // Deep-merge nested config objects so that collapsed (unrendered)
        // Collapse panels don't lose their saved values.  Shallow spread
        // would overwrite the entire nested object with only the rendered
        // fields, dropping anything inside a collapsed panel.
        const original = originalConfigRef.current!;
        const formValues = values as AgentsRunningConfig;

        const deepMergeConfig = <T,>(
          base: T | undefined | null,
          override: T | undefined | null,
        ): T | undefined => {
          if (!base) return override ?? undefined;
          if (!override) return base;
          const baseRecord = base as Record<string, unknown>;
          const overrideRecord = override as Record<string, unknown>;
          const result: Record<string, unknown> = { ...baseRecord };
          for (const key of Object.keys(overrideRecord)) {
            const overrideVal = overrideRecord[key];
            const baseVal = baseRecord[key];
            if (
              overrideVal != null &&
              typeof overrideVal === "object" &&
              !Array.isArray(overrideVal) &&
              baseVal != null &&
              typeof baseVal === "object" &&
              !Array.isArray(baseVal)
            ) {
              result[key] = deepMergeConfig(baseVal, overrideVal);
            } else {
              result[key] = overrideVal;
            }
          }
          return result as T;
        };

        const configToSave: AgentsRunningConfig = {
          ...original,
          ...formValues,
          // Deep-merge nested config sections to preserve collapsed fields
          reme_light_memory_config: deepMergeConfig(
            original.reme_light_memory_config,
            formValues.reme_light_memory_config,
          ) as typeof original.reme_light_memory_config,
          light_context_config: deepMergeConfig(
            original.light_context_config,
            formValues.light_context_config,
          ) as typeof original.light_context_config,
          memory_backend_configs:
            deepMergeConfig(
              original.memory_backend_configs,
              formValues.memory_backend_configs,
            ) || {},
          auto_title_config: deepMergeConfig(
            original.auto_title_config,
            formValues.auto_title_config,
          ) as typeof original.auto_title_config,
          approval_level: approvalLevel,
          // Keep legacy max_iters aligned with the UI-bound iteration limit.
          max_iters:
            formValues.loop?.iteration?.max_iterations ?? original.max_iters,
        };

        const workspace = workspaceRef.current;
        if (automatic) {
          // Recheck on explicit retry and on edits to a restored draft.
          const failed = drafts.get(owner);
          const stale = () => instances.get(owner) !== instanceRef.current;
          const conflict = (): never => {
            const reason = t("runtimeDesign.draftConflict");
            setError(reason);
            throw Error(reason);
          };
          if (stale()) conflict();
          if (failed) {
            const [live, current] = await Promise.all([
              currentWorkspace(owner),
              api.getAgentRunningConfig(),
            ]);
            if (
              stale() ||
              drafts.get(owner) !== failed ||
              !workspace ||
              live !== workspace ||
              (useAgentStore.getState().selectedAgent || "default") !== owner ||
              failed.base !== snapshotKey(current)
            ) {
              conflict();
            }
          }
          drafts.set(owner, {
            base: baseline.current,
            workspace,
            config: configToSave,
          });
        }
        const savedConfig = automatic
          ? await api.updateAgentRunningConfig(
              configToSave,
              selectedAgent || "default",
            )
          : await api.updateAgentRunningConfig(configToSave);
        if (instances.get(owner) !== instanceRef.current) return;
        baseline.current = snapshotKey(savedConfig);
        drafts.delete(owner);

        if (
          requestId !== latestConfigRequestRef.current ||
          (useAgentStore.getState().selectedAgent || "default") !==
            (selectedAgent || "default")
        )
          return;
        // Update original config after successful save
        originalConfigRef.current = savedConfig;
        updateSearchConfig(selectedAgent, savedConfig);
        onConfigLoaded?.(savedConfig);
        if (!automatic) message.success(t("agentConfig.saveSuccess"));
      } catch (err) {
        if (err && typeof err === "object" && "errorFields" in err)
          return false;
        if (automatic) throw err;
        const errMsg =
          err instanceof Error ? err.message : t("agentConfig.saveFailed");
        message.error(errMsg);
      } finally {
        setSaving(false);
      }
    },
    [
      form,
      owner,
      approvalLevel,
      selectedAgent,
      onConfigLoaded,
      updateSearchConfig,
      message,
      t,
    ],
  );

  const handleSave = useCallback(
    (automatic = false) => {
      const task = persist(automatic);
      track(owner, task);
      return task;
    },
    [owner, persist],
  );
  const {
    edit: scheduleSave,
    flush: flushSave,
    resetFailure,
    state: formState,
    drain,
  } = useRuntimeSave(() => handleSave(true), restored);
  const retryLoad = useCallback(() => {
    resetFailure();
    return fetchConfig();
  }, [fetchConfig, resetFailure]);
  useEffect(
    () => () => {
      if (pending.has(owner)) track(owner, drain());
    },
    [owner, drain],
  );

  const handleLanguageChange = useCallback(
    (value: string): void => {
      if (value === language) return;
      const requestId = latestConfigRequestRef.current;
      const current = () =>
        requestId === latestConfigRequestRef.current &&
        useAgentStore.getState().selectedAgent === selectedAgent;
      Modal.confirm({
        title: t("agentConfig.languageConfirmTitle"),
        content: (
          <span style={{ whiteSpace: "pre-line" }}>
            {t("agentConfig.languageConfirmContent")}
          </span>
        ),
        okText: t("agentConfig.languageConfirmOk"),
        cancelText: t("common.cancel"),
        onOk: async () => {
          if (!current()) return;
          setSavingLang(true);
          try {
            const resp = await api.updateAgentLanguage(value);
            if (!current()) return;
            setLanguage(resp.language);
            if (resp.copied_files && resp.copied_files.length > 0) {
              message.success(
                t("agentConfig.languageSaveSuccessWithFiles", {
                  count: resp.copied_files.length,
                }),
              );
            } else {
              message.success(t("agentConfig.languageSaveSuccess"));
            }
          } catch (err) {
            if (!current()) return;
            const errMsg =
              err instanceof Error
                ? err.message
                : t("agentConfig.languageSaveFailed");
            message.error(errMsg);
          } finally {
            setSavingLang(false);
          }
        },
      });
    },
    [language, message, t, selectedAgent],
  );

  const zoneRevision = useRef(useZone.getState().revision);
  const {
    edit: scheduleTimezoneSave,
    flush: flushTimezone,
    drain: drainTimezone,
  } = useRuntimeSave(
    () => saveZone(zoneRevision.current),
    timezoneState === "failed",
  );
  const handleTimezoneChange = useCallback(
    (value: string) => {
      const zone = useZone.getState();
      if (value === zone.value) return;
      zoneRevision.current = zone.revision + 1;
      useZone.setState({
        value,
        status: "draft",
        revision: zoneRevision.current,
      });
      scheduleTimezoneSave();
    },
    [scheduleTimezoneSave],
  );

  return {
    form,
    loading,
    saving,
    error,
    language,
    savingLang,
    timezone,
    savingTimezone: timezoneState === "saving",
    scheduleSave,
    // Section changes drain pending edits. Only Retry requeues a rejection.
    navigate: async () =>
      (await Promise.all([drain(), drainTimezone()])).every(Boolean),
    flushSave,
    formState,
    timezoneState,
    flushTimezone,
    approvalLevel,
    setApprovalLevel,
    configLoadRevision,
    fetchConfig: retryLoad,
    handleSave,
    handleLanguageChange,
    handleTimezoneChange,
  };
}
