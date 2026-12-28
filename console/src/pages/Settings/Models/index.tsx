import actionPaint from "@/styles/primaryAction.module.less";
import ui from "./Directory.module.less";
import { GlobalModelDefaults } from "./GlobalModelDefaults";
import {
  useRef,
  useCallback,
  useDeferredValue,
  useEffect,
  useMemo,
  useState,
} from "react";
import { useMatch, useSearchParams } from "react-router-dom";
import { Button, Input } from "@agentscope-ai/design";
import { Alert, Popover } from "antd";
import { Plus, Search, SearchX, Plug, ChevronRight } from "lucide-react";
import { useProviders } from "./useProviders";
import {
  LoadingState,
  ProviderCard,
  ProviderGroupCard,
  CustomProviderModal,
  ProviderConfigModal,
  ModelManageModal,
} from "./components";
import { CollectionPageShell } from "@/components/PageShell";
import { useTranslation } from "react-i18next";
import type { ProviderInfo } from "../../../api/types/provider";
import {
  getIsConfigured,
  groupProviders,
  matchesConnection,
  variantLabel,
} from "./utils";
import { ProviderIcon } from "./components/ProviderIconComponent";
import styles from "./index.module.less";

/* ------------------------------------------------------------------ */
/* Main Page                                                           */
/* ------------------------------------------------------------------ */

