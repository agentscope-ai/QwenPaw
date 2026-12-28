import actionPaint from "@/styles/primaryAction.module.less";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  Empty,
  Modal,
  Pagination,
  Progress,
  Spin,
  Steps,
  Tag,
} from "antd";
import {
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  PackageOpen,
} from "lucide-react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { getAgentDisplayName } from "@/utils/agentDisplayName";
import { PageHeader } from "@/components/PageHeader";
import { useAgentStore } from "@/stores/agentStore";
import { supportsPortabilityImport } from "@/utils/agentBackend";
import type {
  ImportAssetResult,
  ImportAssetState,
  ImportProviderSnapshot,
  ImportSelection,
  ImportSource,
} from "../../api/types/import";
import { useImportJob } from "./useImportJob";
import styles from "./index.module.less";

const GROUPS = ["memory", "cron", "skill", "mcp", "plugin"] as const;
const ASSET_PAGE_SIZE = 100;
const isSelectable = (asset: ImportAssetResult) => !asset.blocked_reason;
const FIELDS = {
  memory: "memory",
  cron: "cron",
  skill: "skills",
  mcp: "mcp",
  plugin: "plugins",
} as const;
const COLORS: Record<ImportAssetState, string> = {
  pending: "default",
  repairing: "processing",
  ready: "success",
  failed: "error",
  succeeded: "success",
  existing: "warning",
};

type RetryAsset = {
  provider: ImportProviderSnapshot;
  asset: ImportAssetResult;
};

const retryKey = ({ provider, asset }: RetryAsset) =>
  `${provider.source}:${asset.asset_type}:${asset.source_id}`;

function retrySelection(items: RetryAsset[]) {
  return items.reduce<Partial<Record<ImportSource, ImportSelection>>>(
    (selection, { provider, asset }) => {
      const source = (selection[provider.source] ??= { sessions: false });
      const field = FIELDS[asset.asset_type];
      source[field] = [...(source[field] ?? []), asset.source_id];
      return selection;
    },
    {},
  );
}

function AssetStatus({ asset }: { asset: ImportAssetResult }) {
  const { t } = useTranslation();
  const state = asset.state;
  const fallback =
    asset.state === "failed"
      ? t("portabilityImport.hints.failed")
      : asset.state === "succeeded" && asset.enabled === false
      ? t(
          asset.asset_type === "cron"
            ? "portabilityImport.hints.cronReview"
            : "portabilityImport.hints.disabled",
        )
      : "";
  return (
    <>
      <Tag color={COLORS[asset.state]}>
        {t(`portabilityImport.states.${state}`)}
      </Tag>
      {(asset.message || fallback) && (
        <span className={styles.note}>{asset.message || fallback}</span>
      )}
    </>
  );
}

const conversationsDone = (provider: ImportProviderSnapshot) =>
  provider.sessions_total > 0 &&
  provider.sessions_processed >= provider.sessions_total;

function ConversationStatus({
  provider,
}: {
  provider: ImportProviderSnapshot;
}) {
  const { t } = useTranslation();
  if (provider.state === "failed") {
    return (
      <Tag color="error">{t("portabilityImport.sessionStates.failed")}</Tag>
    );
  }
  if (provider.state === "completed" || conversationsDone(provider)) {
    return (
      <Tag color="success">
        {t("portabilityImport.sessionStates.succeeded", {
          count: provider.sessions_imported,
          total: provider.sessions_total,
        })}
      </Tag>
    );
  }
  return (
    <Tag color="processing">
      {t("portabilityImport.sessionStates.importing", {
        count: provider.sessions_processed,
        total: provider.sessions_total,
      })}
    </Tag>
  );
}

function completion(providers: ImportProviderSnapshot[]) {
  const assets = providers.flatMap((provider) => provider.assets);
  const sessionRows = providers.filter(
    (provider) => provider.selection.sessions && provider.sessions_total,
  );
  const doneAssets = assets.reduce(
    (total, asset) =>
      total +
      (["failed", "succeeded", "existing"].includes(asset.state)
        ? 1
        : asset.state === "ready"
        ? 0.5
        : 0),
    0,
  );
  const doneSessions = sessionRows.filter(
    (provider) =>
      ["completed", "failed"].includes(provider.state) ||
      conversationsDone(provider),
  ).length;
  const total = assets.length + sessionRows.length;
  return total ? Math.round(((doneAssets + doneSessions) / total) * 100) : 0;
}

