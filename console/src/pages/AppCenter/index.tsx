import { SearchField } from "@/components/interaction/SearchField";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import { ExtensionTabs } from "@/pages/Market/components/ExtensionToolbar";
import { ExtensionControls } from "@/pages/Market/components/ExtensionToolbar";
/**
 * AppCenter/index.tsx — App Center page: grid of installed PawApps.
 *
 * Lists all plugins with `meta.pawapp` from the backend. Clicking an
 * app renders its registered route component INLINE within this page
 * (no full-page navigation). The classic console mirrors the app path in the
 * URL; the Desktop OS keeps its single `/os` browser entry point.
 */
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useParams, useSearchParams } from "react-router-dom";
import { Empty, Spin, Select, Modal, Button, Dropdown } from "antd";
import type { MenuProps } from "antd";
import {
  AppWindow,
  BadgeCheck,
  CircleX,
  RefreshCw,
  Info,
  Store,
  X,
} from "lucide-react";
import { MarketplaceHeader } from "@/pages/Market/components/MarketplaceHeader";
import { useAppMessage } from "@/hooks/useAppMessage";
import { lookupInstalledPluginLinks } from "@/api/modules/communityReport";
import type { InstallationOrigin } from "@/api/types/community";
import { hasCommunityFeedback } from "@/components/CommunityFeedback";
import { pawappApi } from "../../api/modules/pawapp";
import type { InstallPluginResult } from "../../api/modules/plugin";
import { useRoutes } from "../../plugins/registry/hooks";
import { PawAppAccessGate } from "../../plugins/PawAppAccessGate";
import {
  loadPawApp,
  PawAppStartingError,
  reloadPawApp,
} from "../../plugins/usePluginLoader";
import { removePluginAppState } from "../../os/osCleanup";
import {
  getPawAppIdFromPath,
  setActivePawAppId,
} from "../../plugins/pawapp-sdk/context";
import { AppCard, type AppCardData } from "./AppCard";
import { pickAppDescription } from "./appDescription";
import { ChunkErrorBoundary } from "@/components/ChunkErrorBoundary";
import {
  addRouterBasename,
  getOsPawAppIdFromHistoryState,
  getOsRootHref,
  isOsPath,
  withOsPawAppHistoryState,
} from "../../utils/navigationMode";
import styles from "./index.module.less";

// Code-split market views so their bundle + network fetch never block the
// installed-apps section from rendering or being used.
const AppMarket = lazy(() =>
  import("./AppMarket").then((m) => ({ default: m.AppMarket })),
);

const { Option } = Select;

/** URL-persisted App Center views; unknown values fall back to installed. */
type AppCenterView = "installed" | "official" | "market";
// Featured installed apps (e.g. Creator) are pinned to the top of the grid.
// Lower index = higher placement.
const FEATURED_APP_IDS = ["qwenpaw-creator"];

function featuredRank(id: string): number {
  const index = FEATURED_APP_IDS.indexOf(id);
  return index === -1 ? FEATURED_APP_IDS.length : index;
}

// The lookup returns the whole catalog. Keep one retry for the collection,
// and never replace an installation's explicit provenance with a lookup.
function useCommunityLinks(apps: AppCardData[] | null) {
  const [links, setLinks] = useState(new Map<string, InstallationOrigin>());
  const [failed, setFailed] = useState(false);
  const [pending, setPending] = useState(false);
  const [retry, setRetry] = useState(0);
  const lastRetry = useRef(0);

  useEffect(() => {
    if (!apps) return;
    const missing = apps.filter(
      (app) => !hasCommunityFeedback(app.installation_origin),
    );
    const force = lastRetry.current !== retry;
    lastRetry.current = retry;
    if (!force) {
      setLinks(new Map());
      setFailed(false);
    }
    if (!missing.length) return;
    let active = true;
    setPending(true);
    lookupInstalledPluginLinks(force)
      .then(({ resources, lookup_failed_ids }) => {
        if (!active) return;
        const resolved = new Map<string, InstallationOrigin>();
        for (const { local_id, origin } of resources) {
          if (local_id && hasCommunityFeedback(origin)) {
            resolved.set(local_id, origin);
          }
        }
        setLinks(resolved);
        setFailed(missing.some(({ id }) => lookup_failed_ids?.includes(id)));
      })
      .catch(() => {
        if (active) setFailed(true);
      })
      .finally(() => {
        if (active) setPending(false);
      });
    return () => {
      active = false;
    };
  }, [apps, retry]);

  return {
    links,
    failed,
    pending,
    retry: () => setRetry((value) => value + 1),
  };
}

