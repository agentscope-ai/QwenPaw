import { useAgentStore } from "@/stores/agentStore";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { Cascade } from "@/components/interaction/Cascade";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Badge, Button } from "antd";
import {
  ShieldCheck as SafetyOutlined,
  ClipboardCheck as AuditOutlined,
  RefreshCcw,
  TriangleAlert,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import {
  ChannelCard,
  ChannelFormDrawer,
  AccessControlDrawer,
  PendingApprovalsDrawer,
  useChannels,
  getChannelLabel,
  ChannelAvailableItem,
  type ChannelKey,
} from "./components";
import { PageHeader } from "@/components/PageHeader";
import {
  captureChannelSaveJob,
  keepConsoleEnabled,
  normalizeChannelSubmitValues,
} from "./components/channelConfig";
import type { ChannelSaveJob } from "../../../api/modules/channel";
import frame from "@/components/interaction/ServiceCollection.module.less";
import styles from "./index.module.less";
import { useSettingsSearchRequest } from "@/pages/SettingsCenter/SettingsSearchRequest";

type FilterType = "all" | "builtin" | "custom";

function ChannelsPage() {
  const { t } = useTranslation();
  const searchRequest = useSettingsSearchRequest("channels");
  const handledSearch = useRef<typeof searchRequest>(null);
  const { modal } = useAppMessage();
  const {
    agentId,
    channels,
    orderedKeys,
    channelSchemas,
    schemasLoading,
    isBuiltin,
    loading,
    error,
    ready,
    canMutate,
    fetchChannels,
    setChannels,
  } = useChannels();
  const [filter, setFilter] = useState<FilterType>("all");
  const [saving, setSaving] = useState(false);
  const [activeKey, setActiveKey] = useState<ChannelKey | null>(null);
  const [drawerAgentId, setDrawerAgentId] = useState<string | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const cardOpener = useRef<HTMLButtonElement | null>(null);
  const [aclDrawerOpen, setAclDrawerOpen] = useState(false);
  const [aclDrawerAgentId, setAclDrawerAgentId] = useState<string | null>(null);
  const [pendingDrawerOpen, setPendingDrawerOpen] = useState(false);
  const [pendingDrawerAgentId, setPendingDrawerAgentId] = useState<
    string | null
  >(null);
  const [pendingCount, setPendingCount] = useState(0);
  const scopeGeneration = useRef(0);
  const mounted = useRef(true);
  const agentIdRef = useRef(agentId);
  const pendingCountRequestIdRef = useRef(0);
  const proposalIdRef = useRef(0);
  const conflictModalDestroyRef = useRef<(() => void) | null>(null);
  agentIdRef.current = agentId;

  const fetchPendingCount = useCallback(async () => {
    const ownerAgentId = agentIdRef.current;
    const requestId = ++pendingCountRequestIdRef.current;
    try {
      const data = await api.getAclAllPending();
      if (
        requestId !== pendingCountRequestIdRef.current ||
        ownerAgentId !== agentIdRef.current
      )
        return;
      setPendingCount(data.length);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    void fetchPendingCount();
  }, [agentId, fetchPendingCount]);

  const resetScope = useCallback(() => {
    cardOpener.current = null;
    scopeGeneration.current += 1;
    pendingCountRequestIdRef.current += 1;
    proposalIdRef.current += 1;
    conflictModalDestroyRef.current?.();
    conflictModalDestroyRef.current = null;
    setDrawerOpen(false);
    setActiveKey(null);
    setDrawerAgentId(null);
    setAclDrawerOpen(false);
    setAclDrawerAgentId(null);
    setPendingDrawerOpen(false);
    setPendingDrawerAgentId(null);
    setPendingCount(0);
    setSaving(false);
  }, []);

  useLayoutEffect(resetScope, [agentId, resetScope]);
  useLayoutEffect(
    () =>
      useAgentStore.subscribe((next, previous) => {
        if (next.selectedAgent !== previous.selectedAgent) {
          agentIdRef.current = next.selectedAgent || "default";
          resetScope();
        }
      }),
    [resetScope],
  );
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      scopeGeneration.current += 1;
      pendingCountRequestIdRef.current += 1;
      conflictModalDestroyRef.current?.();
    };
  }, []);

  // Sort cards: enabled first, then disabled (preserve orderedKeys order within each group)
  const { enabledCards, disabledCards } = useMemo(() => {
    const enabledCards: { key: ChannelKey; config: Record<string, unknown> }[] =
      [];
    const disabledCards: {
      key: ChannelKey;
      config: Record<string, unknown>;
    }[] = [];

    orderedKeys.forEach((key) => {
      const config = channels[key] || { enabled: false, bot_prefix: "" };
      const builtin = isBuiltin(key);
      if (filter === "builtin" && !builtin) return;
      if (filter === "custom" && builtin) return;
      if (config.enabled) {
        enabledCards.push({ key, config });
      } else {
        disabledCards.push({ key, config });
      }
    });

    return { enabledCards, disabledCards };
  }, [channels, orderedKeys, filter, isBuiltin]);

  const handleCardClick = useCallback(
    (key: ChannelKey, opener?: HTMLButtonElement) => {
      if (!ready) return;
      cardOpener.current = opener ?? null;
      void fetchChannels(true);
      setActiveKey(key);
      setDrawerAgentId(agentId);
      setDrawerOpen(true);
    },
    [agentId, ready, fetchChannels],
  );

  // The keyed editor unmounts before the desktop modal can return focus.
  useLayoutEffect(() => {
    if (drawerOpen) return;
    const opener = cardOpener.current;
    cardOpener.current = null;
    if (opener?.isConnected && document.activeElement === document.body) {
      opener.focus({ preventScroll: true });
    }
  }, [drawerOpen]);

  const handleDrawerClose = () => {
    setDrawerOpen(false);
    setActiveKey(null);
    setDrawerAgentId(null);
  };

  const submitJob = async (job: ChannelSaveJob, detached: boolean) => {
    const generation = scopeGeneration.current;
    const currentScope = () =>
      mounted.current &&
      generation === scopeGeneration.current &&
      agentIdRef.current === job.agentId &&
      canMutate(job.agentId);
    const proposalId = currentScope() ? ++proposalIdRef.current : undefined;
    const ownsProposal = () =>
      proposalId !== undefined &&
      proposalIdRef.current === proposalId &&
      currentScope();
    if (!detached && !ownsProposal()) return false;
    if (ownsProposal()) {
      conflictModalDestroyRef.current?.();
      conflictModalDestroyRef.current = null;
      setSaving(true);
    }

    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { isBuiltin: _isBuiltin, ...savedConfig } = job.body;
    const updatedChannel = normalizeChannelSubmitValues(
      job.channel,
      keepConsoleEnabled(job.channel, savedConfig),
    );
    const proposedConfig = updatedChannel as unknown as Parameters<
      typeof api.updateChannelConfig
    >[1];

    try {
      if (updatedChannel.enabled === true) {
        try {
          const result = await api.checkChannelConflict(
            job.channel,
            proposedConfig,
            job.agentId,
          );
          if (!detached && !ownsProposal()) return false;
          if (result.conflict) {
            // A conflict needs confirmation in its originating workspace.
            if (!ownsProposal()) return false;
            const agentNames = result.agents
              .map(({ agent_id, agent_name }) =>
                agent_name === agent_id
                  ? agent_id
                  : `${agent_name} (${agent_id})`,
              )
              .join(", ");
            const shouldSave = await new Promise<boolean>((resolve) => {
              let settled = false;
              const settle = (value: boolean) => {
                if (settled) return;
                settled = true;
                if (proposalIdRef.current === proposalId) {
                  conflictModalDestroyRef.current = null;
                }
                resolve(value && ownsProposal());
              };
              const sheet =
                document.activeElement?.closest<HTMLElement>(
                  "[data-vaul-drawer]",
                );
              const instance = modal.confirm({
                getContainer: sheet ?? undefined,
                centered: true,
                title: t("channels.botConflictTitle"),
                content: t("channels.botConflictDescription", {
                  agents: agentNames,
                }),
                okText: t("channels.botConflictConfirm"),
                okButtonProps: { danger: true },
                autoFocusButton: "cancel",
                cancelText: t("common.cancel"),
                onOk: () => settle(true),
                onCancel: () => settle(false),
                afterClose: () => settle(false),
              });
              conflictModalDestroyRef.current = instance.destroy;
            });
            if (!shouldSave) return false;
          }
        } catch (error) {
          if (!detached && !ownsProposal()) return false;
          console.warn("Failed to check channel Bot conflicts:", error);
        }
      }
      if (!detached && !ownsProposal()) return false;

      // Validated tasks retain their captured owner and authorization after
      // navigation; only their UI acknowledgement belongs to the live scope.
      if (job.authSession === undefined) {
        await api.updateChannelConfig(job.channel, proposedConfig, job.agentId);
      } else {
        await api.updateChannelConfig(
          job.channel,
          proposedConfig,
          job.agentId,
          job.authSession,
        );
      }
      if (ownsProposal()) {
        setChannels(job.agentId, (current) => {
          const isBuiltin = current[job.channel]?.isBuiltin;
          return {
            ...current,
            [job.channel]: {
              ...updatedChannel,
              ...(typeof isBuiltin === "boolean" ? { isBuiltin } : {}),
            },
          };
        });
      }
      return true;
    } catch (error) {
      console.error("Failed to update channel config:", error);
      throw error;
    } finally {
      if (ownsProposal()) setSaving(false);
    }
  };

  const handleSubmitSnapshot = (job: ChannelSaveJob) => submitJob(job, true);
  const handleSubmit = async (values: Record<string, unknown>) => {
    if (!activeKey || !drawerAgentId || !canMutate(drawerAgentId)) {
      void fetchChannels();
      return false;
    }
    return submitJob(
      captureChannelSaveJob({
        agentId: drawerAgentId,
        channel: activeKey,
        body: { ...channels[activeKey], ...values },
        formRevision: 0,
      }),
      false,
    );
  };

  const activeLabel = activeKey ? getChannelLabel(activeKey, t) : "";
  useEffect(() => {
    if (!ready || !searchRequest || handledSearch.current === searchRequest)
      return;
    if (searchRequest.surface === "channel-acl") {
      handledSearch.current = searchRequest;
      setAclDrawerAgentId(agentId);
      setAclDrawerOpen(true);
    } else if (
      searchRequest.channelKey &&
      orderedKeys.includes(searchRequest.channelKey)
    ) {
      handledSearch.current = searchRequest;
      handleCardClick(searchRequest.channelKey);
    }
  }, [ready, searchRequest, agentId, orderedKeys, handleCardClick]);
  const activeValues = useMemo(
    () =>
      activeKey
        ? keepConsoleEnabled(
            activeKey,
            channels[activeKey] || { enabled: false, bot_prefix: "" },
          )
        : undefined,
    [activeKey, channels],
  );

  const FILTER_TABS: { key: FilterType; label: string }[] = [
    { key: "all", label: t("channels.filterAll") },
    { key: "builtin", label: t("channels.builtin") },
    { key: "custom", label: t("channels.custom") },
  ];

  return (
    <div className={frame.channelsPage} data-settings-frame="">
      <PageHeader
        className={`${frame.pageHeader} ${styles.channelHeader}`}
        items={[{ title: t("channels.title") }]}
        extra={
          <div className={styles.headerActions}>
            <Button
              aria-haspopup="dialog"
              aria-description={
                pendingCount > 0 ? String(pendingCount) : undefined
              }
              icon={
                <Badge
                  dot={pendingCount > 0}
                  color="var(--app-error-text)"
                  offset={[-1, 1]}
                >
                  <AuditOutlined size={16} aria-hidden />
                </Badge>
              }
              disabled={!ready}
              onClick={() => {
                setPendingDrawerAgentId(agentId);
                setPendingDrawerOpen(true);
              }}
            >
              {t("channels.pendingApprovals")}
            </Button>
            <Button
              aria-haspopup="dialog"
              icon={<SafetyOutlined size={16} aria-hidden />}
              disabled={!ready}
              onClick={() => {
                setAclDrawerAgentId(agentId);
                setAclDrawerOpen(true);
              }}
            >
              {t("channels.manageAccessControl")}
            </Button>
          </div>
        }
      />
      <div className={frame.collectionControls}>
        <div className={styles.filterTabs}>
          {FILTER_TABS.map(({ key, label }) => (
            <button
              key={key}
              type="button"
              data-press
              aria-pressed={filter === key}
              className={`${styles.filterTab} ${
                filter === key ? styles.filterTabActive : ""
              }`}
              onClick={() => setFilter(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className={frame.channelsContainer}>
        {loading ? (
          <div className={frame.loading}>
            <span className={frame.loadingText}>{t("channels.loading")}</span>
          </div>
        ) : error ? (
          <div className={styles.loadError} role="alert">
            <TriangleAlert size={24} aria-hidden="true" />
            <span>{t("channels.loadFailed")}</span>
            <Button
              icon={<RefreshCcw size={16} />}
              onClick={() => void fetchChannels()}
            >
              {t("common.retry")}
            </Button>
          </div>
        ) : (
          <>
            {searchRequest?.channelKey &&
              !schemasLoading &&
              !orderedKeys.includes(searchRequest.channelKey) && (
                <div role="status">
                  {searchRequest.label} · {t("skills.channelUnavailable")}{" "}
                  <Button onClick={() => void fetchChannels()}>
                    {t("common.retry")}
                  </Button>
                </div>
              )}
            {/* Enabled Channels Section */}
            <div className={styles.panelSection}>
              <div className={styles.panelTitle}>
                {enabledCards.length > 0 && (
                  <span className={styles.enabledDot} aria-hidden />
                )}
                {t("channels.enabledSection")}
                <span className={styles.panelCount}>
                  {t("channels.enabledCount", { count: enabledCards.length })}
                </span>
              </div>

              {enabledCards.length > 0 ? (
                <div className={styles.channelGrid}>
                  {enabledCards.map(({ key, config }, index) => (
                    <Cascade
                      key={key}
                      index={index}
                      className={styles.cardSlot}
                    >
                      <ChannelCard
                        channelKey={key}
                        config={config}
                        isBuiltin={isBuiltin(key)}
                        iconUrl={channelSchemas[key]?.icon}
                        onClick={(event) =>
                          handleCardClick(key, event.currentTarget)
                        }
                      />
                    </Cascade>
                  ))}
                </div>
              ) : (
                <div className={styles.emptyConfigured}>
                  <p>{t("channels.noEnabledChannels")}</p>
                  {disabledCards.length > 0 && (
                    <Button
                      type="primary"
                      onClick={() => {
                        document
                          .getElementById("available-channels")
                          ?.scrollIntoView({ behavior: "smooth" });
                      }}
                    >
                      {t("channels.goEnableChannels")}
                    </Button>
                  )}
                </div>
              )}
            </div>

            {/* Available Channels Section */}
            {disabledCards.length > 0 && (
              <div id="available-channels" className={styles.panelSection}>
                <div className={styles.panelTitle}>
                  {t("channels.availableSection")}{" "}
                  <span className={styles.panelCount}>
                    {t("channels.enabledCount", {
                      count: disabledCards.length,
                    })}
                  </span>
                </div>
                <div className={styles.channelGrid}>
                  {disabledCards.map(({ key }) => (
                    <ChannelAvailableItem
                      key={key}
                      channelKey={key}
                      iconUrl={channelSchemas[key]?.icon}
                      onClick={(event) =>
                        handleCardClick(key, event.currentTarget)
                      }
                    />
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>
      <ChannelFormDrawer
        key={`${agentId}:${activeKey ?? "closed"}`}
        ownerKey={`${agentId}:${activeKey ?? "closed"}`}
        open={drawerOpen}
        activeKey={activeKey}
        activeLabel={activeLabel}
        saving={saving}
        initialValues={activeValues}
        isBuiltin={activeKey ? isBuiltin(activeKey) : true}
        channelSchema={activeKey ? channelSchemas[activeKey] : undefined}
        channelSchemaLoading={
          schemasLoading || (!!activeKey && !channelSchemas[activeKey])
        }
        onClose={handleDrawerClose}
        onSubmit={handleSubmit}
        onSubmitSnapshot={handleSubmitSnapshot}
        onRuntimeChange={fetchChannels}
      />
      <AccessControlDrawer
        open={aclDrawerOpen && aclDrawerAgentId !== null}
        ownerAgentId={aclDrawerAgentId}
        canMutate={canMutate}
        onStale={() => void fetchChannels()}
        onClose={() => {
          setAclDrawerOpen(false);
          setAclDrawerAgentId(null);
        }}
      />
      <PendingApprovalsDrawer
        open={pendingDrawerOpen && pendingDrawerAgentId !== null}
        ownerAgentId={pendingDrawerAgentId}
        canMutate={canMutate}
        onStale={() => void fetchChannels()}
        onClose={() => {
          setPendingDrawerOpen(false);
          setPendingDrawerAgentId(null);
          void fetchPendingCount();
        }}
      />
    </div>
  );
}

export default ChannelsPage;
