import {
  RuntimeZoneContext,
  ConfigAutoSaveContext,
} from "./configAutoSaveContext";
import { RuntimeWorkbench } from "./components/RuntimeWorkbench";
import { RuntimeSearch } from "./components/RuntimeSearch";
import { useSettingsSearchTarget } from "@/pages/SettingsCenter/useSettingsSearchTarget";
import type { SettingsSearchTarget } from "@/plugins/settingsSearch";
import { useSettingsSearchRequest } from "@/pages/SettingsCenter/SettingsSearchRequest";
import {
  useLayoutEffect,
  useState,
  useRef,
  useMemo,
  useEffect,
  useCallback,
} from "react";
import { Button, Form } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import { useMatch, useSearchParams } from "react-router-dom";
import { useAgentConfig } from "./useAgentConfig.tsx";
import {
  ReactAgentCard,
  LlmRetryCard,
  LlmRateLimiterCard,
  ToolExecutionLevelCard,
  AgentLoopCard,
  EmbeddingModelCard,
} from "./components";
import { PageHeader } from "@/components/PageHeader";
import {
  CONTEXT_MANAGER_BACKEND_MAPPINGS,
  MEMORY_MANAGER_BACKEND_MAPPINGS,
} from "@/constants/backendMappings";
import api from "@/api";
import type { AgentsRunningConfig } from "@/api/types";
import { useAgentStore } from "@/stores/agentStore";
import styles from "./index.module.less";
import { MemoryMaintenanceContext } from "./memoryMaintenanceContext";
import { useReMeRuntimeStatus } from "./useReMeRuntimeStatus";
import { getEmbeddingConfigFingerprint } from "./components/embeddingUtils";
import { useMemoryBackends } from "@/plugins/memoryBackends";
import { handleRerankerFieldsChange } from "./rerankerVisibility";

function AgentConfigPage() {
  // Keep the old form alive for its final agent-bound flush. A new agent
  // must never inherit preserved fields or an in-flight validation.
  const agent = useAgentStore((state) => state.selectedAgent);
  return <AgentEditor key={agent || "default"} />;
}