export default function AppCenterPage() {
  const { t, i18n } = useTranslation();
  const { appId } = useParams();
  const { message } = useAppMessage();
  const routes = useRoutes();
  const [searchParams, setSearchParams] = useSearchParams();
  const [apps, setApps] = useState<AppCardData[]>([]);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState("");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [activeApp, setActiveApp] = useState<AppCardData | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const aboutOpen = useRef(false);
  const launcher = useRef<string | null>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const [loadError, setLoadError] = useState(false);

  // View state is URL-driven so refresh / back / forward keep working.
  // Unknown `view` values safely fall back to the installed-apps view.
  const viewParam = searchParams.get("view");
  const view: AppCenterView =
    viewParam === "official" || viewParam === "market"
      ? viewParam
      : "installed";

  const community = useCommunityLinks(
    view === "installed" && !activeApp && !loading && !loadError ? apps : null,
  );

  const switchView = (next: AppCenterView) => {
    const params = new URLSearchParams(searchParams);
    if (next === "installed") params.delete("view");
    else params.set("view", next);
    setSearchParams(params);
  };

  const fetchApps = async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const data = await pawappApi.list();
      setApps(
        data.apps.map((app) => ({
          id: app.id,
          name: app.name,
          author: app.author,
          version: app.version,
          description: app.description,
          description_i18n: app.description_i18n ?? {},
          category: app.category ?? "",
          icon: app.icon ?? "",
          icon_url: app.icon_url ?? "",
          entry_page: app.entry_page ?? "",
          launch_scope: app.launch_scope ?? "page",
          status: app.status,
          installation_origin: app.installation_origin,
        })),
      );
    } catch (err) {
      console.error("Failed to fetch PawApps:", err);
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  };

  const handleMarketInstalled = async (result: InstallPluginResult) => {
    const wasInstalled = apps.some((app) => app.id === result.id);
    const appLoad = wasInstalled
      ? reloadPawApp(result.id)
      : loadPawApp(result.id);
    const appsRefresh = fetchApps();
    await appLoad;
    await appsRefresh;
  };

  useEffect(() => {
    fetchApps();
  }, []);

  // Deep-link / refresh support: when the URL carries an app id (e.g. a hard
  // reload at /apps/<id>), open that app inline once the list has loaded so
  // the App Center wrapper (with its back bar) stays in place.
  useEffect(() => {
    if (!appId) return;
    const found = apps.find((a) => a.id === appId);
    if (found) setActiveApp(found);
  }, [appId, apps]);

  useEffect(() => {
    setActivePawAppId(activeApp?.id ?? null);
    return () => setActivePawAppId(null);
  }, [activeApp?.id]);

  // Compute available categories
  const categories = useMemo(() => {
    const cats = new Set<string>();
    for (const app of apps) {
      if (app.category) cats.add(app.category);
    }
    return Array.from(cats).sort();
  }, [apps]);

  const installedAppVersions = useMemo(
    () => new Map(apps.map((app) => [app.id, app.version])),
    [apps],
  );

  // Filter apps (featured apps stay pinned to the top, stable otherwise)
  const filteredApps = useMemo(() => {
    return apps
      .filter((app) => {
        const description = pickAppDescription(app, i18n.language);
        const matchesSearch =
          !searchQuery ||
          app.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
          description.toLowerCase().includes(searchQuery.toLowerCase());
        const matchesCategory =
          categoryFilter === "all" || app.category === categoryFilter;
        return matchesSearch && matchesCategory;
      })
      .sort((a, b) => featuredRank(a.id) - featuredRank(b.id));
  }, [apps, searchQuery, categoryFilter, i18n.language]);

  const appTarget = (app: AppCardData) => app.entry_page || `/apps/${app.id}`;

  const activeRoute = useMemo(() => {
    if (!activeApp) return null;
    const target = appTarget(activeApp);
    return routes.find((route) => route.path === target) ?? null;
  }, [activeApp, routes]);

  const handleAppClick = async (app: AppCardData) => {
    const target = appTarget(app);
    try {
      await loadPawApp(app.id, target);
    } catch (error) {
      if (!(error instanceof PawAppStartingError)) {
        message.error(
          error instanceof Error
            ? error.message
            : t("appCenter.appLoadFailed", "Failed to load app"),
        );
        return;
      }
    }
    if (isOsPath(window.location.pathname)) {
      window.history.pushState(
        withOsPawAppHistoryState(window.history.state, app.id),
        "",
        getOsRootHref(window.location.pathname),
      );
    } else {
      window.history.pushState(
        { pawappInline: true },
        "",
        addRouterBasename(window.location.pathname, target),
      );
    }
    launcher.current = app.id;
    setActiveApp(app);
  };

  const handleBack = () => {
    if (isOsPath(window.location.pathname)) {
      if (getOsPawAppIdFromHistoryState(window.history.state)) {
        window.history.back();
        return;
      }
      window.history.replaceState(
        withOsPawAppHistoryState(window.history.state, null),
        "",
        getOsRootHref(window.location.pathname),
      );
      setActiveApp(null);
      return;
    }
    if (window.history.state?.pawappInline === true) {
      window.history.back();
      return;
    }
    window.history.pushState(
      {},
      "",
      addRouterBasename(window.location.pathname, "/market"),
    );
    setActiveApp(null);
  };

  const handleUninstall = (app: AppCardData) => {
    Modal.confirm({
      title: t("appCenter.uninstallConfirmTitle", "Uninstall app?"),
      content: t("appCenter.uninstallConfirmContent", {
        name: app.name,
        defaultValue:
          `This will delete the app directory of "${app.name}". ` +
          "This cannot be undone.",
      }),
      okText: t("confirmation.uninstallApp"),
      autoFocusButton: "cancel",
      okButtonProps: { danger: true },
      cancelText: t("common.cancel", "Cancel"),
      onOk: async () => {
        try {
          await pawappApi.uninstall(app.id);
          removePluginAppState(app.id);
          message.success(t("appCenter.uninstallSuccess", "App uninstalled"));
          await fetchApps();
        } catch (err) {
          message.error(
            err instanceof Error
              ? err.message
              : t("appCenter.uninstallFailed", "Uninstall failed"),
          );
          throw err;
        }
      },
    });
  };

  // Keep the inline view in sync with browser back/forward.
  useEffect(() => {
    const onPop = (event: PopStateEvent) => {
      const appId = isOsPath(window.location.pathname)
        ? getOsPawAppIdFromHistoryState(event.state)
        : getPawAppIdFromPath(window.location.pathname);
      if (!appId) {
        setActiveApp(null);
        return;
      }
      setActiveApp(apps.find((app) => app.id === appId) ?? null);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [apps]);

  useEffect(() => {
    if (activeApp) {
      menuButton.current?.focus();
    } else {
      setMenuOpen(false);
      if (launcher.current) {
        document.getElementById(`app-center-open-${launcher.current}`)?.focus();
        launcher.current = null;
      }
    }
  }, [activeApp]);

  // ESC key to close app and return to list
  useEffect(() => {
    if (!activeApp) return;
    const handleEsc = (e: KeyboardEvent) => {
      if (
        e.key === "Escape" &&
        !e.defaultPrevented &&
        !e.isComposing &&
        !e.repeat &&
        !menuOpen &&
        !aboutOpen.current
      ) {
        handleBack();
      }
    };
    window.addEventListener("keydown", handleEsc);
    return () => window.removeEventListener("keydown", handleEsc);
  }, [activeApp, menuOpen]);

  // ── Embedded app view ─────────────────────────────────────────────────────
  if (activeApp) {
    const AppComponent = activeRoute?.Component;
    // App menu items
    const appMenuItems: MenuProps["items"] = [
      {
        key: "about",
        icon: <Info size={14} />,
        label: t("appCenter.aboutApp", "关于应用"),
        onClick: () => {
          aboutOpen.current = true;
          Modal.info({
            afterClose: () => {
              aboutOpen.current = false;
              menuButton.current?.focus();
            },
            title: activeApp.name,
            width: 500,
            content: (
              <div className={styles.previewBody}>
                <p>
                  <strong>{t("appCenter.version", "版本")}:</strong>{" "}
                  {activeApp.version}
                </p>
                <p>
                  <strong>{t("appCenter.id", "ID")}:</strong> {activeApp.id}
                </p>
                {activeApp.category && (
                  <p>
                    <strong>{t("appCenter.category", "分类")}:</strong>{" "}
                    {activeApp.category}
                  </p>
                )}
                {pickAppDescription(activeApp, i18n.language) && (
                  <p>
                    <strong>{t("appCenter.description", "描述")}:</strong>{" "}
                    {pickAppDescription(activeApp, i18n.language)}
                  </p>
                )}
              </div>
            ),
          });
        },
      },
      {
        type: "divider",
      },
      {
        key: "exit",
        icon: <X size={14} />,
        label: t("appCenter.exitApp", "退出应用"),
        onClick: handleBack,
      },
    ];

    return (
      <div className={styles.embedPage}>
        {/* Floating capsule button - WeChat mini-program style */}
        <div className={styles.floatingCapsule}>
          <Dropdown
            menu={{ items: appMenuItems }}
            open={menuOpen}
            onOpenChange={setMenuOpen}
            trigger={["click"]}
            placement="bottomRight"
          >
            <button
              ref={menuButton}
              aria-expanded={menuOpen}
              aria-haspopup="menu"
              className={styles.capsuleBtn}
              title={t("appCenter.moreOptions", "更多选项")}
            >
              <span className={styles.capsuleDots}>
                <span></span>
                <span></span>
                <span></span>
              </span>
            </button>
          </Dropdown>
          <div className={styles.capsuleDivider}></div>
          <button
            className={styles.capsuleBtn}
            onClick={handleBack}
            title={t("appCenter.backToListHint", "返回应用列表 (ESC)")}
          >
            <CircleX className={styles.capsuleCloseIcon} size={20} />
          </button>
        </div>

        <div className={styles.embedFrame}>
          <PawAppAccessGate
            appId={activeApp.id}
            entryPage={appTarget(activeApp)}
          >
            {AppComponent ? (
              <ChunkErrorBoundary resetKey={activeApp.id}>
                <AppComponent />
              </ChunkErrorBoundary>
            ) : (
              <Empty
                image={<AppWindow size={48} strokeWidth={1} />}
                description={t(
                  "appCenter.appNotLoaded",
                  "This app is not loaded yet.",
                )}
                style={{ marginTop: 48 }}
              />
            )}
          </PawAppAccessGate>
        </div>
      </div>
    );
  }

  const hasActiveFilters = Boolean(searchQuery) || categoryFilter !== "all";

  const clearFilters = () => {
    setSearchQuery("");
    setCategoryFilter("all");
  };

  const installedContent = (
    <>
      {/* Search & Filter — only useful once apps exist */}
      {apps.length > 0 && (
        <ExtensionControls panel="installed">
          <div className={styles.toolbar}>
            <SearchField
              mode="instant"
              className={styles.searchInput}
              placeholder={t("appCenter.search", "Search apps")}
              value={searchQuery}
              onChange={setSearchQuery}
            />
            {categories.length > 0 && (
              <Select
                aria-label={t("appCenter.category", "Category")}
                value={categoryFilter}
                onChange={setCategoryFilter}
                className={styles.categorySelect}
              >
                <Option value="all">
                  {t("appCenter.allCategories", "All")}
                </Option>
                {categories.map((cat) => (
                  <Option key={cat} value={cat}>
                    {cat}
                  </Option>
                ))}
              </Select>
            )}

            <Button
              type="default"
              className={styles.refreshBtn}
              icon={<RefreshCw size={14} />}
              onClick={fetchApps}
              disabled={loading}
              aria-label={t("common.refresh", "Refresh")}
              title={t("common.refresh", "Refresh")}
            />
            {community.failed && !loading && !loadError && (
              <Button
                type="text"
                title={t("communityFeedback.lookupFailed")}
                loading={community.pending}
                onClick={community.retry}
              >
                {t("communityFeedback.retryLookup")}
              </Button>
            )}
          </div>
        </ExtensionControls>
      )}

      {/* App Grid */}
      {loading ? (
        <div className={styles.stateBlock}>
          <Spin />
        </div>
      ) : loadError ? (
        <Empty
          image={<AppWindow size={44} strokeWidth={1} />}
          description={t(
            "appCenter.loadFailed",
            "Failed to load apps. Please retry.",
          )}
          className={styles.stateBlock}
        >
          <Button icon={<RefreshCw size={14} />} onClick={fetchApps}>
            {t("common.retry", "Retry")}
          </Button>
        </Empty>
      ) : apps.length === 0 ? (
        <Empty
          image={<AppWindow size={44} strokeWidth={1} />}
          description={t("appCenter.noApps", "No apps installed yet")}
          className={styles.stateBlock}
        >
          <div className={styles.emptyActions}>
            <Button
              type="primary"
              icon={<BadgeCheck size={14} />}
              onClick={() => switchView("official")}
            >
              {t("appCenter.browseOfficialApps", "浏览官方应用")}
            </Button>
            <Button
              icon={<Store size={14} />}
              onClick={() => switchView("market")}
            >
              {t("appCenter.browseMarket", "浏览应用市场")}
            </Button>
          </div>
        </Empty>
      ) : filteredApps.length === 0 ? (
        <Empty
          image={<AppWindow size={44} strokeWidth={1} />}
          description={t("appCenter.noResults", "No apps match your search")}
          className={styles.stateBlock}
        >
          {hasActiveFilters && (
            <Button onClick={clearFilters}>
              {t("appCenter.clearFilters", "清除筛选")}
            </Button>
          )}
        </Empty>
      ) : (
        <div className={`${styles.grid} ${layout.matrix}`}>
          {filteredApps.map((app) => (
            <AppCard
              key={app.id}
              app={app}
              communityOrigin={community.links.get(app.id)}
              onClick={handleAppClick}
              onUninstall={handleUninstall}
            />
          ))}
        </div>
      )}
    </>
  );

  return (
    <div className={styles.page}>
      <MarketplaceHeader activeSection="apps" />

      <div className={`${styles.pageBody} ${layout.xframe}`}>
        <div className={styles.pageInner}>
          {/* Tabs act purely as the accessible view switcher; content is
              rendered in mutually exclusive branches below so official /
              market data components are only mounted while active. */}
          <ExtensionTabs
            activeKey={view}
            onChange={(key) => switchView(key as AppCenterView)}
            items={[
              {
                key: "installed",
                label: (
                  <span className={styles.tabLabel}>
                    {t("appCenter.myApps", "我的应用")}
                    {!loading && !loadError && (
                      <span
                        className={styles.countBadge}
                        aria-label={t("appCenter.installedCount", {
                          count: apps.length,
                          defaultValue: `${apps.length} 个应用`,
                        })}
                      >
                        {apps.length}
                      </span>
                    )}
                  </span>
                ),
              },
              {
                key: "official",
                label: (
                  <span className={styles.tabLabel}>
                    {t("appCenter.officialApps", "官方应用")}
                  </span>
                ),
              },
              {
                key: "market",
                label: (
                  <span className={styles.tabLabel}>
                    {t("appCenter.appMarket", "应用市场")}
                  </span>
                ),
              },
            ]}
          >
            {/* Market data is mounted (chunk + request) only while active. */}
            {view === "official" ? (
              <Suspense
                fallback={
                  <div className={styles.stateBlock}>
                    <Spin />
                  </div>
                }
              >
                <AppMarket
                  key="official"
                  channel="official"
                  installedAppVersions={installedAppVersions}
                  installedApps={apps}
                  onInstalled={handleMarketInstalled}
                />
              </Suspense>
            ) : view === "market" ? (
              <Suspense
                fallback={
                  <div className={styles.stateBlock}>
                    <Spin />
                  </div>
                }
              >
                <AppMarket
                  key="community"
                  installedAppVersions={installedAppVersions}
                  installedApps={apps}
                  onInstalled={handleMarketInstalled}
                />
              </Suspense>
            ) : (
              installedContent
            )}
          </ExtensionTabs>
        </div>
      </div>
    </div>
  );
}
