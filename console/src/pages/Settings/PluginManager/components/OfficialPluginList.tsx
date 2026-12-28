import { useCatalogBusy } from "../pluginOperations";
import { SearchField } from "@/components/interaction/SearchField";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import { ExtensionControls } from "@/pages/Market/components/ExtensionToolbar";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import { Alert, Button, Dropdown, Select, Spin, Tag, Typography } from "antd";
import {
  Check,
  Download,
  Ellipsis,
  Package,
  RefreshCw,
  Trash2,
} from "lucide-react";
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
  installedReady?: boolean;
  installedPlugins?: PluginInfo[];
  reserved?: ReadonlySet<string>;
  uninstallingId?: string | null;
  onUninstall?: (plugin: PluginInfo) => void;
}

export function OfficialPluginList({
  initialSearch = "",
  onInstalled,
  installedReady = true,
  installedPlugins = [],
  reserved,
  uninstallingId = null,
  onUninstall,
}: OfficialPluginListProps) {
  const { t, i18n } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const kindFilter = searchParams.get("category")?.toLowerCase();
  const [nameFilter, setNameFilter] = useState(initialSearch);
  const [viewMode, setViewMode] = useState<PluginViewMode>("card");
  const [selectedVersions, setSelectedVersions] = useState<
    Record<string, string>
  >({});
  const isMobile = useIsMobile();
  const busy = useCatalogBusy();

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

  const kindOptions = useMemo(
    () => [
      ...new Set(
        pluginGroups.map((group) => group.defaultVersion.kind).filter(Boolean),
      ),
    ],
    [pluginGroups],
  );

  const setKindFilter = (kind?: string) => {
    const next = new URLSearchParams(searchParams);
    if (kind) next.set("category", kind);
    else next.delete("category");
    setSearchParams(next, { replace: true });
  };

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
    if (!entry || !installedReady) return;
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
          !installedReady ||
          busy(catalogEntry.plugin_id || catalogEntry.id) ||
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
      <Dropdown
        trigger={["click"]}
        autoFocus
        menu={{
          items: [
            {
              key: "remove",
              label: t("pluginManager.uninstall"),
              icon: <Trash2 size={14} />,
              danger: true,
            },
          ],
          onClick: () => onUninstall(plugin),
        }}
      >
        <Button
          type="text"
          icon={<Ellipsis size={16} />}
          aria-label={t("models.moreActions") + " · " + plugin.name}
          loading={uninstallingId === plugin.id}
          disabled={
            !installedReady ||
            reserved?.has(plugin.id) ||
            installingId !== null ||
            uninstallingId !== null
          }
        />
      </Dropdown>
    );
  };

  const renderVersionSelect = (
    group: OfficialPluginGroup,
    selection: OfficialPluginSelection,
  ) => {
    const versions = getOfficialPluginVersions(group);
    if (selection.action === "update" || versions.length < 2)
      return (
        <span style={{ color: "var(--app-text-secondary)", fontSize: 12 }}>
          v{selection.selectedVersion}
        </span>
      );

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

  const renderMetadata = (selection: OfficialPluginSelection) =>
    [selection.catalogEntry?.size, selection.displayEntry.author]
      .filter(Boolean)
      .join(" · ");
  return (
    <div className={styles.catalogSection}>
      {pluginGroups.some((group) => group.defaultVersion.kind) || kindFilter ? (
        <div className={toolbarStyles.filterRow}>
          <button
            type="button"
            aria-pressed={!kindFilter}
            className={`${toolbarStyles.filterTag} ${
              !kindFilter ? toolbarStyles.filterTagActive : ""
            }`}
            onClick={() => setKindFilter()}
          >
            {t("pluginManager.marketAll")}
          </button>
          {kindOptions.map((kind) => {
            const normalizedKind = kind.toLowerCase();
            return (
              <button
                type="button"
                key={kind}
                aria-pressed={kindFilter === normalizedKind}
                className={`${toolbarStyles.filterTag} ${
                  kindFilter === normalizedKind
                    ? toolbarStyles.filterTagActive
                    : ""
                }`}
                onClick={() => setKindFilter(normalizedKind)}
              >
                {t(kindLabelKey(kind), { defaultValue: kind })}
              </button>
            );
          })}
        </div>
      ) : null}

      <ExtensionControls panel="official">
        <div className={toolbarStyles.controlRow}>
          <SearchField
            mode="instant"
            className={toolbarStyles.search}
            placeholder={t("pluginManager.filterByName")}
            value={nameFilter}
            onChange={setNameFilter}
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
      </ExtensionControls>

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
          <Text type="secondary">{t("pluginManager.catalogEmpty")}</Text>
        )}
        {isMobile || viewMode === "card" ? (
          <div className={`${cardStyles.cardGrid} ${layout.matrix}`}>
            {filteredPlugins.map(({ group, selection, entry }) => (
              <article
                className={`${cardStyles.pluginCard} ${layout.tile} ${layout.plug}`}
                key={group.key}
                aria-label={entry.name}
              >
                <div className={`${cardStyles.cardTopRow} ${layout.head}`}>
                  <div className={`${cardStyles.cardIcon} ${layout.iconBox}`}>
                    <Package size={18} />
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
                  {renderStatusTag(selection)}
                </div>
                <div
                  className={`${cardStyles.cardDescription} ${layout.brief}`}
                >
                  {pickLocalizedDescription(entry, i18n.language) ||
                    t("market.noDescription")}
                </div>
                <div className={`${cardStyles.cardFooter} ${layout.info}`}>
                  <span className={cardStyles.cardMetadata}>
                    {renderMetadata(selection)}
                  </span>
                </div>
                <div className={`${cardStyles.cardActions} ${layout.foot}`}>
                  {renderVersionSelect(group, selection)}
                  {renderInstallButton(selection)}
                  {renderUninstallButton(selection)}
                </div>
              </article>
            ))}
          </div>
        ) : (
          <div className={`${styles.catalogList} ${layout.catalogRows}`}>
            {filteredPlugins.map(({ group, selection, entry }) => (
              <div
                className={`${styles.catalogRow} ${layout.catalogLine}`}
                key={group.key}
              >
                <div className={`${styles.catalogIcon} ${layout.lineLogo}`}>
                  <Package size={18} />
                </div>
                <div className={`${styles.catalogInfo} ${layout.lineBody}`}>
                  <div
                    className={`${styles.catalogNameRow} ${layout.lineName}`}
                  >
                    <Text strong>{entry.name}</Text>
                    {renderKindTag(entry)}
                    {renderStatusTag(selection)}
                  </div>
                  {(entry.description || entry.description_i18n) && (
                    <div
                      className={`${styles.catalogDescription} ${layout.lineDesc}`}
                    >
                      {pickLocalizedDescription(entry, i18n.language)}
                    </div>
                  )}
                  <div className={`${styles.catalogMeta} ${layout.lineMeta}`}>
                    {renderMetadata(selection)}
                  </div>
                </div>
                <div className={`${styles.catalogActions} ${layout.endSlot}`}>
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
