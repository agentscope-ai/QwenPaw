import { useCallback, useEffect, useSyncExternalStore } from "react";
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
import { HarnessReturnLink } from "@/features/harness/navigation";
import { harnessRegistry, refreshHarnessCatalog } from "@/plugins/harnesses";
import { useAgentStore } from "@/stores/agentStore";
import { isPluginActive } from "./utils";
import { resumePendingPluginInstalls } from "./dependencyUpgrade";
import { openExternalLink } from "@/utils/openExternalLink";

export default function PluginManagerPage() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const [searchParams, setSearchParams] = useSearchParams();
  const { state } = useLocation();
  const receipt = state?.installedHarnessPlugin as
    | Pick<InstallPluginResult, "id" | "version">
    | undefined;
  const catalog = useSyncExternalStore(
    harnessRegistry.subscribe,
    harnessRegistry.getSnapshot,
  );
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
  const matches = catalog.filter((row) => row.plugin_id === installed?.id);
  const candidate =
    matches.length === 1 && matches[0].status === "available"
      ? matches[0].id
      : undefined;
  useEffect(() => {
    if (receipt?.id) void refreshHarnessCatalog().catch(() => {});
  }, [receipt?.id, receipt?.version]);

  const handleInstalled = useCallback(
    async (result: InstallPluginResult) => {
      if (
        isHarnessFlow ||
        harnessRegistry.getSnapshot().some((row) => row.plugin_id === result.id)
      ) {
        setSearchParams(searchParams, {
          replace: true,
          state: {
            ...state,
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
    [refresh, isHarnessFlow, searchParams, setSearchParams, state],
  );

  useEffect(
    () =>
      resumePendingPluginInstalls(
        t,
        async (result) => {
          await handleInstalled(result);
          if (result.status === "failed") {
            message.error(
              `${result.name} · ${t("agent.backend.states.failed")}`,
            );
          } else {
            message.success(
              `${t("pluginManager.installSuccess")}: ${result.name}`,
            );
          }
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
        <HarnessReturnLink candidate={candidate} />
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
              active && matches.some((row) => row.status === "available") ? (
                matches
                  .filter((row) => row.status === "available")
                  .map((row) => (
                    <Link
                      key={row.id}
                      state={state}
                      to={`/settings/harness?harness=${encodeURIComponent(
                        row.id,
                      )}`}
                    >
                      {t("harnessSettings.checkConnection", {
                        name: row.label,
                      })}
                    </Link>
                  ))
              ) : (
                <Link
                  state={state}
                  to={`/market?tab=plugins&plugin=${encodeURIComponent(
                    installed.id,
                  )}`}
                >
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
            setSearchParams(next, {
              replace: true,
              state,
            });
          }}
          items={tabItems}
          className={styles.tabs}
        />
      </div>

      <InstallPluginModal {...installModal} />
    </div>
  );
}
