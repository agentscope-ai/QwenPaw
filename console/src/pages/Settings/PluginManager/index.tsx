import actionPaint from "@/styles/primaryAction.module.less";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import { ExtensionTabs } from "@/pages/Market/components/ExtensionToolbar";
import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { InstallPluginResult } from "@/api/modules/plugin";
import { Alert, Button } from "antd";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useMenuItems, useRoutes } from "@/plugins/registry/hooks";
import { usePluginSettingsSearch } from "@/plugins/settingsSearch";

import { ExternalLink, Plus } from "lucide-react";
import { MarketplaceHeader } from "@/pages/Market/components/MarketplaceHeader";
import { usePluginManager } from "./hooks/usePluginManager";
import { useInstallModal } from "./hooks/useInstallModal";
import { InstallPluginModal } from "./components/InstallPluginModal";
import { InstalledPluginList } from "./components/InstalledPluginList";
import { OfficialPluginList } from "./components/OfficialPluginList";
import { MarketPluginList } from "./components/MarketPluginList";
import styles from "./index.module.less";
import { reloadFrontendPlugin } from "@/plugins/usePluginLoader";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAgentStore } from "@/stores/agentStore";
import { resumePendingPluginInstalls } from "./dependencyUpgrade";
import { openExternalLink } from "@/utils/openExternalLink";

export default function PluginManagerPage() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  const location = useLocation();
  const entryKey = (key: string) =>
    JSON.stringify([key, selectedAgent, location.pathname, location.search]);
  const sourceKey = location.state?.pluginListEntry;
  const routes = useRoutes();
  const settings = useMenuItems("primary.settings");
  const searchItems = usePluginSettingsSearch();
  const viewParam = searchParams.get("view");
  const targetPlugin = searchParams.get("plugin") ?? "";
  const activeTab =
    viewParam === "official" || viewParam === "market"
      ? viewParam
      : "installed";

  const {
    plugins,
    loadError,
    updateWarning,
    loading,
    refresh,
    refreshUpdates,
    reserved,
    uninstallingId,
    handleUninstall,
    enablingId,
    enableOne,
    repairOne,
    disableOne,
    updates,
    updatesLoading,
    updatingId,
    updatingAll,
    updateOne,
    updateAll,
  } = usePluginManager();

  const handleInstalled = useCallback(
    async (result: InstallPluginResult) => {
      try {
        if (result.id !== "qwenpaw-mcp" || result.enabled !== false)
          await reloadFrontendPlugin(result.id);
      } finally {
        await refresh();
      }
    },
    [refresh],
  );

  useEffect(
    () =>
      resumePendingPluginInstalls(
        t,
        async (result) => {
          await handleInstalled(result);
          message.success(
            `${t("pluginManager.installSuccess")}: ${result.name}`,
          );
        },
        (error) => message.error(error.message),
      ),
    [handleInstalled, message, selectedAgent, t],
  );

  const installModal = useInstallModal(handleInstalled);

  const installedReady = !loading && !loadError && plugins !== undefined;
  const directory = useRef<HTMLDivElement>(null);
  const retryFocused = useRef(false);
  const showCatalogError = activeTab !== "installed" && loadError;
  useLayoutEffect(() => {
    if (showCatalogError || !retryFocused.current) return;
    retryFocused.current = false;
    if (document.activeElement === document.body)
      directory.current
        ?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')
        ?.focus({ preventScroll: true });
  }, [showCatalogError]);
  const tabItems = [
    {
      key: "installed",
      label: (
        <span>
          {t("pluginManager.installed")}
          {installedReady && (
            <span className={styles.count}>{plugins?.length ?? 0}</span>
          )}
        </span>
      ),
      children: (
        <InstalledPluginList
          key={targetPlugin}
          originKey={entryKey(location.key)}
          restoreKey={entryKey(
            typeof sourceKey === "string" ? sourceKey : location.key,
          )}
          initialSearch={targetPlugin}
          plugins={plugins}
          loadError={loadError}
          updateWarning={updateWarning}
          getSettingsAction={(plugin) => {
            if (!plugin.loaded || plugin.status === "failed") return null;
            const route = routes.find(
              (entry) =>
                entry.source !== "core" &&
                entry.source === plugin.id &&
                !/[:*]/.test(entry.path) &&
                (settings.some((item) => item.route === entry.id) ||
                  searchItems.some(
                    ({ pluginId, item }) =>
                      pluginId === plugin.id && item.routeId === entry.id,
                  )),
            );
            if (!route) return null;
            const returnTo = location.pathname + location.search;
            return () =>
              navigate(route.path, {
                state: {
                  settingsReturnTo: returnTo,
                  settingsPluginContext: {
                    source: route.source,
                    pluginListEntry: location.key,
                    routeId: route.id,
                    returnTo,
                  },
                },
              });
          }}
          loading={loading}
          reserved={reserved}
          uninstallingId={uninstallingId}
          onRefresh={refreshUpdates}
          onUninstall={handleUninstall}
          enablingId={enablingId}
          onEnable={enableOne}
          onRepair={repairOne}
          onDisable={disableOne}
          updates={updates}
          updatesLoading={updatesLoading}
          updatingId={updatingId}
          updatingAll={updatingAll}
          onUpdate={updateOne}
          onUpdateAll={updateAll}
        />
      ),
    },
    {
      key: "official",
      label: t("pluginManager.officialTitle"),
      children: (
        <OfficialPluginList
          installedReady={installedReady}
          key={targetPlugin}
          initialSearch={targetPlugin}
          onInstalled={handleInstalled}
          installedPlugins={plugins ?? []}
          reserved={reserved}
          uninstallingId={uninstallingId}
          onUninstall={handleUninstall}
        />
      ),
    },
    {
      key: "market",
      label: t("pluginManager.marketTitle"),
      children: (
        <MarketPluginList
          installedReady={installedReady}
          key={targetPlugin}
          initialSearch={targetPlugin}
          onInstalled={handleInstalled}
          installedPlugins={plugins ?? []}
        />
      ),
    },
  ];

  return (
    <div className={styles.page}>
      <MarketplaceHeader
        activeSection="plugins"
        extra={
          <div className={styles.headerActions}>
            <Button
              icon={<ExternalLink size={16} />}
              onClick={() =>
                openExternalLink("https://platform.agentscope.io/plugins")
              }
            >
              {t("pluginManager.publishBtn")}
            </Button>
            <Button
              type="primary"
              className={actionPaint.primary}
              icon={<Plus size={16} />}
              onClick={installModal.openModal}
            >
              {t("pluginManager.installBtn")}
            </Button>
          </div>
        }
      />

      <div ref={directory} className={`${styles.content} ${layout.xframe}`}>
        {showCatalogError && (
          <Alert
            type="error"
            showIcon
            message={t("pluginManager.loadFailed")}
            action={
              <Button
                onFocus={() => {
                  retryFocused.current = true;
                }}
                onBlur={() => {
                  retryFocused.current = false;
                }}
                loading={loading}
                onClick={refreshUpdates}
              >
                {t("common.retry")}
              </Button>
            }
          />
        )}
        <ExtensionTabs
          activeKey={activeTab}
          onChange={(key) => {
            const next = new URLSearchParams(searchParams);
            if (key === "installed") next.delete("view");
            else next.set("view", key);
            setSearchParams(next, { replace: true });
          }}
          items={tabItems}
        />
      </div>

      <InstallPluginModal {...installModal} />
    </div>
  );
}