function AgentEditor() {
  const content = useRef<HTMLDivElement>(null);
  const embedded = useMatch("/settings/agent-config");
  const request = useSettingsSearchRequest("agent-config");
  const origin = useRef<Element | null>(null);
  useLayoutEffect(() => {
    if (request) origin.current = document.activeElement;
  }, [request]);
  const [target, setTarget] = useState<SettingsSearchTarget | null>(null);
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  // Wait for the router to select the tab before locating its field.
  // Otherwise the locator can click the old navigation a second time.
  const activeTarget =
    target?.query?.tab && target.query.tab !== searchParams.get("tab")
      ? null
      : target;
  useSettingsSearchTarget(content, activeTarget, "agent-config");
  const setSection = (key: string | null) => {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      if (key) next.set("tab", key);
      else next.delete("tab");
      return next;
    });
  };
  const [needsReindex, setNeedsReindex] = useState(false);
  const [localReindexing, setLocalReindexing] = useState(false);
  const [persistedEmbeddingFingerprint, setPersistedEmbeddingFingerprint] =
    useState<string>();
  const [rerankerExpanded, setRerankerExpanded] = useState(false);
  const syncReindexRequirement = useCallback((config: AgentsRunningConfig) => {
    setNeedsReindex(config.reme_light_memory_config.needs_reindex === true);
    setPersistedEmbeddingFingerprint(
      getEmbeddingConfigFingerprint(
        config.reme_light_memory_config.embedding_model_config,
      ),
    );
  }, []);
  const {
    form,
    loading,
    error,
    language,
    saving,
    savingLang,
    timezone,
    savingTimezone,
    timezoneState,
    flushTimezone,
    approvalLevel,
    setApprovalLevel,
    configLoadRevision,
    fetchConfig,
    scheduleSave,
    navigate: flush,
    flushSave,
    formState,
    handleLanguageChange,
    handleTimezoneChange,
  } = useAgentConfig(syncReindexRequirement);

  const strategy = Form.useWatch(["light_context_config", "strategy"], {
    form,
    preserve: true,
  });
  const llmRetryEnabled =
    Form.useWatch("llm_retry_enabled", { form, preserve: true }) ?? true;
  const contextBackend =
    Form.useWatch("context_manager_backend", { form, preserve: true }) ||
    "light";
  const memoryBackend =
    Form.useWatch("memory_manager_backend", { form, preserve: true }) ||
    "remelight";
  const memoryBackends = useMemoryBackends();
  const { selectedAgent, agents } = useAgentStore();
  const agent = agents.find((item) => item.id === selectedAgent);
  const windowRequest = useRef(0);
  const { runtimeStatus, diagnosticsStatus, checkMemoryStatus } =
    useReMeRuntimeStatus(memoryBackend === "remelight");
  const remoteReindexing =
    runtimeStatus.type === "healthy" && runtimeStatus.data.reindexing;
  const reindexing = localReindexing || remoteReindexing;

  useEffect(() => {
    if (runtimeStatus.type === "healthy") {
      setNeedsReindex(runtimeStatus.data.embedding_reindex_required);
    }
  }, [runtimeStatus]);

  const [maxInputLength, setMaxInputLength] = useState(131072);
  const refreshEffectiveContextWindow = useCallback(() => {
    const revision = ++windowRequest.current;
    return api
      .getActiveModels({
        scope: "effective",
        agent_id: selectedAgent || undefined,
      })
      .then((info) => {
        if (revision !== windowRequest.current) return;
        if (info.effective_max_input_length != null) {
          setMaxInputLength(info.effective_max_input_length);
          return;
        }
        if (info.active_llm) {
          return api.listProviders().then((providers) => {
            if (revision !== windowRequest.current) return;
            const provider = providers.find(
              (p) => p.id === info.active_llm?.provider_id,
            );
            const all = [
              ...(provider?.models ?? []),
              ...(provider?.extra_models ?? []),
            ];
            const model = all.find(
              (item) => item.id === info.active_llm?.model,
            );
            if (model?.max_input_length != null) {
              setMaxInputLength(model.max_input_length);
            }
          });
        }
      })
      .catch(() => {});
  }, [selectedAgent]);

  useEffect(() => {
    refreshEffectiveContextWindow();
  }, [refreshEffectiveContextWindow]);

  useEffect(() => {
    const handleVisibility = () => {
      if (document.visibilityState === "visible") {
        refreshEffectiveContextWindow();
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [refreshEffectiveContextWindow]);

  const dynamicTabs = useMemo(() => {
    const baseTabs = [
      {
        key: "reactAgent",
        label: (
          <span className={styles.tabLabel}>
            {t("agentConfig.reactAgentTitle")}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <ReactAgentCard
              language={language}
              savingLang={savingLang}
              onLanguageChange={handleLanguageChange}
              timezone={timezone}
              savingTimezone={savingTimezone}
              onTimezoneChange={handleTimezoneChange}
            />
          </div>
        ),
      },
      {
        key: "agentLoop",
        label: (
          <span className={styles.tabLabel}>
            {t("agentConfig.agentLoopTitle", "Agent Loop Settings")}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <AgentLoopCard localSearch={activeTarget} />
          </div>
        ),
      },
      {
        key: "llmRetry",
        label: (
          <span className={styles.tabLabel}>
            {t("agentConfig.llmRetryTitle")}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <LlmRetryCard llmRetryEnabled={llmRetryEnabled} />
          </div>
        ),
      },
      {
        key: "llmRateLimiter",
        label: (
          <span className={styles.tabLabel}>
            {t("agentConfig.llmRateLimiterTitle")}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <LlmRateLimiterCard />
          </div>
        ),
      },
    ];

    const contextMapping = CONTEXT_MANAGER_BACKEND_MAPPINGS[contextBackend];
    if (contextMapping) {
      const ContextComponent = contextMapping.component;
      baseTabs.push({
        key: contextMapping.tabKey,
        label: (
          <span className={styles.tabLabel}>
            {t(`agentConfig.${contextMapping.tabKey}Title`)}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <ContextComponent maxInputLength={maxInputLength} />
          </div>
        ),
      });
    }

    const memoryExtension = memoryBackends.find(
      (backend) => backend.id === memoryBackend,
    );
    const memoryMapping = MEMORY_MANAGER_BACKEND_MAPPINGS[memoryBackend];
    const MemoryComponent =
      memoryMapping?.component || memoryExtension?.ConfigComponent;
    if (MemoryComponent) {
      const tabKey =
        memoryMapping?.tabKey ||
        memoryExtension?.tabKey ||
        `${memoryBackend}Memory`;
      baseTabs.push({
        key: tabKey,
        label: (
          <span className={styles.tabLabel}>
            {memoryMapping
              ? t(`agentConfig.${memoryMapping.tabKey}Title`)
              : memoryExtension?.label || memoryBackend}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <MemoryComponent />
          </div>
        ),
      });
    }

    if (memoryBackend === "remelight") {
      baseTabs.push({
        key: "embeddingModel",
        label: (
          <span className={styles.tabLabel}>
            {t("agentConfig.embeddingModelTitle")}
          </span>
        ),
        children: (
          <div className={styles.tabContent}>
            <EmbeddingModelCard />
          </div>
        ),
      });
    }

    // Add Tool Execution Level tab
    baseTabs.push({
      key: "toolExecutionLevel",
      label: (
        <span className={styles.tabLabel}>
          {t("agentConfig.toolExecutionLevelTitle")}
        </span>
      ),
      children: (
        <div className={styles.tabContent}>
          <ToolExecutionLevelCard
            agentId={selectedAgent || "default"}
            value={approvalLevel}
            onChange={(value) => {
              setApprovalLevel(value);
              scheduleSave();
            }}
            disabled={saving}
          />
        </div>
      ),
    });

    return baseTabs;
  }, [
    activeTarget,
    t,
    language,
    savingLang,
    saving,
    scheduleSave,
    timezone,
    savingTimezone,
    handleLanguageChange,
    handleTimezoneChange,
    llmRetryEnabled,
    maxInputLength,
    contextBackend,
    memoryBackend,
    memoryBackends,
    approvalLevel,
    selectedAgent,
    setApprovalLevel,
  ]);

  if (loading) {
    return (
      <div className={styles.configPage} data-settings-frame="">
        <div className={styles.centerState}>
          <span className={styles.stateText}>{t("common.loading")}</span>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className={styles.configPage} data-settings-frame="">
        <div className={styles.centerState}>
          <span role="alert" className={styles.stateTextError}>
            {error}
          </span>
          <Button size="small" onClick={fetchConfig} style={{ marginTop: 12 }}>
            {t("environments.retry")}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.configPage} data-settings-frame="">
      <PageHeader
        className={styles.header}
        current={t("agentConfig.title")}
        afterBreadcrumb={
          !embedded && (
            <span className={styles.scope}>
              {t("runtimeDesign.agentScope", {
                name: agent?.name || selectedAgent || "default",
              })}
            </span>
          )
        }
        extra={
          !embedded && (
            <RuntimeSearch
              availability={{ strategy, memoryBackend }}
              onChoose={async (next) => {
                const source = document.activeElement;
                if (
                  !(await flush()) ||
                  !content.current ||
                  document.activeElement !== source
                )
                  return;
                origin.current = source;
                if (next.query?.tab) setSection(next.query.tab);
                setTarget(next);
              }}
            />
          )
        }
      />
      <div className={styles.content} ref={content}>
        {activeTarget?.hint && (
          <div className={styles.feedback}>{activeTarget.hint}</div>
        )}
        <MemoryMaintenanceContext.Provider
          value={{
            needsReindex,
            setNeedsReindex,
            reindexing,
            setReindexing: setLocalReindexing,
            persistedEmbeddingFingerprint,
            setPersistedEmbeddingFingerprint,
            openMemorySettings: () =>
              document
                .querySelector('[data-runtime-key="remeLightMemory"]')
                ?.scrollIntoView({ block: "start", behavior: "smooth" }),
            runtimeStatus,
            diagnosticsStatus,
            checkMemoryStatus,
            rerankerExpanded,
            setRerankerExpanded,
            configLoadRevision,
          }}
        >
          <RuntimeZoneContext.Provider value={timezone}>
            <ConfigAutoSaveContext.Provider value={scheduleSave}>
              <Form
                form={form}
                layout="vertical"
                className={styles.form}
                onValuesChange={scheduleSave}
                onFieldsChange={handleRerankerFieldsChange(
                  form,
                  setRerankerExpanded,
                )}
              >
                <RuntimeWorkbench
                  items={dynamicTabs}
                  searchOrigin={origin}
                  initialKey={searchParams.get("tab")}
                  onSectionChange={(key) => {
                    setTarget(null);
                    setSection(key);
                    content.current?.scrollTo?.(0, 0);
                  }}
                  onNavigate={flush}
                />
              </Form>
            </ConfigAutoSaveContext.Provider>
          </RuntimeZoneContext.Provider>
        </MemoryMaintenanceContext.Provider>
      </div>
      <div role="status" className={styles.feedback}>
        {(
          [
            [formState, "agentConfig.title", flushSave],
            [timezoneState, "agentConfig.timezone", flushTimezone],
          ] as const
        ).map(
          ([state, label, retry]) =>
            state !== "idle" && (
              <div key={label} data-state={state}>
                {t(label)} · {t(`runtimeDesign.save.${state}`)}
                {state === "failed" && (
                  <Button size="small" onClick={() => void retry()}>
                    {t("common.retry")}
                  </Button>
                )}
              </div>
            ),
        )}
      </div>
    </div>
  );
}

export default AgentConfigPage;
