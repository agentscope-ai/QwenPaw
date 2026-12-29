import {
  useOperations,
  reserveCatalog,
  releaseCatalog,
  MCP_ID,
  allowsPluginSource,
  upgrading,
  reserveUpdates,
  releaseUpdates,
  canUninstall,
  invalidate,
  revisions,
} from "../pluginOperations";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { Modal } from "antd";
import { useRequest } from "ahooks";
import { getApiUrl } from "@/api/config";
import { buildAuthHeaders } from "@/api/authHeaders";
import { useAppMessage } from "@/hooks/useAppMessage";
import { pluginErrorMessage } from "@/utils/pluginError";
import {
  fetchPluginCatalog,
  installPlugin,
  type PluginInfo,
  type PluginUpdateInfo,
  uninstallPlugin,
  setPluginEnabled,
  repairPluginDependencies,
} from "@/api/modules/plugin";
import {
  buildMarketDownloadUrl,
  fetchMarketPlugins,
  type MarketPluginEntry,
} from "@/api/modules/pluginMarket";
import { compareVersions } from "@/layouts/constants";
import { marketPluginMatches } from "@/utils/marketPluginIdentity";
import {
  ensureEnabledPlugin,
  reloadFrontendPlugin,
  reloadPawApp,
  unloadPluginRuntime,
} from "@/plugins/usePluginLoader";
import { refreshHarnessCatalog } from "@/plugins/harnesses";
import { removePluginAppState } from "@/os/osCleanup";
import { runPluginInstall } from "../dependencyUpgrade";

const MARKET_PAGE_SIZE = 50;
const MARKET_MAX_PAGES = 20;

function addMarketUpdate(
  updates: Map<string, PluginUpdateInfo>,
  plugin: PluginInfo,
  entry: MarketPluginEntry,
) {
  if (plugin.id === MCP_ID || !marketPluginMatches(plugin, entry)) return;
  if (compareVersions(entry.version, plugin.version) <= 0) return;
  const currentUpdate = updates.get(plugin.id);
  if (
    currentUpdate &&
    compareVersions(currentUpdate.version, entry.version) >= 0
  ) {
    return;
  }
  updates.set(plugin.id, {
    version: entry.version,
    source: buildMarketDownloadUrl(entry),
    name: entry.display_name,
  });
}

async function reloadInstalledPluginRuntime(plugin: PluginInfo): Promise<void> {
  if (!plugin.frontend_entry) return;
  if (plugin.plugin_type === "app") {
    await reloadPawApp(plugin.id);
    return;
  }
  await reloadFrontendPlugin(plugin.id);
}

async function activateUpdate(
  plugin: PluginInfo,
  result: Awaited<ReturnType<typeof installPlugin>>,
  t: (key: string) => string,
) {
  if (plugin.id === MCP_ID) {
    if (result.id !== MCP_ID || (!result.loaded && result.enabled !== false))
      throw new Error(t("mcp.plugin.failed"));
    if (result.enabled === false) return;
    try {
      await reloadInstalledPluginRuntime(plugin);
    } catch {
      throw new Error(t("mcp.plugin.frontendRefreshFailed"));
    }
    return;
  }
  await reloadInstalledPluginRuntime(plugin);
}

async function ensureInstalledPluginRuntime(plugin: PluginInfo): Promise<void> {
  if (!plugin.frontend_entry) return;
  await ensureEnabledPlugin(
    plugin.id,
    plugin.plugin_type === "app" ? { expectedType: "app" } : {},
  );
}

// The general plugin discovery API deliberately tolerates non-2xx as [].
// Only an authoritative catalog can justify writes from this management page.
async function readInstalled(): Promise<PluginInfo[]> {
  const response = await fetch(getApiUrl("/plugins"), {
    headers: buildAuthHeaders(),
  });
  if (!response.ok) throw new Error("Installed plugins unavailable");
  const data: unknown = await response.json();
  if (
    !Array.isArray(data) ||
    data.some((item) => !item || typeof item.id !== "string" || !item.id.trim())
  )
    throw new Error("Invalid installed plugin list");
  return data;
}

