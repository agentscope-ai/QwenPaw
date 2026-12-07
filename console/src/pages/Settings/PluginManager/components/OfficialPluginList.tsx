import { useMemo, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Button, Input, Select, Spin, Tag, Typography } from "antd";
import { Check, Download, Package, RefreshCw, Trash2 } from "lucide-react";
import { useIsMobile } from "@/hooks/useIsMobile";
import type {
  InstallPluginResult,
  OfficialPluginCatalogEntry,
  PluginInfo,
} from "@/api/modules/plugin";
import { useOfficialPlugins } from "../hooks/useOfficialPlugins";
import {
  getOfficialPluginVersions,
  groupOfficialPlugins,
  type OfficialPluginGroup,
  type OfficialPluginSelection,
  resolveOfficialPluginSelection,
} from "../officialPluginVersions";
import { PluginViewToggle, type PluginViewMode } from "./PluginViewToggle";
import styles from "./OfficialPluginList.module.less";
import cardStyles from "./MarketPluginList.module.less";
import toolbarStyles from "./PluginListToolbar.module.less";

const { Text } = Typography;

function pickLocalizedDescription(
  entry: OfficialPluginCatalogEntry,
  language: string,
): string {
  const i18nMap = entry.description_i18n;
  if (!i18nMap || Object.keys(i18nMap).length === 0) {
    return entry.description || "";
  }

  if (i18nMap[language]) return i18nMap[language];

  const prefix = language.split("-")[0].toLowerCase();
  for (const key of Object.keys(i18nMap)) {
    if (key.toLowerCase().startsWith(prefix)) return i18nMap[key];
  }

  return entry.description || "";
}

function kindLabelKey(kind: string): string {
  return `pluginManager.kind${kind.charAt(0).toUpperCase()}${kind
    .slice(1)
    .toLowerCase()}`;
}

interface OfficialPluginListProps {
  initialSearch?: string;
  onInstalled: (result: InstallPluginResult) => void | Promise<void>;
  installedPlugins?: PluginInfo[];
  uninstallingId?: string | null;
  onUninstall?: (plugin: PluginInfo) => void;
}