export default function ImportPage() {
  const { t } = useTranslation();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const currentAgent = useAgentStore(({ selectedAgent, agents }) =>
    agents.find((agent) => agent.id === selectedAgent),
  );

  if (!currentAgent) {
    return <AgentLookup key={selectedAgent} target={selectedAgent} />;
  }

  if (supportsPortabilityImport(currentAgent)) {
    return <ImportWorkflow key={currentAgent.id} />;
  }

  return (
    <div className={styles.content}>
      <Alert
        type="info"
        showIcon
        message={t("portabilityImport.qwenpawOnly")}
      />
    </div>
  );
}

// The collapsed sidebar does not mount the agent selector. Share its
// in-flight lookup, but never substitute another agent for the import target.
function AgentLookup({ target }: { target: string }) {
  const { t } = useTranslation();
  const refresh = useAgentStore((state) => state.refreshAgents);
  const empty = useAgentStore((state) => !state.agents.length);
  const [status, setStatus] = useState<"loading" | "failed" | "missing">(
    "loading",
  );

  useEffect(() => {
    if (status !== "loading") return;
    let active = true;
    void refresh().then(
      () => active && setStatus("missing"),
      () => active && setStatus("failed"),
    );
    return () => {
      active = false;
    };
  }, [refresh, status]);

  return (
    <div className={styles.page} data-settings-frame="">
      <PageHeader current={t("portabilityImport.title")} />
      <main className={styles.content}>
        {status === "loading" ? (
          <Spin />
        ) : (
          <Alert
            showIcon
            type={status === "failed" ? "error" : "warning"}
            message={t(
              status === "failed"
                ? "agent.loadFailed"
                : "agent.directory.empty",
            )}
            description={
              status === "missing" && empty
                ? `${t("agent.directory.list")} (0)`
                : t("portabilityImport.targetAgent", { agent: target })
            }
            action={
              <Button onClick={() => setStatus("loading")}>
                {t("common.retry")}
              </Button>
            }
          />
        )}
      </main>
    </div>
  );
}

