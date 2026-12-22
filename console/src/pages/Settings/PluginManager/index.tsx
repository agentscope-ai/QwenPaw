import { useCallback, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { InstallPluginResult } from "@/api/modules/plugin";
import { Alert, Badge, Button, Tabs } from "antd";
import { Link, useLocation, useSearchParams } from "react-router-dom";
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
import {
  HarnessReturnLink,
  harnessSettingsPath,
  installedPluginPath,
} from "@/features/harness/navigation";
import {
  harnessRegistry,
  refreshHarnessCatalog,
  useHarnessCatalog,
} from "@/plugins/harnesses";
import { useAgentStore } from "@/stores/agentStore";
import { isPluginActive } from "./utils";
import {
  notifyInstallResult,
  resumePendingPluginInstalls,
} from "./dependencyUpgrade";
import { openExternalLink } from "@/utils/openExternalLink";

export default function PluginManagerPage() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const [searchParams, setSearchParams] = useSearchParams();
  const { state } = useLocation();
  // An install can finish after the user has moved on. Its receipt goes to
  // the page as it is then, and only while this page is still open. Each
  // render's setter knows only that render's query, so the latest is kept.
  const page = useRef({ state, setSearchParams });
  page.current = { state, setSearchParams };
  const open = useRef(false);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);
  const receipt = state?.installedHarnessPlugin as
    | Pick<InstallPluginResult, "id" | "version">
    | undefined;
  const catalog = useHarnessCatalog();
  const isHarnessFlow = searchParams.get("category") === "harness";
  const viewParam = searchParams.get("view");
  const targetPlugin = searchParams.get("plugin") ?? "";
  const activeTab =
    viewParam === "official" || viewParam === "market"
      ? viewParam
      : "installed";

  const {
    plugins,
    loading,
    refresh,
    refreshUpdates,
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

  const installed =
    receipt &&
    plugins?.find(
      (plugin) =>
        plugin.id === receipt.id && plugin.version === receipt.version,
    );
  const active = installed && installed.enabled && isPluginActive(installed);
  const harnesses = active
    ? catalog.filter(
        (row) =>
          !row.instance_of &&
          row.plugin_id === installed.id &&
          row.status === "available",
      )
    : [];
  useEffect(() => {
    if (receipt?.id) void refreshHarnessCatalog().catch(() => {});
  }, [receipt?.id, receipt?.version]);

  const handleInstalled = useCallback(
    async (result: InstallPluginResult) => {
      if (
        open.current &&
        (isHarnessFlow ||
          harnessRegistry
            .getSnapshot()
            .some((row) => row.plugin_id === result.id))
      ) {
        page.current.setSearchParams((current) => current, {
          replace: true,
          state: {
            ...page.current.state,
            installedHarnessPlugin: { id: result.id, version: result.version },
          },
        });
      }
      try {
        if (result.status !== "failed") await reloadFrontendPlugin(result.id);
      } finally {
        await refresh();
      }
    },
    [refresh, isHarnessFlow],
  );

  useEffect(
    () =>
      resumePendingPluginInstalls(
        t,
        async (result) => {
          await handleInstalled(result);
          notifyInstallResult(message, t, result);
        },
        (error) => message.error(error.message),
      ),
    [handleInstalled, message, selectedAgent, t],
  );

  const installModal = useInstallModal(handleInstalled);

  const tabItems = [
    {
      key: "installed",
      label: (
        <span>
          {t("pluginManager.installed")}
          {updates.size > 0 && (
            <Badge count={updates.size} style={{ marginLeft: 8 }} />
          )}
        </span>
      ),
      children: (
        <InstalledPluginList
          key={targetPlugin}
          initialSearch={targetPlugin}
          plugins={plugins}
          loading={loading}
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
          key={targetPlugin}
          initialSearch={targetPlugin}
          onInstalled={handleInstalled}
          installedPlugins={plugins ?? []}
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
              icon={<Plus size={16} />}
              onClick={installModal.openModal}
            >
              {t(
                activeTab === "official" && isHarnessFlow
                  ? "harnessSettings.installZip"
                  : "pluginManager.installBtn",
              )}
            </Button>
          </div>
        }
      />

      <div className={styles.content}>
        <HarnessReturnLink />
        {installed && (
          <Alert
            showIcon
            type={active ? "success" : "warning"}
            message={`${installed.name} · ${installed.version} · ${t(
              active
                ? "common.enabled"
                : installed.status === "failed"
                ? "agent.backend.states.failed"
                : "agent.backend.states.disabled",
            )}`}
            description={
              installed.diagnostics?.length ? (
                <details>
                  <summary>{t("appCenter.details")}</summary>
                  {installed.diagnostics.join(" · ")}
                </details>
              ) : undefined
            }
            action={
              harnesses.length ? (
                harnesses.map((row) => (
                  <Link
                    key={row.id}
                    state={state}
                    to={harnessSettingsPath(row.id)}
                  >
                    {t(
                      row.settings_only
                        ? "harnessSettings.manageInstances"
                        : "harnessSettings.checkConnection",
                      { name: row.label },
                    )}
                  </Link>
                ))
              ) : (
                <Link state={state} to={installedPluginPath(installed.id)}>
                  {t("pluginManager.installed")}
                </Link>
              )
            }
          />
        )}
        <Tabs
          activeKey={activeTab}
          onChange={(key) => {
            const next = new URLSearchParams(searchParams);
            if (key === "installed") next.delete("view");
            else next.set("view", key);
            setSearchParams(next, { replace: true, state });
          }}
          items={tabItems}
          className={styles.tabs}
        />
      </div>

      <InstallPluginModal {...installModal} />
    </div>
  );
}