export function OfficialPluginList({
  initialSearch = "",
  onInstalled,
  installedPlugins = [],
  uninstallingId = null,
  onUninstall,
}: OfficialPluginListProps) {
  const { t, i18n } = useTranslation();
  const [nameFilter, setNameFilter] = useState(initialSearch);
  const [searchParams, setSearchParams] = useSearchParams();
  const { state } = useLocation();
  const kindFilter = searchParams.get("category")?.trim().toLowerCase();
  const setKindFilter = (kind?: string) => {
    const next = new URLSearchParams(searchParams);
    if (kind) next.set("category", kind);
    else next.delete("category");
    setSearchParams(next, { replace: true, state });
  };
  const [viewMode, setViewMode] = useState<PluginViewMode>("card");
  const [selectedVersions, setSelectedVersions] = useState<
    Record<string, string>
  >({});
  const isMobile = useIsMobile();

  const {
    loading,
    catalogError,
    plugins,
    installingId,
    loadCatalog,
    handleInstall,
  } = useOfficialPlugins({ onInstalled });

  const pluginGroups = useMemo(() => groupOfficialPlugins(plugins), [plugins]);

  const selectedPlugins = useMemo(
    () =>
      pluginGroups.map((group) => {
        const selection = resolveOfficialPluginSelection(
          group,
          selectedVersions[group.key],
        );
        return { group, selection, entry: selection.displayEntry };
      }),
    [pluginGroups, selectedVersions],
  );

  const filteredPlugins = useMemo(() => {
    const keyword = nameFilter.trim().toLocaleLowerCase();
    return selectedPlugins.filter(({ entry }) => {
      const matchesName =
        !keyword ||
        entry.name.toLocaleLowerCase().includes(keyword) ||
        entry.plugin_id.toLocaleLowerCase().includes(keyword);
      const matchesKind =
        !kindFilter || entry.kind?.toLowerCase() === kindFilter;
      return matchesName && matchesKind;
    });
  }, [kindFilter, nameFilter, selectedPlugins]);

  const kindOptions = useMemo(() => {
    const kinds = new Map<string, string>();
    for (const { defaultVersion } of pluginGroups) {
      if (defaultVersion.kind) {
        kinds.set(defaultVersion.kind.toLowerCase(), defaultVersion.kind);
      }
    }
    if (kindFilter && !kinds.has(kindFilter)) kinds.set(kindFilter, kindFilter);
    return [...kinds.values()];
  }, [pluginGroups, kindFilter]);

  const renderKindTag = (entry: OfficialPluginCatalogEntry) =>
    entry.kind ? (
      <Tag
        color={entry.kind.toLowerCase() === "bundle" ? "purple" : "blue"}
        style={{ margin: 0, fontSize: 11 }}
      >
        {t(kindLabelKey(entry.kind), { defaultValue: entry.kind })}
      </Tag>
    ) : null;

  const renderStatusTag = (selection: OfficialPluginSelection) => {
    if (selection.installedVersion) {
      return (
        <Tag color="success" style={{ margin: 0, fontSize: 11 }}>
          {t("pluginManager.catalogInstalled")}
        </Tag>
      );
    }
    return null;
  };

  const requestInstall = (selection: OfficialPluginSelection) => {
    const entry = selection.catalogEntry;
    if (!entry) return;
    void handleInstall(entry);
  };

  const renderInstallButton = (selection: OfficialPluginSelection) => {
    const { catalogEntry } = selection;
    if (selection.action === "current" || !catalogEntry) return null;

    return (
      <Button
        type="primary"
        icon={<Download size={14} />}
        loading={installingId === catalogEntry.id}
        disabled={
          (installingId !== null && installingId !== catalogEntry.id) ||
          (catalogEntry.kind === "channel" && uninstallingId !== null)
        }
        onClick={() => requestInstall(selection)}
      >
        {t(
          selection.action === "update"
            ? "pluginManager.update"
            : "pluginManager.catalogInstall",
        )}
      </Button>
    );
  };

  const renderUninstallButton = (selection: OfficialPluginSelection) => {
    if (selection.displayEntry.kind !== "channel" || !onUninstall) return null;
    const plugin = installedPlugins.find(
      (item) => item.id === selection.displayEntry.plugin_id,
    );
    if (!plugin) return null;

    return (
      <Button
        danger
        icon={<Trash2 size={14} />}
        loading={uninstallingId === plugin.id}
        disabled={installingId !== null || uninstallingId !== null}
        onClick={() => onUninstall(plugin)}
      >
        {t("pluginManager.uninstall")}
      </Button>
    );
  };

  const renderVersionSelect = (
    group: OfficialPluginGroup,
    selection: OfficialPluginSelection,
  ) => {
    const versions = getOfficialPluginVersions(group);
    if (selection.action === "update") return null;

    return (
      <Select
        className={styles.versionSelect}
        aria-label={t("pluginManager.catalogVersion")}
        menuItemSelectedIcon={<Check size={14} />}
        value={selection.selectedVersion}
        onChange={(version) =>
          setSelectedVersions((current) => ({
            ...current,
            [group.key]: version,
          }))
        }
        options={versions.map((version) => ({
          value: version,
          label: `v${version}`,
        }))}
      />
    );
  };

  const renderMetadata = (selection: OfficialPluginSelection) => (
    <>
      v{selection.selectedVersion}
      {selection.catalogEntry?.size ? ` · ${selection.catalogEntry.size}` : ""}
      {selection.displayEntry.author
        ? ` · ${selection.displayEntry.author}`
        : ""}
    </>
  );

  return (
    <div className={styles.catalogSection}>
      <div className={toolbarStyles.filterRow}>
        <button
          type="button"
          className={`${toolbarStyles.filterTag} ${
            !kindFilter ? toolbarStyles.filterTagActive : ""
          }`}
          aria-pressed={!kindFilter}
          onClick={() => setKindFilter(undefined)}
        >
          {t("pluginManager.marketAll")}
        </button>
        {kindOptions.map((kind) => {
          const normalizedKind = kind.toLowerCase();
          return (
            <button
              type="button"
              key={kind}
              className={`${toolbarStyles.filterTag} ${
                kindFilter === normalizedKind
                  ? toolbarStyles.filterTagActive
                  : ""
              }`}
              aria-pressed={kindFilter === normalizedKind}
              onClick={() => setKindFilter(normalizedKind)}
            >
              {t(kindLabelKey(kind), { defaultValue: kind })}
            </button>
          );
        })}
      </div>

      <div className={toolbarStyles.controlRow}>
        <Input
          className={toolbarStyles.search}
          placeholder={t("pluginManager.filterByName")}
          allowClear
          value={nameFilter}
          onChange={(event) => setNameFilter(event.target.value)}
        />
        <div className={toolbarStyles.controlActions}>
          <Button
            type="default"
            className={toolbarStyles.iconButton}
            icon={<RefreshCw size={14} />}
            onClick={() => void loadCatalog()}
            disabled={loading}
            aria-label={t("pluginManager.catalogRefresh")}
            title={t("pluginManager.catalogRefresh")}
          />
          {!isMobile && (
            <PluginViewToggle value={viewMode} onChange={setViewMode} />
          )}
        </div>
      </div>

      {catalogError && (
        <Alert
          type="warning"
          showIcon
          message={catalogError}
          style={{ marginBottom: 12 }}
        />
      )}

      <Spin spinning={loading}>
        {!loading && filteredPlugins.length === 0 && !catalogError && (
          <Text type="secondary">
            {t(
              kindFilter === "harness"
                ? "harnessSettings.catalogEmpty"
                : kindFilter || nameFilter.trim()
                ? "pluginManager.noMatchingPlugins"
                : "pluginManager.catalogEmpty",
            )}
          </Text>
        )}
        {isMobile || viewMode === "card" ? (
          <div className={cardStyles.cardGrid}>
            {filteredPlugins.map(({ group, selection, entry }) => (
              <article
                className={cardStyles.pluginCard}
                key={group.key}
                aria-label={entry.name}
              >
                <div className={cardStyles.cardTopRow}>
                  <div className={cardStyles.cardIcon}>
                    <Package size={18} />
                  </div>
                  {renderStatusTag(selection)}
                </div>
                <div className={cardStyles.cardTitleRow}>
                  <Text
                    strong
                    ellipsis={{ tooltip: entry.name }}
                    className={cardStyles.cardTitle}
                  >
                    {entry.name}
                  </Text>
                  {renderKindTag(entry)}
                </div>
                <div className={cardStyles.cardDescription}>
                  {pickLocalizedDescription(entry, i18n.language) ||
                    t("market.noDescription")}
                </div>
                <div className={cardStyles.cardFooter}>
                  <span className={cardStyles.cardMetadata}>
                    {renderMetadata(selection)}
                  </span>
                </div>
                <div className={cardStyles.cardActions}>
                  {renderVersionSelect(group, selection)}
                  {renderInstallButton(selection)}
                  {renderUninstallButton(selection)}
                </div>
              </article>
            ))}
          </div>
        ) : (
          <div className={styles.catalogList}>
            {filteredPlugins.map(({ group, selection, entry }) => (
              <div className={styles.catalogRow} key={group.key}>
                <div className={styles.catalogIcon}>
                  <Package size={18} />
                </div>
                <div className={styles.catalogInfo}>
                  <div className={styles.catalogNameRow}>
                    <Text strong>{entry.name}</Text>
                    {renderKindTag(entry)}
                    {renderStatusTag(selection)}
                  </div>
                  {(entry.description || entry.description_i18n) && (
                    <div className={styles.catalogDescription}>
                      {pickLocalizedDescription(entry, i18n.language)}
                    </div>
                  )}
                  <div className={styles.catalogMeta}>
                    {renderMetadata(selection)}
                  </div>
                </div>
                <div className={styles.catalogActions}>
                  {renderVersionSelect(group, selection)}
                  {renderInstallButton(selection)}
                  {renderUninstallButton(selection)}
                </div>
              </div>
            ))}
          </div>
        )}
      </Spin>
    </div>
  );
}
