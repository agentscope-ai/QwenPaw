import {
  allowsPluginSource,
  MCP_ID,
  reserveCatalog,
  releaseCatalog,
} from "../pluginOperations";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "@/hooks/useAppMessage";
import { pluginErrorMessage } from "@/utils/pluginError";
import { subscribeToPluginChanges } from "@/utils/pluginChangeEvents";
import {
  fetchPluginCatalog,
  installPlugin,
  type InstallPluginResult,
  type OfficialPluginCatalogEntry,
} from "@/api/modules/plugin";
import { runPluginInstall } from "../dependencyUpgrade";

interface UseOfficialPluginsOptions {
  onInstalled: (result: InstallPluginResult) => void | Promise<void>;
}

export function useOfficialPlugins({ onInstalled }: UseOfficialPluginsOptions) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [loading, setLoading] = useState(true);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [plugins, setPlugins] = useState<OfficialPluginCatalogEntry[]>([]);
  const [installingId, setInstallingId] = useState<string | null>(null);
  const requestId = useRef<symbol>();

  const loadCatalog = useCallback(async () => {
    const id = Symbol();
    requestId.current = id;
    setLoading(true);
    setCatalogError(null);
    try {
      const data = await fetchPluginCatalog();
      if (id !== requestId.current) return;
      setCatalogError(data.error || null);
      setPlugins(
        (data.plugins ?? []).filter((entry) =>
          allowsPluginSource(entry.plugin_id || entry.id, entry.install_url),
        ),
      );
    } catch (err) {
      if (id !== requestId.current) return;
      const msg =
        err instanceof Error
          ? err.message
          : t("pluginManager.catalogLoadFailed");
      setCatalogError(msg);
      setPlugins([]);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void loadCatalog();
    const unsubscribe = subscribeToPluginChanges(() => void loadCatalog());
    return () => {
      unsubscribe();
      requestId.current = undefined;
    };
  }, [loadCatalog]);

  const handleInstall = useCallback(
    async (entry: OfficialPluginCatalogEntry) => {
      const pluginId = entry.plugin_id || entry.id;
      if (
        !allowsPluginSource(pluginId, entry.install_url) ||
        !reserveCatalog(pluginId)
      )
        return;
      setInstallingId(entry.id);
      try {
        const result = await runPluginInstall(
          () =>
            installPlugin(entry.install_url, {
              force: entry.installed || entry.upgrade_available,
            }),
          t,
        );
        if (result === null) return;
        const notify = () =>
          message.success(
            `${t("pluginManager.installSuccess")}: ${result.name}`,
          );
        if (pluginId === MCP_ID) {
          if (
            result.id !== pluginId ||
            (!result.loaded && result.enabled !== false)
          ) {
            message.error(t("mcp.plugin.failed"));
            return;
          }
          try {
            await onInstalled(result);
          } catch {
            message.error(t("mcp.plugin.frontendRefreshFailed"));
            return;
          }
          notify();
        } else {
          notify();
          await onInstalled(result);
        }
      } catch (err) {
        message.error(
          pluginErrorMessage(err, t("pluginManager.installFailed"), t),
        );
      } finally {
        releaseCatalog(pluginId);
        setInstallingId(null);
      }
    },
    [message, onInstalled, t],
  );

  return {
    loading,
    catalogError,
    plugins,
    installingId,
    loadCatalog,
    handleInstall,
  };
}
