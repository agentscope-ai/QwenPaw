import { getPluginReturn, usePluginReturn } from "../pluginReturn";
import { SearchField } from "@/components/interaction/SearchField";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import { ExtensionControls } from "@/pages/Market/components/ExtensionToolbar";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Modal,
  Select,
  Switch,
  Button,
  Empty,
  Spin,
  Table,
  Typography,
} from "antd";
import { Package, RefreshCw, CloudDownload } from "lucide-react";
import { useIsMobile } from "@/hooks/useIsMobile";
import { PluginMore } from "./PluginMore";
import type { PluginInfo, PluginUpdateInfo } from "@/api/modules/plugin";
import { usePluginColumns } from "../hooks/usePluginColumns";

import { PluginStatusTag } from "./PluginStatusTag";
import { PluginViewToggle, type PluginViewMode } from "./PluginViewToggle";
import cardStyles from "./MarketPluginList.module.less";

import toolbarStyles from "./PluginListToolbar.module.less";
import pageStyles from "../index.module.less";

const { Text } = Typography;

interface InstalledPluginListProps {
  loadError?: boolean;
  updateWarning?: string;
  getSettingsAction?: (plugin: PluginInfo) => (() => void) | null;
  plugins?: PluginInfo[];
  originKey?: string;
  restoreKey?: string;
  initialSearch?: string;
  enablingId: string | null;
  onEnable: (plugin: PluginInfo) => void;
  onRepair: (plugin: PluginInfo) => void;
  onDisable: (plugin: PluginInfo) => void;
  loading: boolean;
  reserved?: ReadonlySet<string>;
  uninstallingId: string | null;
  onRefresh: () => void;
  onUninstall: (plugin: PluginInfo) => void;
  updates: ReadonlyMap<string, PluginUpdateInfo>;
  updatesLoading: boolean;
  updatingId: string | null;
  updatingAll: boolean;
  onUpdate: (plugin: PluginInfo) => void;
  onUpdateAll: () => void;
}