function ImportWorkflow() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const {
    sources,
    job,
    selectedAgent,
    loading,
    error,
    requirement,
    detectError,
    detect,
    scan,
    start,
    retry,
    cancel,
    reset,
  } = useImportJob();
  const manageHarness = (pluginId: string, state: string) =>
    navigate(
      `/market?tab=plugins&view=${
        state === "missing" ? "official" : "installed"
      }&plugin=${encodeURIComponent(pluginId)}`,
    );
  const [sourceSelections, setSourceSelections] = useState<
    Record<string, ImportSource[]>
  >({});
  const selectedSources = (sourceSelections[selectedAgent] ?? []).filter(
    (key) =>
      sources.some(
        (source) =>
          source.source === key &&
          source.plugin_state === "available" &&
          source.detected,
      ),
  );
  const reducedMotion = useReducedMotion();
  const targetId = job?.agent_id ?? selectedAgent;
  const targetAgent = useAgentStore(({ agents }) =>
    agents.find((agent) => agent.id === targetId),
  );
  const scanningSources = loading && sources.length > 0;
  const routeSources = job
    ? job.providers.map((provider) => provider.source)
    : selectedSources;
  const [selections, setSelections] = useState<
    Record<string, Partial<Record<ImportSource, ImportSelection>>>
  >({});
  const [retryKeys, setRetryKeys] = useState<Record<string, string[]>>({});
  const [confirmRetry, setConfirmRetry] = useState(false);
  const [pluginAction, setPluginAction] = useState<"start" | "retry" | null>(
    null,
  );
  const [pluginConfirmed, setPluginConfirmed] = useState(false);
  const [assetPages, setAssetPages] = useState<Record<string, number>>({});
  const selectionKey = job?.job_id ?? "";
  const currentSelections = useMemo(
    () => selections[selectionKey] ?? {},
    [selectionKey, selections],
  );

  const updateSources = useCallback(
    (update: (sources: ImportSource[]) => ImportSource[]) =>
      setSourceSelections((current) => ({
        ...current,
        [selectedAgent]: update(current[selectedAgent] ?? []),
      })),
    [selectedAgent],
  );

  useEffect(() => {
    void detect().catch(() => undefined);
  }, [detect]);
  useEffect(() => {
    if (
      !job &&
      !loading &&
      !detectError &&
      sources.length &&
      !sourceSelections[selectedAgent]
    ) {
      updateSources(() =>
        sources
          .filter(
            (source) => source.detected && source.plugin_state === "available",
          )
          .map((source) => source.source),
      );
    }
  }, [
    detectError,
    job,
    loading,
    selectedAgent,
    sourceSelections,
    sources,
    updateSources,
  ]);
  useEffect(() => {
    if (
      job?.state !== "awaiting_selection" ||
      !selectionKey ||
      Object.keys(currentSelections).length
    ) {
      return;
    }
    if (!job.providers.some((provider) => provider.state === "ready")) return;
    setSelections((current) => ({
      ...current,
      [selectionKey]: Object.fromEntries(
        job.providers
          .filter((provider) => provider.state === "ready")
          .map((provider) => [provider.source, provider.selection]),
      ),
    }));
  }, [currentSelections, job, selectionKey]);
  useEffect(() => {
    setAssetPages({});
    setConfirmRetry(false);
    setPluginAction(null);
    setPluginConfirmed(false);
  }, [selectionKey]);

  const current = !job
    ? 0
    : ["scanning", "awaiting_selection"].includes(job.state)
    ? 1
    : 2;
  const isDone = Boolean(
    job &&
      ["completed", "completed_with_issues", "failed", "interrupted"].includes(
        job.state,
      ),
  );
  const content = useRef<HTMLElement>(null);
  useEffect(() => {
    if (content.current) content.current.scrollTop = 0;
  }, [current, isDone, error, job?.job_id]);
  const failureCount =
    job?.providers.reduce(
      (count, provider) =>
        count +
        provider.assets.filter((asset) => asset.state === "failed").length,
      0,
    ) ?? 0;
  const hasIssues = isDone && job?.state !== "completed";
  const isCancelling = job?.state === "cancelling";
  const sourceDetectionFailed = !job && Boolean(detectError);
  const percent = useMemo(() => completion(job?.providers ?? []), [job]);

  const updateSelection = (
    source: ImportSource,
    update: (selection: ImportSelection) => ImportSelection,
  ) => {
    if (!selectionKey) return;
    setSelections((current) => ({
      ...current,
      [selectionKey]: {
        ...current[selectionKey],
        [source]: update(current[selectionKey]?.[source] ?? {}),
      },
    }));
  };

  const failedAssets = useMemo<RetryAsset[]>(
    () =>
      job?.providers.flatMap((provider) =>
        provider.assets
          .filter((asset) => asset.state === "failed" && isSelectable(asset))
          .map((asset) => ({ provider, asset })),
      ) ?? [],
    [job],
  );
  const selectedRetryKeySet = useMemo(
    () => new Set(retryKeys[selectionKey] ?? []),
    [retryKeys, selectionKey],
  );
  const selectedRetryAssets = failedAssets.filter(({ provider, asset }) =>
    selectedRetryKeySet.has(retryKey({ provider, asset })),
  );
  const selectedPluginNames = useMemo(
    () =>
      job?.providers.flatMap((provider) => {
        const selected = new Set(
          currentSelections[provider.source]?.plugins ?? [],
        );
        return provider.assets
          .filter(
            (asset) =>
              asset.asset_type === "plugin" && selected.has(asset.source_id),
          )
          .map((asset) => asset.name);
      }) ?? [],
    [currentSelections, job],
  );
  const retryPluginNames = selectedRetryAssets
    .filter(({ asset }) => asset.asset_type === "plugin")
    .map(({ asset }) => asset.name);
  const hasSelection = Object.values(currentSelections).some(
    (selection) =>
      selection.sessions ||
      GROUPS.some((type) => Boolean(selection[FIELDS[type]]?.length)),
  );
  const toggleRetry = (item: RetryAsset, checked: boolean) => {
    if (!selectionKey) return;
    const key = retryKey(item);
    setRetryKeys((current) => {
      const keys = new Set(current[selectionKey]);
      if (checked) keys.add(key);
      else keys.delete(key);
      return { ...current, [selectionKey]: [...keys] };
    });
  };
  const toggleAllRetries = (checked: boolean) =>
    setRetryKeys((current) => ({
      ...current,
      [selectionKey]: checked ? failedAssets.map(retryKey) : [],
    }));
  const runRetry = async (allowPluginExecution = false) => {
    const key = selectionKey;
    if (!selectedRetryAssets.length) return;
    if (retryPluginNames.length && !allowPluginExecution) {
      setConfirmRetry(false);
      setPluginConfirmed(false);
      setPluginAction("retry");
      return;
    }
    const selection = retrySelection(selectedRetryAssets);
    await retry(selection, allowPluginExecution);
    setRetryKeys((current) =>
      Object.fromEntries(Object.entries(current).filter(([id]) => id !== key)),
    );
    setConfirmRetry(false);
  };
  const startImport = () => {
    if (selectedPluginNames.length) {
      setPluginConfirmed(false);
      setPluginAction("start");
      return;
    }
    void submit(() => start(currentSelections));
  };
  const confirmPluginAction = async () => {
    if (pluginAction === "start") await start(currentSelections, true);
    else if (pluginAction === "retry") await runRetry(true);
    setPluginAction(null);
    setPluginConfirmed(false);
  };
  const pluginNames =
    pluginAction === "retry" ? retryPluginNames : selectedPluginNames;
  const submit = async (operation: () => Promise<unknown>) => {
    try {
      await operation();
    } catch {
      // The hook reports the error. Keep the selection for another attempt.
      setConfirmRetry(false);
      setPluginAction(null);
    }
  };
  const abandon = async () => {
    try {
      if ((await cancel()).state === "interrupted") reset();
    } catch {
      // The hook keeps the error visible.
    }
  };

  const toggleAsset = (
    provider: ImportProviderSnapshot,
    asset: ImportAssetResult,
    checked: boolean,
  ) => {
    if (!isSelectable(asset)) return;
    const field = FIELDS[asset.asset_type];
    updateSelection(provider.source, (selection) => {
      const values = new Set(selection[field] ?? []);
      if (checked) values.add(asset.source_id);
      else values.delete(asset.source_id);
      return { ...selection, [field]: [...values] };
    });
  };

  const toggleGroup = (
    provider: ImportProviderSnapshot,
    type: (typeof GROUPS)[number],
    checked: boolean,
  ) => {
    const field = FIELDS[type];
    const ids = provider.assets
      .filter((asset) => asset.asset_type === type && isSelectable(asset))
      .map((asset) => asset.source_id);
    updateSelection(provider.source, (selection) => ({
      ...selection,
      [field]: checked ? ids : [],
    }));
  };

  const toggleTools = (provider: ImportProviderSnapshot, checked: boolean) =>
    updateSelection(provider.source, (selection) => ({
      ...selection,
      ...Object.fromEntries(
        GROUPS.map((type) => [
          FIELDS[type],
          checked
            ? provider.assets
                .filter(
                  (asset) => asset.asset_type === type && isSelectable(asset),
                )
                .map((asset) => asset.source_id)
            : [],
        ]),
      ),
    }));

  const assetPage = (key: string) => assetPages[key] ?? 1;
  const setAssetPage = (key: string, page: number) =>
    setAssetPages((current) => ({ ...current, [key]: page }));

  return (
    <div className={styles.page} data-settings-frame="">
      <PageHeader current={t("portabilityImport.title")} />
      <main className={styles.content} ref={content}>
        {job && job.agent_id !== selectedAgent && (
          <Alert
            type="warning"
            showIcon
            message={t("portabilityImport.targetAgent", {
              agent: job.agent_id,
            })}
          />
        )}
        <Steps
          size="small"
          responsive={false}
          labelPlacement="vertical"
          current={current}
          items={[
            { title: t("portabilityImport.steps.sources") },
            { title: t("portabilityImport.steps.inventory") },
            { title: t("portabilityImport.steps.progress") },
          ]}
        />
        <section
          className={styles.route}
          aria-label={t("portabilityImport.title")}
        >
          {routeSources.length > 0 && (
            <div className={styles.routeFlow}>
              <div className={styles.routeSources}>
                <AnimatePresence initial={false}>
                  {routeSources.map((source) => (
                    <motion.span
                      key={source}
                      layout
                      className={styles.routeSource}
                      initial={{ opacity: 0, scale: reducedMotion ? 1 : 0.96 }}
                      animate={{ opacity: 1, scale: 1 }}
                      exit={{ opacity: 0, scale: reducedMotion ? 1 : 0.96 }}
                      transition={
                        reducedMotion
                          ? { duration: 0 }
                          : { type: "spring", stiffness: 360, damping: 38 }
                      }
                    >
                      {sources.find((item) => item.source === source)?.name ??
                        source}
                    </motion.span>
                  ))}
                </AnimatePresence>
              </div>
              <ArrowRight size={16} aria-hidden="true" />
              <strong>QwenPaw</strong>
            </div>
          )}
          <div className={styles.routeTarget}>
            {t("portabilityImport.targetAgent", {
              agent: targetAgent
                ? getAgentDisplayName(targetAgent, t)
                : targetId,
            })}
          </div>
        </section>
        {error && (
          <Alert
            type="error"
            showIcon
            message={
              sourceDetectionFailed
                ? detectError === "Failed to fetch"
                  ? t("tools.networkFailure")
                  : detectError
                : error
            }
            action={
              requirement ? (
                <Button
                  onClick={() =>
                    manageHarness(requirement.plugin_id, requirement.state)
                  }
                >
                  {t(
                    requirement.state === "missing"
                      ? "pluginManager.installBtn"
                      : requirement.state === "failed"
                      ? "pluginManager.repair"
                      : "common.enable",
                  )}
                </Button>
              ) : sourceDetectionFailed ? (
                <Button onClick={() => void detect().catch(() => undefined)}>
                  {t("common.retry")}
                </Button>
              ) : undefined
            }
          />
        )}
        {job && !isDone && (
          <div className={styles.actions}>
            <Button
              danger
              disabled={isCancelling}
              loading={loading}
              onClick={() => void abandon()}
            >
              {t(
                isCancelling ? "portabilityImport.cancelling" : "common.cancel",
              )}
            </Button>
          </div>
        )}

        {!job && !sourceDetectionFailed && (
          <section className={styles.section}>
            <div className={styles.sectionHeading}>
              <h3>{t("portabilityImport.chooseSources")}</h3>
            </div>
            <p className={styles.sourceNote}>
              {sources.length > 1 &&
                t(
                  sources.every((source) => source.plugin_state === "missing")
                    ? "portabilityImport.detectionRequired"
                    : "portabilityImport.chooseSourcesHint",
                ) + " "}
              {t("portabilityImport.description")}
            </p>
            {loading && !sources.length ? (
              <div className={styles.center}>
                <Spin />
              </div>
            ) : (
              <div className={styles.sourceGrid}>
                {sources.map((source) => (
                  <div key={source.source} className={styles.sourceCard}>
                    <div className={styles.row}>
                      <Checkbox
                        checked={selectedSources.includes(source.source)}
                        disabled={
                          !source.detected ||
                          source.plugin_state !== "available"
                        }
                        onChange={(event) =>
                          updateSources((selected) =>
                            event.target.checked
                              ? [...selected, source.source]
                              : selected.filter(
                                  (item) => item !== source.source,
                                ),
                          )
                        }
                      >
                        <strong>{source.name}</strong>
                      </Checkbox>
                      {source.plugin_state === "available" && (
                        <Tag color={source.detected ? "success" : "default"}>
                          {t(
                            source.detected
                              ? "portabilityImport.detected"
                              : "portabilityImport.notDetected",
                          )}
                        </Tag>
                      )}
                    </div>
                    {source.plugin_state !== "available" && (
                      <div className={styles.requirement}>
                        <p>
                          {t(
                            "portabilityImport.dependency." +
                              source.plugin_state,
                          )}
                        </p>
                        <Button
                          onClick={() =>
                            manageHarness(source.plugin_id, source.plugin_state)
                          }
                        >
                          {t(
                            source.plugin_state === "missing"
                              ? "pluginManager.installBtn"
                              : source.plugin_state === "failed"
                              ? "pluginManager.repair"
                              : "common.enable",
                          )}
                        </Button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
            {!loading && !sources.length && !requirement && (
              <Empty description={t("portabilityImport.noSources")} />
            )}
            <div className={styles.actions}>
              <Button
                type="primary"
                className={`${actionPaint.primary} ${styles.continueAction}`}
                disabled={!selectedSources.length}
                aria-busy={scanningSources}
                loading={scanningSources}
                onClick={() => void submit(() => scan(selectedSources))}
              >
                {t("portabilityImport.continue")}
              </Button>
            </div>
          </section>
        )}

        {job?.state === "scanning" && (
          <div className={styles.center}>
            <Spin size="large" />
            <span>{t("portabilityImport.scanning")}</span>
          </div>
        )}

        {job?.state === "awaiting_selection" && (
          <section className={styles.section}>
            <div className={styles.sectionHeading}>
              <h3>{t("portabilityImport.chooseContent")}</h3>
              <p>{t("portabilityImport.defaultSelected")}</p>
            </div>
            {job.providers.map((provider) => (
              <Card
                key={provider.source}
                title={
                  sources.find((item) => item.source === provider.source)
                    ?.name ?? provider.source
                }
              >
                {provider.state === "failed" ? (
                  <Alert type="error" showIcon message={provider.error} />
                ) : (
                  <>
                    <div className={styles.row}>
                      <Checkbox
                        checked={
                          currentSelections[provider.source]?.sessions ?? false
                        }
                        disabled={!provider.sessions_total}
                        onChange={(event) =>
                          updateSelection(provider.source, (selection) => ({
                            ...selection,
                            sessions: event.target.checked,
                          }))
                        }
                      >
                        {t("portabilityImport.conversations")}
                      </Checkbox>
                      <span>
                        {t("portabilityImport.items", {
                          count: provider.sessions_total,
                        })}
                      </span>
                    </div>
                    {provider.assets.length > 0 &&
                      (() => {
                        const selectable = provider.assets.filter(isSelectable);
                        const selectedIds = new Set(
                          GROUPS.flatMap((type) =>
                            (
                              currentSelections[provider.source]?.[
                                FIELDS[type]
                              ] ?? []
                            ).map((id) => `${type}:${id}`),
                          ),
                        );
                        const selected = selectable.filter((asset) =>
                          selectedIds.has(
                            `${asset.asset_type}:${asset.source_id}`,
                          ),
                        ).length;
                        return (
                          <div className={styles.row}>
                            <Checkbox
                              disabled={!selectable.length}
                              checked={Boolean(
                                selectable.length &&
                                  selected === selectable.length,
                              )}
                              indeterminate={Boolean(
                                selected && selected < selectable.length,
                              )}
                              onChange={(event) =>
                                toggleTools(provider, event.target.checked)
                              }
                            >
                              {t("portabilityImport.toolsSetup")}
                            </Checkbox>
                            <span>
                              {t("portabilityImport.items", {
                                count: provider.assets.length,
                              })}
                            </span>
                          </div>
                        );
                      })()}
                    <Collapse
                      className={styles.groups}
                      defaultActiveKey={[...GROUPS]}
                      items={GROUPS.flatMap((type) => {
                        const assets = provider.assets.filter(
                          (asset) => asset.asset_type === type,
                        );
                        if (!assets.length) return [];
                        const field = FIELDS[type];
                        const selected = new Set(
                          currentSelections[provider.source]?.[field] ?? [],
                        );
                        const selectable = assets.filter(isSelectable);
                        const selectedCount = selectable.filter((asset) =>
                          selected.has(asset.source_id),
                        ).length;
                        const pageKey = `select:${provider.source}:${type}`;
                        const page = assetPage(pageKey);
                        const pageAssets = assets.slice(
                          (page - 1) * ASSET_PAGE_SIZE,
                          page * ASSET_PAGE_SIZE,
                        );
                        return [
                          {
                            key: type,
                            label: (
                              <Checkbox
                                disabled={!selectable.length}
                                checked={Boolean(
                                  selectable.length &&
                                    selectedCount === selectable.length,
                                )}
                                indeterminate={Boolean(
                                  selectedCount &&
                                    selectedCount < selectable.length,
                                )}
                                onClick={(event) => event.stopPropagation()}
                                onChange={(event) =>
                                  toggleGroup(
                                    provider,
                                    type,
                                    event.target.checked,
                                  )
                                }
                              >
                                {t(`portabilityImport.groups.${type}`)} (
                                {assets.length})
                              </Checkbox>
                            ),
                            children: (
                              <>
                                {pageAssets.map((asset) => (
                                  <div
                                    className={styles.assetRow}
                                    key={asset.source_id}
                                  >
                                    <Checkbox
                                      disabled={!isSelectable(asset)}
                                      checked={
                                        isSelectable(asset) &&
                                        selected.has(asset.source_id)
                                      }
                                      onChange={(event) =>
                                        toggleAsset(
                                          provider,
                                          asset,
                                          event.target.checked,
                                        )
                                      }
                                    >
                                      {asset.name}
                                    </Checkbox>
                                    {asset.requires_sessions && (
                                      <span className={styles.note}>
                                        {t(
                                          "portabilityImport.heartbeatRequiresSessions",
                                        )}
                                      </span>
                                    )}
                                    {asset.blocked_reason && (
                                      <span className={styles.note}>
                                        {asset.blocked_reason}
                                      </span>
                                    )}
                                  </div>
                                ))}
                                {assets.length > ASSET_PAGE_SIZE && (
                                  <Pagination
                                    showSizeChanger={false}
                                    simple={{ readOnly: true }}
                                    current={page}
                                    pageSize={ASSET_PAGE_SIZE}
                                    size="small"
                                    total={assets.length}
                                    onChange={(next) =>
                                      setAssetPage(pageKey, next)
                                    }
                                  />
                                )}
                              </>
                            ),
                          },
                        ];
                      })}
                    />
                  </>
                )}
              </Card>
            ))}
            <div className={styles.actions}>
              <Button
                type="primary"
                className={actionPaint.primary}
                disabled={!hasSelection}
                loading={loading}
                onClick={startImport}
              >
                {t("portabilityImport.start")}
              </Button>
            </div>
          </section>
        )}

        {job && current === 2 && (
          <section className={styles.section}>
            <div>
              <Progress
                percent={
                  job.state === "completed" ||
                  job.state === "completed_with_issues"
                    ? 100
                    : percent
                }
                status={hasIssues ? "exception" : isDone ? "success" : "active"}
              />
            </div>
            <div role="status" className={styles.resultHeader}>
              {hasIssues ? (
                <CircleAlert color="var(--app-warning-text)" />
              ) : isDone ? (
                <CheckCircle2 color="var(--app-success-text)" />
              ) : (
                <PackageOpen />
              )}
              <div>
                <h3>
                  {t(
                    job.state === "failed"
                      ? "portabilityImport.states.failed"
                      : job.state === "interrupted"
                      ? "tool.interruptedTitle"
                      : job.state === "completed_with_issues"
                      ? "portabilityImport.withIssues"
                      : isDone
                      ? "portabilityImport.finished"
                      : isCancelling
                      ? "portabilityImport.cancelling"
                      : "portabilityImport.importing",
                    {
                      defaultValue: t("portabilityImport.finished"),
                    },
                  )}
                </h3>
                {job.state === "completed_with_issues" && failureCount > 0 && (
                  <p className={styles.note}>
                    {t("portabilityImport.states.failed")} ·{" "}
                    {t("portabilityImport.items", { count: failureCount })}
                  </p>
                )}
                {!isDone && (
                  <p>
                    {t(
                      isCancelling
                        ? "portabilityImport.cancellingHint"
                        : "portabilityImport.keepOpen",
                    )}
                  </p>
                )}
              </div>
            </div>
            {job.providers.map((provider) => (
              <Card
                key={provider.source}
                title={
                  sources.find((item) => item.source === provider.source)
                    ?.name ?? provider.source
                }
              >
                {provider.selection.sessions && provider.sessions_total > 0 && (
                  <div className={styles.row}>
                    <span>{t("portabilityImport.conversations")}</span>
                    <ConversationStatus provider={provider} />
                  </div>
                )}
                {provider.assets
                  .slice(
                    (assetPage(`result:${provider.source}`) - 1) *
                      ASSET_PAGE_SIZE,
                    assetPage(`result:${provider.source}`) * ASSET_PAGE_SIZE,
                  )
                  .map((asset) => (
                    <div
                      className={styles.assetRow}
                      key={`${asset.asset_type}:${asset.source_id}`}
                    >
                      <span>{asset.name}</span>
                      {asset.state === "failed" && isSelectable(asset) && (
                        <Checkbox
                          aria-label={asset.name}
                          checked={selectedRetryKeySet.has(
                            retryKey({ provider, asset }),
                          )}
                          disabled={!isDone || loading}
                          onChange={(event) =>
                            toggleRetry(
                              { provider, asset },
                              event.target.checked,
                            )
                          }
                        />
                      )}
                      <AssetStatus asset={asset} />
                    </div>
                  ))}
                {provider.assets.length > ASSET_PAGE_SIZE && (
                  <Pagination
                    showSizeChanger={false}
                    simple={{ readOnly: true }}
                    current={assetPage(`result:${provider.source}`)}
                    pageSize={ASSET_PAGE_SIZE}
                    size="small"
                    total={provider.assets.length}
                    onChange={(next) =>
                      setAssetPage(`result:${provider.source}`, next)
                    }
                  />
                )}
                {provider.error && (
                  <Alert
                    icon={<CircleAlert />}
                    type="error"
                    showIcon
                    message={provider.error}
                  />
                )}
              </Card>
            ))}
            {job.logs.length > 0 && (
              <Collapse
                items={[
                  {
                    key: "logs",
                    label: t("portabilityImport.details"),
                    children: (
                      <pre className={styles.logs}>{job.logs.join("\n")}</pre>
                    ),
                  },
                ]}
              />
            )}
            <div className={styles.actions}>
              {isDone && failedAssets.length > 0 && (
                <>
                  <Checkbox
                    checked={selectedRetryAssets.length === failedAssets.length}
                    indeterminate={Boolean(
                      selectedRetryAssets.length &&
                        selectedRetryAssets.length < failedAssets.length,
                    )}
                    onChange={(event) => toggleAllRetries(event.target.checked)}
                  >
                    {t("portabilityImport.selectAllFailed")}
                  </Checkbox>
                  <Button
                    disabled={!selectedRetryAssets.length || loading}
                    loading={loading}
                    onClick={() => setConfirmRetry(true)}
                  >
                    {t("portabilityImport.retrySelected", {
                      count: selectedRetryAssets.length,
                    })}
                  </Button>
                </>
              )}
              <Button
                type="primary"
                className={actionPaint.primary}
                disabled={!isDone || loading}
                onClick={() => {
                  reset();
                  navigate("/chat");
                }}
              >
                {t("portabilityImport.done")}
              </Button>
            </div>
          </section>
        )}
        <Modal
          centered
          classNames={{
            content: styles.confirmation,
            body: styles.confirmationBody,
          }}
          confirmLoading={loading}
          closable={!loading}
          keyboard={!loading}
          maskClosable={!loading}
          cancelButtonProps={{ disabled: loading }}
          open={confirmRetry}
          title={t("common.retry")}
          okText={t("portabilityImport.retrySelected", {
            count: selectedRetryAssets.length,
          })}
          cancelText={t("common.cancel")}
          onCancel={() => setConfirmRetry(false)}
          onOk={() => void submit(() => runRetry())}
        >
          {t("portabilityImport.retryConfirm", {
            count: selectedRetryAssets.length,
          })}
        </Modal>
        <Modal
          centered
          classNames={{
            content: styles.confirmation,
            body: styles.confirmationBody,
          }}
          confirmLoading={loading}
          closable={!loading}
          keyboard={!loading}
          maskClosable={!loading}
          cancelButtonProps={{ disabled: loading }}
          open={Boolean(pluginAction)}
          title={t("portabilityImport.pluginWarningTitle")}
          okText={t("portabilityImport.pluginWarningAction")}
          cancelText={t("common.cancel")}
          okButtonProps={{ disabled: !pluginConfirmed }}
          onCancel={() => setPluginAction(null)}
          onOk={() => void submit(confirmPluginAction)}
        >
          <p>{t("portabilityImport.pluginWarning")}</p>
          <ul className={styles.pluginList}>
            {pluginNames.map((name) => (
              <li key={name}>{name}</li>
            ))}
          </ul>
          <Checkbox
            checked={pluginConfirmed}
            onChange={(event) => setPluginConfirmed(event.target.checked)}
          >
            {t("portabilityImport.pluginWarningConfirm")}
          </Checkbox>
        </Modal>
      </main>
    </div>
  );
}
