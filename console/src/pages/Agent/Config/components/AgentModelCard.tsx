import page from "../index.module.less";
import { AgentModelSettings } from "@/pages/Chat/ModelSelector/AgentModelSettings";
import { ModelChoice } from "@/pages/Chat/ModelSelector/ModelChoice";
import { buildEligibleProviders } from "@/pages/Chat/ModelSelector/modelSelectorModels";
import { agentsApi } from "@/api/modules/agents";
import { providerApi } from "@/api/modules/provider";
import type { ActiveModelsInfo, ProviderInfo } from "@/api/types";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAgentStore } from "@/stores/agentStore";
import { Link, useMatch } from "react-router-dom";
import { ExternalLink, LoaderCircle, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Tooltip } from "antd";
import { useTranslation } from "react-i18next";

import styles from "./AgentModelCard.module.less";

export function AgentModelCard() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const agents = useAgentStore((state) => state.agents);
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const refreshAgents = useAgentStore((state) => state.refreshAgents);
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [activeModels, setActiveModels] = useState<ActiveModelsInfo | null>(
    null,
  );
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const loadRevision = useRef(0);
  const inSettings = useMatch("/settings/*");
  const openedDirectory = useRef<string>();

  const loadData = useCallback(async () => {
    const revision = ++loadRevision.current;
    setLoading(true);
    const [providersResult, activeModelsResult, agentsResult] =
      await Promise.allSettled([
        providerApi.listProviders(),
        providerApi.getActiveModels({ scope: "global" }),
        refreshAgents(),
      ]);

    if (revision !== loadRevision.current) return;
    if (providersResult.status === "fulfilled") {
      setProviders(providersResult.value);
    }
    if (activeModelsResult.status === "fulfilled") {
      setActiveModels(activeModelsResult.value);
    }
    setLoadError(
      [providersResult, activeModelsResult, agentsResult].some(
        (result) => result.status === "rejected",
      ),
    );
    setLoading(false);
  }, [refreshAgents]);

  useEffect(() => {
    openedDirectory.current = undefined;
    void loadData();
    return () => {
      loadRevision.current += 1;
    };
  }, [loadData, selectedAgent]);

  // The directory opens separately so uncommitted runtime edits stay mounted.
  // Re-read the available choices on return, without selecting a default.
  const onReturn = useCallback(() => {
    if (!selectedAgent || openedDirectory.current !== selectedAgent || busy)
      return;
    openedDirectory.current = undefined;
    void loadData();
  }, [busy, loadData, selectedAgent]);
  useEffect(() => {
    window.addEventListener("focus", onReturn);
    return () => window.removeEventListener("focus", onReturn);
  }, [onReturn]);

  const agent = agents.find((item) => item.id === selectedAgent);
  const eligibleProviders = useMemo(
    () => buildEligibleProviders(providers),
    [providers],
  );
  const decisionProviders = useMemo(
    () => buildEligibleProviders(providers, "decision"),
    [providers],
  );

  if (!selectedAgent || (agent?.backend && agent.backend !== "qwenpaw")) {
    return null;
  }

  async function saveModel(value?: string) {
    if (!agent) return;
    setBusy(true);
    try {
      if (value) {
        await providerApi.setActiveLlm({
          scope: "agent",
          agent_id: agent.id,
          ...JSON.parse(value),
        });
      } else {
        await agentsApi.updateModelSettings(agent.id, { active_model: null });
      }
      await refreshAgents();
    } catch (error) {
      message.error(String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className={styles.section} aria-label={t("models.agentDefaults")}>
      <div className={styles.heading}>
        <h2 title={t("models.agentRuntimeHint")}>{t("models.llmTitle")}</h2>
        <Link
          to={inSettings ? "/settings/models" : "/models"}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={t("models.openProvidersTab")}
          onClick={() => {
            openedDirectory.current = selectedAgent;
          }}
        >
          {t("models.providersTitle")}
          <ExternalLink size={14} aria-hidden />
        </Link>
      </div>
      <div
        className={page.workspaceGroup}
        onFocusCapture={onReturn}
        onPointerDownCapture={onReturn}
      >
        {loadError && (
          <div className={styles.loadError} role="alert">
            <span>{t("models.agentRuntimeLoadFailed")}</span>
            <button
              type="button"
              disabled={loading}
              onClick={() => void loadData()}
            >
              {loading ? t("common.loading") : t("common.retry")}
            </button>
          </div>
        )}
        {loading && !agent ? (
          <div className={styles.loading} role="status">
            <LoaderCircle className={styles.spin} size={16} />
            <span>{t("common.loading")}</span>
          </div>
        ) : agent ? (
          <>
            <div
              className={page.workspaceRow}
              data-setting-block=""
              data-settings-target="models.primaryModel"
            >
              <div className={page.workspaceLabel}>
                <span>{t("models.primaryModel")}</span>
                {!agent.active_model && activeModels?.active_llm?.model && (
                  <small>{t("thinkingControl.modelSource.global")}</small>
                )}
              </div>
              <div className={styles.choiceControl}>
                <ModelChoice
                  ariaLabel={t("models.primaryModel")}
                  value={agent.active_model}
                  label={
                    agent.active_model?.model ||
                    activeModels?.active_llm?.model ||
                    t("thinkingControl.modelSource.global")
                  }
                  disabled={busy}
                  onChange={(value) => void saveModel(JSON.stringify(value))}
                />
                {agent.active_model && (
                  <Tooltip title={t("thinkingControl.modelSource.global")}>
                    <button
                      type="button"
                      disabled={busy}
                      aria-label={t("thinkingControl.modelSource.global")}
                      onClick={() => void saveModel()}
                    >
                      <RotateCcw size={16} />
                    </button>
                  </Tooltip>
                )}
              </div>
            </div>
            <AgentModelSettings
              expanded
              autoSave
              surface="settings"
              key={agent.id}
              agentId={agent.id}
              providers={eligibleProviders}
              decisionProviders={decisionProviders}
              activeProviderId={
                agent.active_model?.provider_id ??
                activeModels?.active_llm?.provider_id
              }
              activeModelId={
                agent.active_model?.model ?? activeModels?.active_llm?.model
              }
            />
          </>
        ) : null}
      </div>
    </section>
  );
}