export function InstalledPluginList({
  plugins = [],
  loadError,
  updateWarning,
  getSettingsAction,
  originKey,
  restoreKey,
  initialSearch = "",
  enablingId,
  onEnable,
  onRepair,
  onDisable,
  loading,
  reserved,
  uninstallingId,
  onRefresh,
  onUninstall,
  updates,
  updatesLoading,
  updatingId,
  updatingAll,
  onUpdate,
  onUpdateAll,
}: InstalledPluginListProps) {
  const { t } = useTranslation();
  const refreshFocus = useRef<HTMLButtonElement>(null);
  const retry = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const button = retry.current;
    const fallback = refreshFocus.current;
    return () => {
      if (button && document.activeElement === button) {
        requestAnimationFrame(() => {
          if (!button.isConnected && document.activeElement === document.body)
            fallback?.focus({ preventScroll: true });
        });
      }
    };
  }, [loadError, updateWarning]);
  const [snapshot] = useState(() => getPluginReturn(originKey, restoreKey));
  const { root, remember } = usePluginReturn(
    snapshot,
    !loading && (snapshot?.filter !== "updates" || !updatesLoading),
    refreshFocus,
  );
  const [search, setSearch] = useState(snapshot?.search ?? initialSearch);
  const [viewMode, setViewMode] = useState<PluginViewMode>(
    snapshot?.viewMode ?? "card",
  );
  const isMobile = useIsMobile();
  const [filter, setFilter] = useState(snapshot?.filter ?? "all");

  const [confirmAll, setConfirmAll] = useState(false);
  const needsAttention = (plugin: PluginInfo) =>
    plugin.status === "failed" || plugin.enabled !== plugin.loaded;
  const activationLocked = (id: string) =>
    loading ||
    loadError ||
    enablingId !== null ||
    reserved?.has(id) ||
    uninstallingId === id;
  const renderActivation = (plugin: PluginInfo) =>
    needsAttention(plugin) ? (
      <Button
        size="small"
        loading={enablingId === plugin.id}
        disabled={activationLocked(plugin.id)}
        onClick={() =>
          plugin.status === "failed" ? onRepair(plugin) : onEnable(plugin)
        }
      >
        {t(
          plugin.status === "failed"
            ? "pluginManager.repair"
            : plugin.enabled && !plugin.loaded
            ? "pluginManager.loadNow"
            : "common.enable",
        )}
      </Button>
    ) : (
      <Switch
        className={pageStyles.activation}
        checked={plugin.enabled}
        aria-label={plugin.name}
        loading={enablingId === plugin.id}
        disabled={activationLocked(plugin.id)}
        onChange={(next) => (next ? onEnable(plugin) : onDisable(plugin))}
      />
    );
  const filteredPlugins = useMemo(() => {
    const keyword = search.trim().toLocaleLowerCase();
    return plugins
      .filter((plugin) =>
        filter === "failed"
          ? plugin.status === "failed"
          : filter === "updates"
          ? updates.has(plugin.id)
          : true,
      )
      .filter(
        (plugin) =>
          !keyword ||
          plugin.name.toLocaleLowerCase().includes(keyword) ||
          plugin.id.toLocaleLowerCase().includes(keyword),
      );
  }, [plugins, search, filter, updates]);

  const renderUpdateAction = (plugin: PluginInfo) => {
    const update = updates.get(plugin.id);
    if (!update) return null;
    return (
      <Button
        size="small"
        className={pageStyles.lightAction}
        loading={updatingId === plugin.id}
        disabled={
          loading ||
          loadError ||
          reserved?.has(plugin.id) ||
          uninstallingId === plugin.id ||
          updatingAll ||
          (updatingId !== null && updatingId !== plugin.id)
        }
        onClick={() => onUpdate(plugin)}
      >
        {t("pluginManager.update")}
      </Button>
    );
  };

  const renderVersion = (plugin: PluginInfo) => (
    <>
      v{plugin.version}
      {updates.has(plugin.id) && (
        <strong className={pageStyles.upgrade}>
          {" → v"}
          {updates.get(plugin.id)?.version}
        </strong>
      )}
    </>
  );
  const duplicates = useMemo(() => {
    const names = new Set<string>();
    const repeated = new Set<string>();
    for (const { name } of plugins) {
      if (names.has(name)) repeated.add(name);
      names.add(name);
    }
    return repeated;
  }, [plugins]);
  const renderMore = (plugin: PluginInfo) => {
    const configure = getSettingsAction?.(plugin);
    return (
      <PluginMore
        plugin={plugin}
        updatePending={loading || loadError || reserved?.has(plugin.id)}
        onConfigure={
          configure
            ? () => {
                if (originKey)
                  remember(originKey, {
                    id: plugin.id,
                    search,
                    filter,
                    viewMode,
                  });
                configure();
              }
            : null
        }
        uninstallingId={uninstallingId}
        onUninstall={onUninstall}
      />
    );
  };
  const columns = usePluginColumns({
    isDuplicate: (x) => duplicates.has(x.name),
    renderMeta: (x) => (updates.has(x.id) ? renderVersion(x) : null),
    renderActivation: (x) => (
      <>
        <span
          title={
            updates.has(x.id)
              ? x.version + " → " + updates.get(x.id)?.version
              : undefined
          }
        >
          {renderUpdateAction(x)}
        </span>
        {needsAttention(x) && renderActivation(x)}
        {renderMore(x)}
        {!needsAttention(x) && renderActivation(x)}
      </>
    ),
  });
  const failed = plugins.filter((item) => item.status === "failed").length;
  const filters = [
    ["all", t("common.all"), plugins.length],
    ["updates", t("pluginManager.catalogUpgrade"), updates.size],
    ["failed", t("pluginManager.statusError"), failed],
  ] as const;

  return (
    <div ref={root}>
      <ExtensionControls panel="installed">
        <div className={pageStyles.toolbar}>
          <SearchField
            mode="instant"
            className={pageStyles.query}
            placeholder={t("pluginManager.filterByName")}
            value={search}
            onChange={setSearch}
          />
          <div className={pageStyles.controlGroup}>
            <Select
              aria-label={t("skillPool.status")}
              value={filter}
              className={pageStyles.statusFilter}
              popupMatchSelectWidth={false}
              onChange={setFilter}
              options={filters.map(([key, label, count]) => ({
                value: key,
                label: key === "all" ? label : label + " " + count,
              }))}
            />
            {updates.size > 0 && (
              <Button
                className={pageStyles.lightAction}
                icon={<CloudDownload size={15} />}
                loading={updatingAll}
                disabled={
                  loading ||
                  loadError ||
                  [...updates.keys()].some((id) => reserved?.has(id)) ||
                  updatesLoading ||
                  updatingId !== null ||
                  (!!uninstallingId && updates.has(uninstallingId))
                }
                onClick={() => setConfirmAll(true)}
              >
                {t("pluginManager.updateAll")} <span>{updates.size}</span>
              </Button>
            )}
            <Button
              type="default"
              className={toolbarStyles.iconButton}
              icon={<RefreshCw size={14} />}
              ref={refreshFocus}
              onClick={onRefresh}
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
      <Modal
        open={confirmAll}
        title={t("pluginManager.updateAll")}
        onCancel={() => setConfirmAll(false)}
        okText={t("common.confirm")}
        cancelText={t("common.cancel")}
        okButtonProps={{
          disabled:
            loading ||
            loadError ||
            !updates.size ||
            updatingAll ||
            updatesLoading ||
            updatingId !== null,
        }}
        onOk={() => {
          setConfirmAll(false);
          onUpdateAll();
        }}
      >
        <p>{t("pluginManager.updateScope", { count: updates.size })}</p>
        <ul className={pageStyles.targets}>
          {plugins
            .filter((x) => updates.has(x.id))
            .map((x) => (
              <li key={x.id}>
                {x.name} {duplicates.has(x.name) ? x.id : ""} ·{" "}
                {renderVersion(x)}
              </li>
            ))}
        </ul>
      </Modal>
      {(loadError || updateWarning) && (
        <Alert
          type={loadError ? "error" : "warning"}
          showIcon
          message={t(loadError ? "pluginManager.loadFailed" : updateWarning!)}
          action={
            <Button
              ref={retry}
              aria-disabled={loading || (!loadError && updatesLoading)}
              onClick={() => {
                if (!loading && (loadError || !updatesLoading)) onRefresh();
              }}
            >
              {t("common.retry")}
            </Button>
          }
        />
      )}
      {updatesLoading && (
        <div role="status" className={pageStyles.updateProgress}>
          <Spin size="small" /> {t("pluginManager.checkingUpdates")}
        </div>
      )}

      <Spin spinning={loading}>
        {loadError && !plugins.length ? null : !loading &&
          filteredPlugins.length === 0 ? (
          <Empty
            image={<Package size={48} strokeWidth={1} />}
            description={
              plugins.length === 0
                ? t("pluginManager.noPlugins")
                : t("pluginManager.noMatchingPlugins")
            }
            style={{ marginTop: 24 }}
          >
            {(search || filter !== "all") && (
              <Button
                data-plugin-clear
                onClick={() => {
                  setSearch("");
                  setFilter("all");
                }}
              >
                {t("common.clear")}
              </Button>
            )}
          </Empty>
        ) : isMobile || viewMode === "card" ? (
          <div className={`${cardStyles.cardGrid} ${layout.matrix}`}>
            {filteredPlugins.map((plugin) => (
              <article
                className={`${pageStyles.installedCard} ${layout.tile} ${layout.installed}`}
                data-failed={plugin.status === "failed"}
                key={plugin.id}
                aria-label={plugin.name}
              >
                <div className={`${pageStyles.cardHead} ${layout.head}`}>
                  <span className={`${pageStyles.mark} ${layout.iconBox}`}>
                    <Package size={19} />
                  </span>
                  <div className={pageStyles.identity}>
                    <Text strong>{plugin.name}</Text>
                    {duplicates.has(plugin.name) && <span>{plugin.id}</span>}
                  </div>
                  {renderMore(plugin)}
                  {!needsAttention(plugin) && renderActivation(plugin)}
                </div>
                <div className={`${pageStyles.description} ${layout.brief}`}>
                  {plugin.description || t("market.noDescription")}
                </div>
                {(needsAttention(plugin) || updates.has(plugin.id)) && (
                  <div className={`${pageStyles.actions} ${layout.foot}`}>
                    {needsAttention(plugin) ? (
                      <PluginStatusTag plugin={plugin} />
                    ) : (
                      <span className={pageStyles.version}>
                        {renderVersion(plugin)}
                      </span>
                    )}
                    <span
                      className={`${pageStyles.controlEnd} ${layout.endSlot}`}
                    >
                      {renderUpdateAction(plugin)}
                      {needsAttention(plugin) && renderActivation(plugin)}
                    </span>
                  </div>
                )}
              </article>
            ))}
          </div>
        ) : (
          <Table
            dataSource={filteredPlugins}
            columns={columns}
            rowKey="id"
            pagination={false}
            className={`${pageStyles.table} ${layout.plugTable}`}
            showHeader
            tableLayout="fixed"
          />
        )}
      </Spin>
    </div>
  );
}