// Refresh the currently mounted consumers, even if the initiating tab closed.
const readers = new Set<() => void>();
function refreshReaders() {
  for (const refresh of readers) refresh();
}
export function usePluginManager() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [enablingId, setEnablingId] = useState<string | null>(null);
  const {
    uninstallingId,
    updatingId,
    updatingAll,
    reserved,
    catalog,
    upgrades,
  } = useOperations();
  const [updates, setUpdates] = useState<Map<string, PluginUpdateInfo>>(
    new Map(),
  );
  const [checkedPlugins, setCheckedPlugins] = useState<PluginInfo[]>();
  const [updatesLoading, setUpdatesLoading] = useState(false);
  const [updateWarning, setUpdateWarning] = useState("");
  const updateRequestRef = useRef<AbortController | null>(null);
  const marketEntriesRef = useRef<MarketPluginEntry[] | null>(null);

  const {
    data: plugins,
    error: loadError,
    loading,
    refresh,
  } = useRequest(readInstalled, {
    onError: () => message.error(t("pluginManager.loadFailed")),
  });

  // Dialog callbacks can outlive the catalog on which the user confirmed.
  const validCatalog = useRef<PluginInfo[]>();
  useLayoutEffect(() => {
    validCatalog.current = loading || loadError ? undefined : plugins;
    return () => {
      validCatalog.current = undefined;
    };
  }, [loading, loadError, plugins]);
  const isCurrent = useCallback(
    () => !!plugins && validCatalog.current === plugins,
    [plugins],
  );

  useEffect(() => {
    readers.add(refresh);
    return () => {
      readers.delete(refresh);
    };
  }, [refresh]);

  const loadUpdates = useCallback(async (installed: PluginInfo[]) => {
    updateRequestRef.current?.abort();
    setUpdateWarning("");
    if (installed.length === 0) {
      setUpdatesLoading(false);
      setUpdates(new Map());
      return;
    }

    const controller = new AbortController();
    updateRequestRef.current = controller;
    setUpdatesLoading(true);
    try {
      const nextUpdates = new Map<string, PluginUpdateInfo>();
      const catalog = await fetchPluginCatalog().catch(() => null);
      if (controller.signal.aborted) return;
      if (!catalog) setUpdateWarning("pluginManager.catalogLoadFailed");

      for (const entry of catalog?.plugins ?? []) {
        const plugin = installed.find((item) => item.id === entry.plugin_id);
        if (!plugin || !entry.upgrade_available) continue;
        // MCP is distributed only via the validated optional payload.
        if (!allowsPluginSource(plugin.id, entry.install_url)) continue;
        const currentUpdate = nextUpdates.get(plugin.id);
        if (
          currentUpdate &&
          compareVersions(currentUpdate.version, entry.version) >= 0
        ) {
          continue;
        }
        nextUpdates.set(plugin.id, {
          version: entry.version,
          source: entry.install_url,
          name: entry.name,
        });
      }

      let marketEntries = marketEntriesRef.current;
      if (marketEntries === null) {
        marketEntries = [];
        const seenEntryIds = new Set<string>();
        let page = 1;
        let total = Number.POSITIVE_INFINITY;
        try {
          while (
            !controller.signal.aborted &&
            page <= MARKET_MAX_PAGES &&
            marketEntries.length < total
          ) {
            const result = await fetchMarketPlugins(
              {
                page_number: page,
                page_size: MARKET_PAGE_SIZE,
                sort_by: "updated_time",
              },
              { signal: controller.signal },
            );
            total = result.total;
            if (result.plugins.length === 0) break;

            const previousSize = seenEntryIds.size;
            for (const entry of result.plugins) {
              if (seenEntryIds.has(entry.id)) continue;
              seenEntryIds.add(entry.id);
              marketEntries.push(entry);
            }
            if (seenEntryIds.size === previousSize) break;
            page += 1;
          }
          if (!controller.signal.aborted)
            marketEntriesRef.current = marketEntries;
        } catch (err) {
          if (controller.signal.aborted) return;
          console.warn("Failed to check community plugin updates", err);
          if (catalog) setUpdateWarning("pluginManager.marketLoadFailed");
        }
      }

      if (controller.signal.aborted) return;
      for (const plugin of installed) {
        for (const entry of marketEntries) {
          addMarketUpdate(nextUpdates, plugin, entry);
        }
      }
      setUpdates(nextUpdates);
    } finally {
      if (updateRequestRef.current === controller) {
        setCheckedPlugins(installed);
        updateRequestRef.current = null;
        setUpdatesLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadUpdates(plugins ?? []);
    return () => updateRequestRef.current?.abort();
  }, [loadUpdates, plugins]);

  const refreshUpdates = useCallback(() => {
    marketEntriesRef.current = null;
    return refresh();
  }, [refresh]);

  const updateOne = useCallback(
    async (plugin: PluginInfo) => {
      const update = updates.get(plugin.id);
      if (
        !isCurrent() ||
        !update ||
        !allowsPluginSource(plugin.id, update.source) ||
        !reserveUpdates([plugin.id], false)
      )
        return;
      try {
        const result = await runPluginInstall(
          () => installPlugin(update.source, { force: true }),
          t,
        );
        if (result === null) return;
        await activateUpdate(plugin, result, t);
        message.success(t("pluginManager.updateSuccess"));
      } catch (err) {
        message.error(
          pluginErrorMessage(err, t("pluginManager.updateFailed"), t),
        );
      } finally {
        try {
          refreshReaders();
        } finally {
          releaseUpdates();
        }
      }
    },
    [isCurrent, message, t, updates],
  );

  const updateAll = useCallback(async () => {
    if (!isCurrent() || !reserveUpdates([...updates.keys()], true)) return;
    const completedIds = new Set<string>();
    const failedPluginNames: string[] = [];
    let cancelled = false;
    try {
      for (const plugin of plugins ?? []) {
        const update = updates.get(plugin.id);
        if (!update) continue;
        if (
          !allowsPluginSource(plugin.id, update.source) ||
          upgrading(plugin.id)
        ) {
          failedPluginNames.push(plugin.name);
          continue;
        }
        useOperations.setState({ updatingId: plugin.id });
        try {
          const result = await runPluginInstall(
            () => installPlugin(update.source, { force: true }),
            t,
          );
          if (result === null) {
            cancelled = true;
            break;
          }
          await activateUpdate(plugin, result, t);
          completedIds.add(plugin.id);
          setUpdates((current) => {
            const next = new Map(current);
            next.delete(plugin.id);
            return next;
          });
        } catch (error) {
          failedPluginNames.push(
            error instanceof Error && error.message
              ? `${plugin.name}: ${pluginErrorMessage(error, "", t)}`
              : plugin.name,
          );
        }
      }
      if (cancelled) return;
      if (failedPluginNames.length === 0) {
        message.success(t("pluginManager.updateAllSuccess"));
      } else {
        message.error(
          t("pluginManager.updateAllResult", {
            succeeded: completedIds.size,
            failed: failedPluginNames.length,
            names: failedPluginNames.join(", "),
          }),
        );
      }
    } finally {
      if (completedIds.size > 0) {
        setUpdates((current) => {
          const next = new Map(current);
          for (const id of completedIds) next.delete(id);
          return next;
        });
      }
      try {
        refreshReaders();
      } finally {
        releaseUpdates();
      }
    }
  }, [isCurrent, message, plugins, t, updates]);

  const changeActivation = useCallback(
    async (plugin: PluginInfo, action: "enable" | "repair" | "disable") => {
      if (!isCurrent() || enablingId !== null || !reserveCatalog(plugin.id))
        return;
      setEnablingId(plugin.id);
      const failureKey = `pluginManager.${action}Failed`;
      try {
        if (action === "repair") {
          const result = await runPluginInstall(
            () => repairPluginDependencies(plugin.id),
            t,
          );
          if (result === null) return;
          const active =
            "status" in result
              ? result.enabled && result.status === "active"
              : result.loaded;
          if (!active)
            throw new Error(
              ("diagnostics" in result && result.diagnostics.join("\n")) ||
                t(failureKey),
            );
        } else {
          const result = await setPluginEnabled(plugin.id, action === "enable");
          if (action === "enable") {
            if (
              !result.loaded ||
              !result.enabled ||
              (result.status && result.status !== "active")
            )
              throw new Error(t(failureKey));
          } else {
            if (
              result.enabled ||
              result.loaded ||
              result.needs_restart ||
              result.clean === false
            )
              throw new Error(result.errors?.join("\n") || t(failureKey));
          }
        }
        if (action === "disable") unloadPluginRuntime(plugin.id);
        else if (action === "enable")
          await ensureInstalledPluginRuntime(plugin);
        else await reloadInstalledPluginRuntime(plugin);
        message.success(
          t(
            action === "disable"
              ? "pluginManager.disableSuccess"
              : "pluginManager.enableSuccess",
          ),
        );
      } catch (err) {
        message.error(pluginErrorMessage(err, t(failureKey), t));
      } finally {
        try {
          await refreshHarnessCatalog().catch(() => {});
          refreshReaders();
        } finally {
          releaseCatalog(plugin.id);
          setEnablingId(null);
        }
      }
    },
    [isCurrent, enablingId, message, t],
  );
  const enableOne = (plugin: PluginInfo) => changeActivation(plugin, "enable");
  const repairOne = (plugin: PluginInfo) => changeActivation(plugin, "repair");
  const disableOne = (plugin: PluginInfo) => {
    if (plugin.id !== MCP_ID) return changeActivation(plugin, "disable");
    if (!isCurrent() || !canUninstall(plugin.id)) return;
    const revision = revisions.get(plugin.id);
    Modal.confirm({
      title: t("mcp.plugin.disable"),
      content: t("mcp.plugin.disableImpact"),
      okText: t("mcp.plugin.disable"),
      cancelText: t("common.cancel"),
      autoFocusButton: "cancel",
      onOk: () => {
        if (revisions.get(plugin.id) === revision)
          return changeActivation(plugin, "disable");
      },
    });
  };

  const handleUninstall = useCallback(
    (plugin: PluginInfo) => {
      if (!isCurrent() || !canUninstall(plugin.id)) return;
      const revision = revisions.get(plugin.id);
      const duplicate = plugins?.some(
        (item) => item.id !== plugin.id && item.name === plugin.name,
      );
      Modal.confirm({
        title: t("pluginManager.confirmTitle"),
        content: t("pluginManager.uninstallConfirm", {
          name: duplicate ? `${plugin.name} (${plugin.id})` : plugin.name,
        }),
        okType: "danger",
        okText: t(
          plugin.plugin_type === "app"
            ? "confirmation.uninstallApp"
            : "confirmation.uninstallPlugin",
        ),
        autoFocusButton: "cancel",
        cancelText: t("common.cancel"),
        onOk: async () => {
          if (
            !isCurrent() ||
            !canUninstall(plugin.id) ||
            revisions.get(plugin.id) !== revision
          )
            return;
          invalidate(plugin.id);
          useOperations.setState({ uninstallingId: plugin.id });
          try {
            await uninstallPlugin(plugin.id);
            if (plugin.plugin_type === "app") {
              removePluginAppState(plugin.id);
            } else {
              unloadPluginRuntime(plugin.id);
            }
            message.success(t("pluginManager.uninstallSuccess"));
            refreshReaders();
          } catch (err) {
            message.error(
              pluginErrorMessage(err, t("pluginManager.uninstallFailed"), t),
            );
          } finally {
            useOperations.setState({ uninstallingId: null });
          }
        },
      });
    },
    [isCurrent, message, plugins, t],
  );

  return {
    plugins,
    loadError: Boolean(loadError),
    updateWarning,
    loading,
    refresh,
    refreshUpdates,
    uninstallingId,
    reserved: new Set([...reserved, ...catalog, ...upgrades.values()]),
    handleUninstall,
    enablingId,
    enableOne,
    repairOne,
    disableOne,
    updates,
    updatesLoading:
      updatesLoading || Boolean(plugins?.length && checkedPlugins !== plugins),
    updatingId,
    updatingAll,
    updateOne,
    updateAll,
  };
}