function ModelsPage() {
  const isSettingsEntry = useMatch("/settings/*") !== null;

  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const { providers, activeModels, loading, error, warning, fetchAll } =
    useProviders();
  const [addProviderOpen, setAddProviderOpen] = useState(false);
  const [configOpen, setConfigOpen] = useState(false);
  const [modelsOpen, setModelsOpen] = useState(false);

  // Prevent browsers from autofilling the search input with saved credentials
  // (e.g. the username from the login page). Browsers skip read-only inputs
  // during autofill, so we make it editable only after the user focuses it.
  const [searchReadOnly, setSearchReadOnly] = useState(true);

  // Shared Modal state — only one instance each instead of N per card
  const [configModalProvider, setConfigModalProvider] =
    useState<ProviderInfo | null>(null);
  const [modelsModalProvider, setModelsModalProvider] =
    useState<ProviderInfo | null>(null);
  const [activeTab, setActiveTab] = useState<"cloud" | "local">(() => {
    const stored = localStorage.getItem("models_tab");
    return stored === "local" ? "local" : "cloud";
  });

  const [focusedTab, setFocusedTab] = useState<typeof activeTab>();
  const [previousQuery, remember] = useState("");
  const groupAnchor = useRef<HTMLButtonElement | null>(null);
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  const [queries, setQueries] = useState({ cloud: "", local: "" });
  const searchQuery = queries[activeTab];
  const setSearchQuery = (value: string) =>
    setQueries((old) => ({ ...old, [activeTab]: value }));
  const [linkError, setLinkError] = useState(false);
  const [pending, setPending] = useState(false);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const editing = configOpen || modelsOpen || addProviderOpen;
  useEffect(() => {
    const onFocus = () => {
      if (editing) setPending(true);
      else if (!loading) void fetchAll(false);
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [editing, loading, fetchAll]);
  useEffect(() => {
    const id = searchParams.get("provider");
    if (!id || loading || error) return;
    const target = providers.find((p) => p.id === id);
    setLinkError(!target);
    if (target) {
      setQueries({ cloud: "", local: "" });
      remember("");
      setOpenGroup(null);
      setConfigOpen(false);
      setModelsOpen(false);
      setActiveTab(target.is_local || target.is_custom ? "local" : "cloud");
      if (target.provider_group)
        setSelected((prev) => ({
          ...prev,
          [target.provider_group!]: target.id,
        }));
      if (
        searchParams.get("manageModels") === "true" ||
        id === "hub-managed" ||
        id === "qwenpaw-local"
      ) {
        setModelsModalProvider(target);
        setModelsOpen(true);
      } else {
        setConfigModalProvider(target);
        setConfigOpen(true);
      }
    }
    const next = new URLSearchParams(searchParams);
    next.delete("provider");
    next.delete("manageModels");
    setSearchParams(next, { replace: true });
  }, [providers, searchParams, setSearchParams, error, loading]);
  const refreshProvidersSilently = useCallback(() => {
    setPending(false);
    return fetchAll(false);
  }, [fetchAll]);

  const handleTabChange = useCallback((tab: "cloud" | "local") => {
    remember("");
    setOpenGroup(null);
    setActiveTab(tab);
    localStorage.setItem("models_tab", tab);
  }, []);

  // The pool follows synchronization progress. Connection drafts retain their opening snapshot.
  useEffect(() => {
    if (modelsModalProvider) {
      const fresh = providers.find((p) => p.id === modelsModalProvider.id);
      if (fresh && fresh !== modelsModalProvider) {
        setModelsModalProvider(fresh);
      }
    }
  }, [providers, modelsModalProvider]);

  const handleOpenConfig = useCallback((provider: ProviderInfo) => {
    if (provider.id === "hub-managed") {
      setModelsModalProvider(provider);
      setModelsOpen(true);
      return;
    }
    setConfigModalProvider(provider);
    setConfigOpen(true);
  }, []);

  const handleOpenModels = useCallback((provider: ProviderInfo) => {
    setModelsModalProvider(provider);
    setModelsOpen(true);
  }, []);

  // P1: Defer search filtering to avoid blocking input responsiveness
  const deferredSearchQuery = useDeferredValue(searchQuery);

  const {
    localConfigured,
    localAvailable,
    cloudConfiguredGrouped,
    cloudConfiguredUngrouped,
    cloudAvailableGroups,
  } = useMemo(() => {
    const localConf: ProviderInfo[] = [];
    const localAvail: ProviderInfo[] = [];
    const cloudConf: ProviderInfo[] = [];
    const cloudAvail: ProviderInfo[] = [];

    const isReady = (p: ProviderInfo) => {
      if (
        p.id === "hub-managed" ||
        p.is_custom ||
        p.api_key ||
        p.oauth_connected
      )
        return true;
      const hasModels = p.models.length + p.extra_models.length > 0;
      if (p.is_local) {
        return hasModels || getIsConfigured(p);
      }
      // OpenCode is opt-in; keep its card visible while credentials are pending.
      return (p.id === "opencode" && p.enabled === true) || getIsConfigured(p);
    };

    // QwenPaw Local is always "configured" (embedded)
    const isEmbedded = (p: ProviderInfo) =>
      p.id === "qwenpaw-local" || p.id === "copaw-local";

    // Separate local vs cloud first
    const allCloud: ProviderInfo[] = [];
    for (const p of providers) {
      if (p.is_local || p.is_custom) {
        if (isEmbedded(p) || isReady(p)) localConf.push(p);
        else localAvail.push(p);
      } else {
        allCloud.push(p);
      }
    }

    // For cloud: if ANY variant in a group is configured,
    // pull the entire group into configured
    const groupConfigured = new Set<string>();
    for (const p of allCloud) {
      if (p.provider_group && isReady(p)) {
        groupConfigured.add(p.provider_group);
      }
    }
    for (const p of allCloud) {
      if (p.provider_group && groupConfigured.has(p.provider_group)) {
        cloudConf.push(p);
      } else if (!p.provider_group && isReady(p)) {
        cloudConf.push(p);
      } else {
        cloudAvail.push(p);
      }
    }

    const sortPriority = (provider: ProviderInfo): number => {
      const hasModels =
        provider.models.length + provider.extra_models.length > 0;
      if (hasModels && provider.is_custom) return 0;
      if (hasModels) return 1;
      return 2;
    };
    localConf.sort((a, b) => sortPriority(a) - sortPriority(b));
    cloudConf.sort((a, b) => sortPriority(a) - sortPriority(b));

    const cloudResult = groupProviders(cloudConf);

    // Group available cloud providers by brand for compact display
    const availGroupMap = new Map<
      string,
      { name: string; providers: ProviderInfo[]; hasFree: boolean }
    >();
    const availUngrouped: ProviderInfo[] = [];
    for (const p of cloudAvail) {
      if (p.provider_group) {
        const existing = availGroupMap.get(p.provider_group);
        if (existing) {
          existing.providers.push(p);
          if (p.is_free_tier) existing.hasFree = true;
        } else {
          availGroupMap.set(p.provider_group, {
            name: p.provider_group_name || p.provider_group,
            providers: [p],
            hasFree: !!p.is_free_tier,
          });
        }
      } else {
        availUngrouped.push(p);
      }
    }
    const cloudAvailGroups = [
      ...Array.from(availGroupMap.entries()).map(([key, val]) => ({
        key,
        name: val.name,
        hasFree: val.hasFree,
        firstProvider: val.providers[0],
        providers: val.providers,
      })),
      ...availUngrouped.map((p) => ({
        key: p.id,
        name: p.name,
        hasFree: !!p.is_free_tier,
        firstProvider: p,
        providers: [p],
      })),
    ];
    cloudAvailGroups.sort((a, b) => {
      if (a.hasFree !== b.hasFree) return a.hasFree ? -1 : 1;
      return a.name.localeCompare(b.name);
    });

    const query = deferredSearchQuery.trim().toLowerCase();
    if (!query) {
      return {
        localConfigured: localConf,
        localAvailable: localAvail,
        cloudConfiguredGrouped: cloudResult.grouped,
        cloudConfiguredUngrouped: cloudResult.ungrouped,
        cloudAvailableGroups: cloudAvailGroups,
      };
    }

    const matchProvider = (p: ProviderInfo) => matchesConnection(p, query, t);
    const filterGroups = (
      groups: ReturnType<typeof groupProviders>["grouped"],
    ) => groups.filter((g) => g.providers.some(matchProvider));
    return {
      localConfigured: localConf.filter(matchProvider),
      localAvailable: localAvail.filter(matchProvider),
      cloudConfiguredGrouped: filterGroups(cloudResult.grouped),
      cloudConfiguredUngrouped: cloudResult.ungrouped.filter(matchProvider),
      cloudAvailableGroups: cloudAvailGroups.filter(
        (g) =>
          g.name.toLowerCase().includes(query) ||
          g.providers.some(matchProvider),
      ),
    };
  }, [providers, deferredSearchQuery, t]);

  const cloudCount = new Set(
    providers
      .filter((p) => !p.is_local && !p.is_custom)
      .map((p) => p.provider_group || p.id),
  ).size;
  const localCount = providers.filter((p) => p.is_local || p.is_custom).length;
  // Saved connection details and the enable switch are independent.
  const hasConnection = (p: ProviderInfo) =>
    p.id === "hub-managed" ||
    p.oauth_connected ||
    getIsConfigured({ ...p, enabled: true });
  const localSavedCount = localConfigured.filter(hasConnection).length;
  const configuredCount =
    cloudConfiguredGrouped.filter((group) =>
      group.providers.some(hasConnection),
    ).length + cloudConfiguredUngrouped.filter(hasConnection).length;
  const pendingCount =
    cloudConfiguredGrouped.length +
    cloudConfiguredUngrouped.length -
    configuredCount;
  const connectionHeading = (saved: number, pending: number) => (
    <h3>
      {(saved > 0 || pending === 0) && (
        <>
          {t("models.configuredGroup")} <span>{saved}</span>
        </>
      )}
      {saved > 0 && pending > 0 && " · "}
      {pending > 0 && (
        <>
          {t("models.cardStatus.unconfigured")} <span>{pending}</span>
        </>
      )}
    </h3>
  );
  const hasSearchQuery = deferredSearchQuery.trim().length > 0;
  const activeTabHasSearchResults =
    activeTab === "cloud"
      ? cloudConfiguredGrouped.length > 0 ||
        cloudConfiguredUngrouped.length > 0 ||
        cloudAvailableGroups.length > 0
      : localConfigured.length > 0 || localAvailable.length > 0;

  const renderProviderCards = (list: ProviderInfo[]) =>
    list.map((provider) => (
      <ProviderCard
        key={provider.id}
        provider={provider}
        activeModels={activeModels}
        onSaved={refreshProvidersSilently}
        onOpenConfig={handleOpenConfig}
        onOpenModels={handleOpenModels}
      />
    ));

  return (
    <CollectionPageShell
      className={[
        styles.settingsPage,
        ui.directory,
        isSettingsEntry ? styles.settingsEntry + " " + ui.embedded : "",
      ].join(" ")}
      extra={
        <Button
          type="primary"
          className={actionPaint.primary}
          icon={<Plus size={16} />}
          onClick={() => setAddProviderOpen(true)}
        >
          {t("models.addProvider")}
        </Button>
      }
      title={t("nav.models")}
    >
      {loading ? (
        <LoadingState message={t("models.loading")} />
      ) : error && !providers.length ? (
        <LoadingState message={error} error onRetry={fetchAll} />
      ) : (
        <div className={ui.content}>
          {linkError && (
            <Alert
              type="warning"
              closable
              message={t("models.unknownTarget")}
            />
          )}
          {(error || pending) && (
            <Alert
              type={error ? "error" : "info"}
              message={error || t("models.reviewChanges")}
              action={
                <Button
                  disabled={editing}
                  onClick={() => {
                    setPending(false);
                    void fetchAll(false);
                  }}
                >
                  {t(error ? "common.retry" : "common.refresh")}
                </Button>
              }
            />
          )}
          {warning && (
            <Alert
              type="warning"
              message={t("models.partialLoadWarning")}
              description={warning}
              action={
                <Button onClick={() => fetchAll(false)}>
                  {t("common.retry")}
                </Button>
              }
            />
          )}
          {(!warning || activeModels) && (
            <GlobalModelDefaults
              activeModels={activeModels}
              providers={providers}
              onSaved={refreshProvidersSilently}
            />
          )}
          {/* ---- Providers Section ---- */}
          <div>
            <h2>{t("models.providersTitle")}</h2>
            <div className={ui.toolbar}>
              <div
                className={ui.tabs}
                role="tablist"
                aria-label={t("models.providersTitle")}
              >
                {(["cloud", "local"] as const).map((tab) => (
                  <button
                    type="button"
                    key={tab}
                    role="tab"
                    aria-selected={activeTab === tab}
                    data-settings-tab={tab}
                    tabIndex={(focusedTab ?? activeTab) === tab ? 0 : -1}
                    onFocus={() => setFocusedTab(tab)}
                    onBlur={() => setFocusedTab(undefined)}
                    onKeyDown={(event) => {
                      if (
                        event.altKey ||
                        event.ctrlKey ||
                        event.metaKey ||
                        (event.key !== "ArrowLeft" &&
                          event.key !== "ArrowRight")
                      )
                        return;
                      event.preventDefault();
                      // With two tabs either direction wraps to the other.
                      // Native Enter and Space still activate via onClick.
                      const other = tab === "cloud" ? "local" : "cloud";
                      event.currentTarget.parentElement
                        ?.querySelector<HTMLButtonElement>(
                          `[data-settings-tab="${other}"]`,
                        )
                        ?.focus();
                    }}
                    onClick={() => handleTabChange(tab)}
                  >
                    {t(
                      tab === "cloud"
                        ? "models.cloudGroup"
                        : "models.localCustomGroup",
                    )}{" "}
                    <span>{tab === "cloud" ? cloudCount : localCount}</span>
                  </button>
                ))}
              </div>
              <Input
                placeholder={t("models.searchPlaceholder")}
                value={searchQuery}
                onChange={(e) => {
                  remember("");
                  setSearchQuery(e.target.value);
                }}
                onFocus={() => setSearchReadOnly(false)}
                className={ui.search}
                prefix={<Search size={16} strokeWidth={1.5} />}
                allowClear
                readOnly={searchReadOnly}
                autoComplete="off"
                name="models-provider-search-nofill"
                data-form-type="other"
              />
            </div>
            {previousQuery && (
              <Button
                type="link"
                onClick={() => {
                  setSearchQuery(previousQuery);
                  remember("");
                }}
              >
                {t("common.back")} · {previousQuery}
              </Button>
            )}
            {!hasSearchQuery && activeTab === "local" && !localCount && (
              <p role="status">{t("models.emptyDirectory")}</p>
            )}
            {hasSearchQuery && !activeTabHasSearchResults ? (
              <div className={styles.searchEmpty} role="status">
                <SearchX size={18} strokeWidth={1.6} aria-hidden="true" />
                <span>
                  {t("models.noSearchResults", {
                    query: deferredSearchQuery.trim(),
                  })}
                </span>
              </div>
            ) : activeTab === "cloud" ? (
              <>
                {/* Cloud Configured */}
                <div className={ui.section}>
                  {connectionHeading(configuredCount, pendingCount)}
                  {cloudConfiguredGrouped.length > 0 ||
                  cloudConfiguredUngrouped.length > 0 ? (
                    <div className={ui.rows}>
                      {cloudConfiguredGrouped.map((group) => (
                        <ProviderGroupCard
                          key={group.groupKey}
                          group={group}
                          selectedId={selected[group.groupKey]}
                          query={deferredSearchQuery}
                          onSelect={(id) => {
                            setSelected((old) => ({
                              ...old,
                              [group.groupKey]: id,
                            }));
                            const item = group.providers.find(
                              (p) => p.id === id,
                            );
                            if (
                              item &&
                              !matchesConnection(item, searchQuery, t)
                            ) {
                              remember(searchQuery);
                              setSearchQuery("");
                            }
                          }}
                          onSaved={refreshProvidersSilently}
                          onOpenConfig={handleOpenConfig}
                          onOpenModels={handleOpenModels}
                        />
                      ))}
                      {renderProviderCards(cloudConfiguredUngrouped)}
                    </div>
                  ) : hasSearchQuery ? null : (
                    <div className={styles.emptyConfigured}>
                      <span
                        className={styles.emptyConfiguredIcon}
                        aria-hidden="true"
                      >
                        <Plug size={22} strokeWidth={1.6} />
                      </span>
                      <div>
                        <h3>{t("models.connectProviderTitle")}</h3>
                        {cloudAvailableGroups.length > 0 && (
                          <p>{t("models.noConfigured")}</p>
                        )}
                      </div>
                    </div>
                  )}
                </div>

                {/* Cloud Available */}
                {cloudAvailableGroups.length > 0 && (
                  <div id="available-providers" className={ui.section}>
                    <div className={ui.heading}>
                      <h3>
                        {t("models.availableGroup")}{" "}
                        <span>{cloudAvailableGroups.length}</span>
                      </h3>
                    </div>
                    <div className={ui.grid}>
                      {cloudAvailableGroups.map((g) => (
                        <Popover
                          key={g.key}
                          placement="bottomLeft"
                          open={openGroup === g.key}
                          onOpenChange={(open) =>
                            setOpenGroup(open ? g.key : null)
                          }
                          trigger={g.providers.length > 1 ? "click" : []}
                          destroyOnHidden
                          fresh
                          content={
                            <>
                              {openGroup === g.key ? (
                                <div
                                  role="group"
                                  onKeyDown={(event) => {
                                    if (event.key === "Escape") {
                                      setOpenGroup(null);
                                      groupAnchor.current?.focus();
                                    }
                                  }}
                                  aria-label={t("models.selectVariant", {
                                    name: g.name,
                                  })}
                                  className={ui.choices}
                                >
                                  {g.providers.map((p) => (
                                    <button
                                      type="button"
                                      autoFocus={p === g.providers[0]}
                                      key={p.id}
                                      onClick={() => {
                                        groupAnchor.current?.focus();
                                        setOpenGroup(null);
                                        handleOpenConfig(p);
                                      }}
                                    >
                                      {variantLabel(p, t)}
                                      {p.is_free_tier && <small>FREE</small>}
                                    </button>
                                  ))}
                                </div>
                              ) : null}
                            </>
                          }
                        >
                          <button
                            type="button"
                            className={ui.tile}
                            aria-expanded={
                              g.providers.length > 1
                                ? openGroup === g.key
                                : undefined
                            }
                            aria-label={
                              g.providers.length > 1
                                ? t("models.selectVariant", { name: g.name })
                                : g.name
                            }
                            onClick={(event) => {
                              groupAnchor.current = event.currentTarget;
                              if (g.providers.length === 1)
                                handleOpenConfig(g.firstProvider);
                            }}
                          >
                            <ProviderIcon
                              providerId={g.firstProvider.id}
                              size={24}
                              decorative
                              loading="lazy"
                            />
                            <span>
                              {g.name}
                              {g.providers.length > 1 && (
                                <small>
                                  {t("models.methods", {
                                    count: g.providers.length,
                                  })}
                                </small>
                              )}
                            </span>
                            {g.hasFree && <small>FREE</small>}
                            <ChevronRight size={15} />
                          </button>
                        </Popover>
                      ))}
                    </div>
                  </div>
                )}
              </>
            ) : (
              <>
                {/* Local Configured */}
                {localConfigured.length > 0 && (
                  <div className={ui.section}>
                    <div className={ui.heading}>
                      {connectionHeading(
                        localSavedCount,
                        localConfigured.length - localSavedCount,
                      )}
                    </div>
                    <div className={ui.rows}>
                      {renderProviderCards(localConfigured)}
                    </div>
                  </div>
                )}

                {/* Local Available */}
                {localAvailable.length > 0 && (
                  <div className={ui.section}>
                    <div className={ui.heading}>
                      <h3>
                        {t("models.availableGroup")}{" "}
                        <span>{localAvailable.length}</span>
                      </h3>
                    </div>
                    <div className={ui.grid}>
                      {localAvailable.map((provider) => (
                        <button
                          type="button"
                          key={provider.id}
                          className={ui.tile}
                          onClick={() => handleOpenConfig(provider)}
                        >
                          <ProviderIcon
                            providerId={provider.id}
                            size={24}
                            decorative
                            loading="lazy"
                          />
                          <span className={ui.name}>{provider.name}</span>
                          <span className={ui.action}>
                            <ChevronRight
                              size={14}
                              strokeWidth={1.7}
                              aria-hidden="true"
                            />
                          </span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
          <CustomProviderModal
            open={addProviderOpen}
            onClose={() => setAddProviderOpen(false)}
            onSaved={refreshProvidersSilently}
          />

          {/* Shared Modal instances — one each for the entire page */}
          {configModalProvider && (
            <ProviderConfigModal
              provider={configModalProvider}
              activeModels={activeModels}
              key={configModalProvider.id}
              open={configOpen}
              onClose={() => setConfigOpen(false)}
              onSaved={refreshProvidersSilently}
            />
          )}
          {modelsModalProvider && (
            <ModelManageModal
              activeModels={activeModels}
              key={modelsModalProvider.id}
              provider={modelsModalProvider}
              open={modelsOpen}
              onClose={() => setModelsOpen(false)}
              onSaved={refreshProvidersSilently}
              onProviderUpdated={(p) =>
                setModelsModalProvider((current) =>
                  current?.id === p.id ? p : current,
                )
              }
            />
          )}
        </div>
      )}
    </CollectionPageShell>
  );
}

export default ModelsPage;
