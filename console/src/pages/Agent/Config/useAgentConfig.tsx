import { useState, useEffect, useCallback, useContext, useRef } from "react";
import { Form, Modal } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import type { AgentsRunningConfig, RerankerConfig } from "../../../api/types";
import { useAutoSave } from "../../../hooks/useAutoSave";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { useAgentStore } from "../../../stores/agentStore";
import { CONTEXT_MANAGER_BACKEND_MAPPINGS } from "../../../constants/backendMappings";
import type { ToolExecutionLevel } from "./components/ToolExecutionLevelCard";
import { SettingsRuntimeConfigContext } from "../../SettingsCenter/SettingsSearchRequest";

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
  const [timezone, setTimezone] = useState<string>("UTC");
  const [savingTimezone, setSavingTimezone] = useState(false);
  const [approvalLevel, setApprovalLevel] =
    useState<ToolExecutionLevel>("AUTO");
  // Monotonic successful-load counter. Consumers that derive local UI state
  // from the loaded config (e.g. the reranker section's default expansion)
  // can resynchronise on every load. Reset reloads the persisted config, so a
  // watched field may come back with the same value and only this counter
  // changes.
  const [configLoadRevision, setConfigLoadRevision] = useState(0);
  const [persistedRerankerConfig, setPersistedRerankerConfig] = useState<{
    agentId: string;
    config: RerankerConfig;
    revision?: string;
  }>();
  const originalConfigRef = useRef<AgentsRunningConfig | null>(null);
  const latestConfigRequestRef = useRef(0);

  const fetchConfig = useCallback(async () => {
    const requestId = ++latestConfigRequestRef.current;
    const requestedAgent = selectedAgent || "default";
    const isCurrentRequest = () =>
      requestId === latestConfigRequestRef.current &&
      (useAgentStore.getState().selectedAgent || "default") === requestedAgent;

    setLoading(true);
    setError(null);
    try {
      const [config, langResp, tzResp] = await Promise.all([
        api.getAgentRunningConfig(),
        api.getAgentLanguage(),
        api.getUserTimezone(),
      ]);
      if (!isCurrentRequest()) return;

      const loadedLevel = (
        config.approval_level || "AUTO"
      ).toUpperCase() as ToolExecutionLevel;
      setApprovalLevel(loadedLevel);
      const contextBackend =
        config.context_manager_backend in CONTEXT_MANAGER_BACKEND_MAPPINGS
          ? config.context_manager_backend
          : "light";
      const memoryBackend = config.memory_manager_backend || "remelight";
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
        light_context_config: config.light_context_config,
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
      setPersistedRerankerConfig({
        agentId: requestedAgent,
        config: config.reme_light_memory_config.reranker_config,
        revision: config.reranker_config_revision ?? undefined,
      });
      updateSearchConfig(selectedAgent, config);
      onConfigLoaded?.(config);
      setConfigLoadRevision((revision) => revision + 1);

      setLanguage(langResp.language);
      setTimezone(tzResp.timezone || "UTC");
    } catch (err) {
      if (!isCurrentRequest()) return;

      const errMsg =
        err instanceof Error ? err.message : t("agentConfig.loadFailed");
      setError(errMsg);
    } finally {
      if (isCurrentRequest()) setLoading(false);
    }
  }, [form, t, selectedAgent, onConfigLoaded, updateSearchConfig]);

  useEffect(() => {
    fetchConfig();
  }, [fetchConfig]);

  const handleSave = useCallback(
    async (automatic = false) => {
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
        delete configToSave.reranker_config_revision;

        const savedConfig = automatic
          ? await api.updateAgentRunningConfig(
              configToSave,
              selectedAgent || "default",
            )
          : await api.updateAgentRunningConfig(configToSave);

        // Update original config after successful save
        originalConfigRef.current = savedConfig;
        setPersistedRerankerConfig({
          agentId: selectedAgent || "default",
          config: savedConfig.reme_light_memory_config.reranker_config,
          revision: savedConfig.reranker_config_revision ?? undefined,
        });
        setConfigLoadRevision((revision) => revision + 1);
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
      approvalLevel,
      selectedAgent,
      onConfigLoaded,
      updateSearchConfig,
      message,
      t,
    ],
  );

  const handleLanguageChange = useCallback(
    (value: string): void => {
      if (value === language) return;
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
          setSavingLang(true);
          try {
            const resp = await api.updateAgentLanguage(value);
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
    [language, message, t],
  );

  const timezoneDraft = useRef(timezone);
  const { schedule: scheduleTimezoneSave } = useAutoSave(async () => {
    setSavingTimezone(true);
    try {
      await api.updateUserTimezone(timezoneDraft.current);
    } finally {
      setSavingTimezone(false);
    }
  });
  const handleTimezoneChange = useCallback(
    (value: string) => {
      if (value === timezone) return;
      timezoneDraft.current = value;
      setTimezone(value);
      scheduleTimezoneSave();
    },
    [timezone, scheduleTimezoneSave],
  );

  return {
    form,
    loading,
    saving,
    error,
    language,
    savingLang,
    timezone,
    savingTimezone,
    approvalLevel,
    setApprovalLevel,
    configLoadRevision,
    persistedRerankerConfig,
    fetchConfig,
    handleSave,
    handleLanguageChange,
    handleTimezoneChange,
  };
}
