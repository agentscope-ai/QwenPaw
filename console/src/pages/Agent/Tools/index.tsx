import slot from "@/components/interaction/SwitchSlot.module.less";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import { CopyableValue } from "@/components/interaction/CopyableValue";
import { useIsMobile } from "@/hooks/useIsMobile";
import detailStyle from "@/components/interaction/RecordDetail.module.less";
import { CollectionToolbar } from "../CollectionToolbar";
import { useAgentStore } from "@/stores/agentStore";
import { useAutoSave } from "@/hooks/useAutoSave";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import {
  CircleAlert,
  ChevronRight,
  RefreshCw,
  TriangleAlert,
  Search,
  Wrench,
  X,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Alert, Button as ConfigButton, Spin, Tooltip } from "antd";
import { Switch, Button, Form } from "@agentscope-ai/design";
import api from "../../../api";
import { SlidersHorizontal as SettingOutlined } from "lucide-react";
import { ToolsBatchActions } from "./ToolsBatchActions";
import { useTools } from "./useTools";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import type { ToolInfo } from "../../../api/modules/tools";
import { CollectionPageShell } from "@/components/PageShell";
import { ConfigFields } from "@/components/ConfigFields";
import { WebSearchConfigModal } from "./WebSearchConfigModal";
import styles from "./index.module.less";
import { InteractiveCard } from "@/components/interaction/InteractiveCard";
import { TOOL_GROUPS, TOOL_PRESENTATION, toolGroup } from "./toolPresentation";

const BROWSER_TOOL_NAMES = new Set(["browser"]);
const WEBSEARCH_TOOL_NAMES = new Set(["web_search"]);

function browserModeLabel(experimental: boolean, t: TFunction): string {
  return experimental
    ? t("tools.browserUnifiedMode")
    : t("tools.browserLegacyMode");
}

function browserModeButtonLabel(experimental: boolean, t: TFunction): string {
  return experimental
    ? t("tools.browserUnifiedModeButton")
    : t("tools.browserLegacyModeButton");
}

function browserTrackLabel(tool: ToolInfo, t: TFunction): string {
  const effective = tool.config_values?.experimental_effective;
  const shown =
    effective === undefined
      ? tool.config_values?.experimental !== false
      : effective !== false;
  return shown
    ? t("tools.browserUnifiedDescription")
    : t("tools.browserLegacyDescription");
}

function browserRestartPending(tool: ToolInfo): boolean {
  const effective = tool.config_values?.experimental_effective;
  return (
    effective !== undefined &&
    (tool.config_values?.experimental !== false) !== (effective !== false)
  );
}

export function BrowserExperimentalToggle({
  toolName,
  experimental,
  disabled,
  onChange,
}: {
  toolName: string;
  experimental: boolean;
  disabled?: boolean;
  onChange: (experimental: boolean) => void;
}) {
  const { t } = useTranslation();

  if (!BROWSER_TOOL_NAMES.has(toolName)) return null;

  return (
    <div>
      <Button
        data-press
        className={styles.toggleButton}
        disabled={disabled}
        onClick={() => onChange(!experimental)}
        type="text"
        aria-pressed={experimental}
      >
        {browserModeButtonLabel(experimental, t)}
      </Button>
    </div>
  );
}

function ToolConfigAction({
  name,
  label,
  compact,
  disabled,
  onConfigure,
}: {
  name: string;
  label: string;
  compact: boolean;
  disabled: boolean;
  onConfigure: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const action = t("tools.configure");
  return (
    <Tooltip
      destroyOnHidden
      title={action}
      trigger={["hover", "focus"]}
      open={!compact && !disabled && open}
      onOpenChange={setOpen}
    >
      <ConfigButton
        data-settings-open={
          WEBSEARCH_TOOL_NAMES.has(name) ? "web-search" : undefined
        }
        data-press
        type="text"
        className={styles.configButton}
        aria-label={`${action} ${label}`}
        disabled={disabled}
        onKeyDown={(event) => {
          if (event.key === "Escape" && open && !compact) {
            event.preventDefault();
            event.stopPropagation();
            setOpen(false);
          }
        }}
        onClick={() => {
          setOpen(false);
          onConfigure();
        }}
      >
        {compact ? action : <SettingOutlined size={16} aria-hidden />}
      </ConfigButton>
    </Tooltip>
  );
}

/** Configuration modal for tools that require configuration */
function ToolConfigModal({
  tool,
  visible,
  onClose,
  onSave,
}: {
  tool: ToolInfo;
  visible: boolean;
  onClose: () => void;
  onSave: (values: Record<string, unknown>) => Promise<void>;
}) {
  const [form] = Form.useForm();
  const [loadingConfig, setLoadingConfig] = useState(false);
  const { t } = useTranslation();

  // Fetch latest config from backend whenever the modal opens.
  // Cleanup cancels stale in-flight requests on rapid tool switches.
  useEffect(() => {
    if (!visible) return;
    form.resetFields();
    setLoadingConfig(true);
    let cancelled = false;
    api
      .getToolConfig(tool.name)
      .then((config) => {
        if (!cancelled) form.setFieldsValue(config || {});
      })
      .catch(() => {
        // Leave form empty on error
      })
      .finally(() => {
        if (!cancelled) setLoadingConfig(false);
      });
    return () => {
      cancelled = true;
    };
  }, [visible, tool.name, form]);

  const { schedule, requestClose } = useAutoSave(async () => {
    if (loadingConfig) return false;
    const values = form.getFieldsValue(true);
    try {
      await form.validateFields();
    } catch {
      return false;
    }
    await onSave(values);
  });

  return (
    <Modal
      closeIcon={<X size={18} aria-hidden />}
      title={`${t("tools.configure")} · ${
        tool.source_plugin_id
          ? tool.name
          : t(`tools.catalog.${tool.name}.name`, tool.name)
      }`}
      open={visible}
      onCancel={() => void requestClose(onClose)}
      footer={null}
    >
      <Spin spinning={loadingConfig}>
        <Form form={form} layout="vertical" onValuesChange={schedule}>
          <ConfigFields fields={tool.config_fields ?? []} />
        </Form>
      </Spin>
    </Modal>
  );
}

const VIEW_KEY = "qwenpaw.tools.view";

export default function ToolsPage() {
  const { t } = useTranslation();
  const { selectedAgent, agents = [] } = useAgentStore();
  const agentId = selectedAgent || "default";
  const agentName =
    agents.find((agent) => agent.id === agentId)?.name || agentId;
  const searchArea = useRef<HTMLInputElement>(null);
  const [list, setList] = useState(() => {
    try {
      return localStorage.getItem(VIEW_KEY) === "list";
    } catch {
      return false;
    }
  });
  const compact = useIsMobile();
  const ToolSurface = list ? "div" : InteractiveCard;
  const changeView = (next: boolean) => {
    setList(next);
    try {
      localStorage.setItem(VIEW_KEY, next ? "list" : "card");
    } catch {
      /* Storage may be blocked in a private browser. */
    }
  };
  const {
    tools,
    loading,
    error,
    refreshState,
    ready,
    batchLoading,
    toggleEnabled,
    toggleAsyncExecution,
    applyBatch,
    batchBlocked,
    recovery,
    retryBatch,
    retryCount,
    needsRefresh,
    unverified = [],
    loadTools,
    saveToolConfig,
  } = useTools();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const focusSearch = () => searchArea.current?.focus();
  const refreshButton = useRef<HTMLButtonElement>(null);
  // The user may leave and re-enter either trigger while its request runs.
  // Keep identity separate from focus, which can be lost on DOM removal.
  const trigger = useRef<HTMLButtonElement | null>(null);
  const focusedButton = useRef<HTMLButtonElement | null>(null);
  useLayoutEffect(() => {
    const owner = trigger.current;
    trigger.current = null;
    if (
      owner &&
      owner === focusedButton.current &&
      (!owner.isConnected || owner.disabled) &&
      (document.activeElement === document.body ||
        document.activeElement === owner)
    ) {
      (needsRefresh ? refreshButton : searchArea).current?.focus();
    }
  }, [agentId, needsRefresh]);
  const clearFilters = () => {
    setQuery("");
    setFilter("all");
  };
  const toolLabel = (tool: ToolInfo) =>
    tool.source_plugin_id
      ? tool.name
      : t(`tools.catalog.${tool.name}.name`, tool.name);
  const toolDescription = (tool: ToolInfo) =>
    tool.source_plugin_id
      ? tool.description
      : t(`tools.catalog.${tool.name}.description`, tool.description);
  const matchesQuery = (tool: ToolInfo) =>
    `${tool.name} ${tool.description} ${toolLabel(tool)} ${toolDescription(
      tool,
    )}`
      .toLowerCase()
      .includes(query.trim().toLowerCase());
  const [configModalVisible, setConfigModalVisible] = useState(false);
  const [configAgentId, setConfigAgentId] = useState("default");
  const [currentTool, setCurrentTool] = useState<ToolInfo | null>(null);

  useEffect(() => {
    if (configAgentId !== (selectedAgent || "default")) {
      setConfigModalVisible(false);
      setCurrentTool(null);
    }
  }, [selectedAgent, configAgentId]);

  const handleConfigure = (tool: ToolInfo) => {
    setConfigAgentId(useAgentStore.getState().selectedAgent || "default");
    setCurrentTool(tool);
    setConfigModalVisible(true);
  };

  const handleSaveConfig = async (values: Record<string, unknown>) => {
    if (!currentTool) return;
    await saveToolConfig(currentTool.name, values, configAgentId);
    void loadTools({ background: true });
  };

  const handleExperimentalChange = async (experimental: boolean) => {
    // Keep the switch on the Browser card even when the currently registered
    // implementation is the deprecated stable browser track.
    await saveToolConfig("browser", { experimental });
    await loadTools();
  };

  // An optimistic switch value is not a verified category after a failed read.
  const uncertain = useMemo(() => new Set(unverified), [unverified]);
  const matchesStatus = (tool: ToolInfo, enabled: boolean) =>
    !uncertain.has(tool.name) && tool.enabled === enabled;

  const isToolConfigured = (tool: ToolInfo) =>
    !tool.requires_config ||
    (tool.config_values && Object.keys(tool.config_values).length > 0);

  const handleAvailableItemClick = (tool: ToolInfo) => {
    if (tool.requires_config && !isToolConfigured(tool)) {
      handleConfigure(tool);
    } else {
      toggleEnabled(tool);
    }
  };

  const visibleTools = tools.filter(
    (tool) =>
      matchesQuery(tool) &&
      (filter === "all" || matchesStatus(tool, filter === "enabled")),
  );
  const groups = TOOL_GROUPS.map((key) => ({
    key,
    label: t(`tools.groups.${key}`),
    tools: visibleTools.filter((tool) => toolGroup(tool) === key),
  }));

  if (error) {
    return (
      <CollectionPageShell
        title={t("tools.title")}
        className={styles.toolsPage}
      >
        <div className={styles.loadError}>
          <Alert
            type="error"
            showIcon
            message={
              error &&
              typeof error === "object" &&
              "status" in error &&
              error.status === 403
                ? t("tools.accessDenied")
                : error instanceof TypeError || !navigator.onLine
                ? t("tools.networkFailure")
                : t("tools.loadError")
            }
            action={
              <Button type="primary" onClick={() => void loadTools()}>
                {t("common.retry")}
              </Button>
            }
          />
        </div>
      </CollectionPageShell>
    );
  }

  if (loading || !ready) {
    return (
      <CollectionPageShell
        title={t("tools.title")}
        className={styles.toolsPage}
      >
        <div className={styles.empty} role="status">
          <Spin />
          <span>{t("common.loading")}</span>
        </div>
      </CollectionPageShell>
    );
  }

  const denied =
    recovery?.names.filter((name) => recovery.denied.includes(name)) ?? [];
  const failed =
    recovery?.failed.filter(
      (name) => !uncertain.has(name) && !denied.includes(name),
    ) ?? [];
  const labels = (names: string[]) =>
    names
      .map((name) => {
        const tool = tools.find((item) => item.name === name);
        const label = tool ? toolLabel(tool) : name;
        return label === name ? name : `${label} (${name})`;
      })
      .join(", ");

  return (
    <CollectionPageShell title={t("tools.title")} className={styles.toolsPage}>
      <div
        className={styles.toolsContainer}
        onFocusCapture={({ target }) => {
          focusedButton.current =
            target instanceof HTMLButtonElement ? target : null;
        }}
        onBlurCapture={({ target }: React.FocusEvent<HTMLElement>) => {
          const focused = focusedButton.current;
          if (
            focused &&
            target === focused &&
            focused.isConnected &&
            !focused.disabled
          )
            focusedButton.current = null;
        }}
      >
        {refreshState && refreshState !== "idle" && !needsRefresh && (
          <Alert
            className={styles.refreshError}
            type="warning"
            showIcon
            icon={<CircleAlert size={16} aria-hidden />}
            message={t("tools.loadError")}
            action={
              <Button
                size="small"
                type="link"
                icon={<RefreshCw size={14} aria-hidden />}
                loading={refreshState === "retrying"}
                onClick={() => void loadTools({ background: true })}
              >
                {t("common.retry")}
              </Button>
            }
          />
        )}
        {(recovery || needsRefresh) && (
          <Alert
            className={styles.refreshError}
            type="warning"
            showIcon
            message={
              needsRefresh || !recovery
                ? t("tools.batchUncertain")
                : t("tools.batchResult", {
                    action: t(
                      recovery.enabled ? "tools.enableAll" : "tools.disableAll",
                    ),
                    done: recovery.total - recovery.names.length,
                    total: recovery.total,
                  })
            }
            description={
              <div className={styles.remaining}>
                {needsRefresh && refreshState === "failed" && (
                  <div>{t("tools.loadError")}</div>
                )}
                {failed.length > 0 && (
                  <div>
                    {t("tools.batchFailed", { count: failed.length })} ·{" "}
                    {labels(failed)}
                  </div>
                )}
                {denied.length > 0 && (
                  <div>
                    {t("tools.batchFailed", { count: denied.length })} ·{" "}
                    {t("tools.accessDenied")} · {labels(denied)}
                  </div>
                )}
                {unverified.length > 0 && (
                  <div>
                    {t("tools.batchUnknown", { count: unverified.length })} ·{" "}
                    {labels(unverified)}
                  </div>
                )}
              </div>
            }
            action={
              <div className={styles.recoveryActions}>
                {retryBatch && (
                  <Button
                    disabled={batchBlocked}
                    onClick={() => {
                      focusSearch();
                      void retryBatch();
                    }}
                  >
                    {t("tools.batchRetry", { count: retryCount })}
                  </Button>
                )}
                {(needsRefresh ||
                  (recovery && retryCount < recovery.names.length)) && (
                  <Button
                    ref={refreshButton}
                    aria-busy={refreshState === "retrying"}
                    disabled={batchBlocked && !needsRefresh}
                    loading={refreshState === "retrying" || batchLoading}
                    onClick={() => {
                      if (needsRefresh) trigger.current = refreshButton.current;
                      focusSearch();
                      void loadTools({ background: true });
                    }}
                  >
                    {t("common.refresh")}
                  </Button>
                )}
              </div>
            }
          />
        )}
        <CollectionToolbar
          counts={[
            tools.length,
            tools.filter((tool) => matchesStatus(tool, true)).length,
            tools.filter((tool) => matchesStatus(tool, false)).length,
          ]}
          status={filter}
          onStatus={setFilter}
          searchRef={searchArea}
          placeholder={t("tools.search")}
          query={query}
          onQuery={setQuery}
          view={list ? "list" : "card"}
          onView={(mode) => changeView(mode === "list")}
          matched={visibleTools.length}
          onReset={clearFilters}
          action={
            <div className={styles.actions}>
              <ToolsBatchActions
                key={agentId}
                tools={tools}
                visibleTools={visibleTools}
                agentId={agentId}
                agentName={agentName}
                disabled={batchBlocked || batchLoading || needsRefresh}
                label={toolLabel}
                onConfirm={applyBatch}
              />
            </div>
          }
        />
        {tools.length === 0 || visibleTools.length === 0 ? (
          <div className={styles.empty} role="status">
            <Search size={24} aria-hidden />
            <span>
              {tools.length === 0
                ? t("tools.emptyState")
                : t("tools.noSearchResults", "No matching tools")}
            </span>
          </div>
        ) : (
          groups.map(
            (group) =>
              group.tools.length > 0 && (
                <section
                  className={styles.section}
                  key={group.label}
                  aria-label={group.label}
                  data-settings-target={`tools.groups.${group.key}`}
                >
                  <h2 className={styles.sectionTitle}>
                    {group.label}
                    <span className={styles.count}>{group.tools.length}</span>
                  </h2>
                  <div
                    className={styles.toolList}
                    data-view={list ? "list" : "card"}
                  >
                    {group.tools.map((tool) => {
                      const Icon = tool.source_plugin_id
                        ? Wrench
                        : TOOL_PRESENTATION[tool.name]?.Icon ?? Wrench;
                      const canConfigure =
                        tool.requires_config ||
                        WEBSEARCH_TOOL_NAMES.has(tool.name);
                      const hasActions =
                        tool.enabled &&
                        (BROWSER_TOOL_NAMES.has(tool.name) ||
                          [
                            "execute_shell_command",
                            "delegate_external_agent",
                          ].includes(tool.name));
                      return (
                        <div key={tool.name}>
                          <ToolSurface
                            className={styles.toolCard}
                            {...(list ? {} : { tilt: 2 })}
                            data-settings-target={`tool:${tool.name}`}
                          >
                            <div className={styles.cardHeader}>
                              <span
                                className={styles.toolIcon}
                                data-tool={tool.name}
                              >
                                <Icon
                                  size={20}
                                  strokeWidth={1.75}
                                  aria-hidden
                                />
                              </span>
                              <h3 className={styles.toolName}>
                                <ResponsiveDetail
                                  compact={compact}
                                  title={toolLabel(tool)}
                                  triggerTitle={
                                    toolLabel(tool) +
                                    " · " +
                                    t("skills.itemDetails")
                                  }
                                  triggerClassName={styles.toolDetailTrigger}
                                  bodyClassName={`${detailStyle.body} ${styles.toolDetails}`}
                                  trigger={
                                    <>
                                      <span>{toolLabel(tool)}</span>
                                      <ChevronRight size={14} aria-hidden />
                                    </>
                                  }
                                >
                                  <div className={detailStyle.description}>
                                    {toolDescription(tool)}
                                  </div>
                                  <dl>
                                    {BROWSER_TOOL_NAMES.has(tool.name) && (
                                      <div>
                                        <dt>{t("skills.statusLabel")}</dt>
                                        <dd>{browserTrackLabel(tool, t)}</dd>
                                      </div>
                                    )}
                                    <div>
                                      <dt>ID</dt>
                                      <dd>
                                        <CopyableValue
                                          label="ID"
                                          value={tool.name}
                                        />
                                      </dd>
                                    </div>
                                  </dl>
                                </ResponsiveDetail>
                              </h3>
                              <span className={slot.slot}>
                                {canConfigure && (
                                  <ToolConfigAction
                                    name={tool.name}
                                    label={toolLabel(tool)}
                                    compact={compact}
                                    disabled={batchLoading || needsRefresh}
                                    onConfigure={() => handleConfigure(tool)}
                                  />
                                )}
                                {hasActions && (
                                  <>
                                    {BROWSER_TOOL_NAMES.has(tool.name) ? (
                                      <BrowserExperimentalToggle
                                        toolName={tool.name}
                                        experimental={
                                          tool.config_values?.experimental !==
                                          false
                                        }
                                        disabled={batchLoading || needsRefresh}
                                        onChange={handleExperimentalChange}
                                      />
                                    ) : (
                                      <Button
                                        data-press
                                        className={styles.toggleButton}
                                        aria-pressed={tool.async_execution}
                                        data-settings-target="tools.asyncExecution"
                                        onClick={() =>
                                          toggleAsyncExecution(tool)
                                        }
                                        disabled={batchLoading || needsRefresh}
                                        type="text"
                                        aria-label={
                                          t("tools.asyncExecution") +
                                          " · " +
                                          toolLabel(tool)
                                        }
                                        title={t("tools.asyncExecution")}
                                      >
                                        {t(
                                          tool.async_execution
                                            ? "tools.asyncShort"
                                            : "tools.syncShort",
                                        )}
                                      </Button>
                                    )}
                                  </>
                                )}

                                {uncertain.has(tool.name) ? (
                                  <span
                                    role="status"
                                    className={styles.unverified}
                                    aria-label={
                                      labels([tool.name]) +
                                      " · " +
                                      t("tools.unverified")
                                    }
                                  >
                                    {t("tools.unverified")}
                                  </span>
                                ) : (
                                  <Switch
                                    aria-label={`${t(
                                      tool.enabled
                                        ? "common.disable"
                                        : "common.enable",
                                    )} ${toolLabel(tool)}`}
                                    checked={tool.enabled}
                                    disabled={batchLoading || needsRefresh}
                                    data-tool-switch={tool.name}
                                    onChange={() => {
                                      const active = document.activeElement;
                                      if (
                                        active instanceof HTMLButtonElement &&
                                        active.dataset.toolSwitch === tool.name
                                      )
                                        trigger.current = active;
                                      if (
                                        filter !== "all" &&
                                        (tool.enabled || isToolConfigured(tool))
                                      )
                                        focusSearch();
                                      if (tool.enabled)
                                        void toggleEnabled(tool);
                                      else handleAvailableItemClick(tool);
                                    }}
                                  />
                                )}
                              </span>
                            </div>
                            <p className={styles.description}>
                              {toolDescription(tool)}
                            </p>
                            {tool.name === "browser" &&
                              browserRestartPending(tool) && (
                                <span className={styles.pending} role="status">
                                  {t("tools.browserRestartPending", {
                                    mode: browserModeLabel(
                                      tool.config_values?.experimental !==
                                        false,
                                      t,
                                    ),
                                  })}
                                </span>
                              )}
                            {(tool.source_plugin_id ||
                              (tool.requires_config &&
                                !isToolConfigured(tool))) && (
                              <div className={styles.cardFooter}>
                                {tool.source_plugin_id && (
                                  <span className={styles.pluginSource}>
                                    {tool.source_plugin_name ||
                                      tool.source_plugin_id}
                                  </span>
                                )}
                                {tool.requires_config &&
                                  !isToolConfigured(tool) && (
                                    <span className={styles.notConfigured}>
                                      <TriangleAlert size={14} aria-hidden />
                                      {t("tools.requiresConfig")}
                                    </span>
                                  )}
                              </div>
                            )}
                          </ToolSurface>
                        </div>
                      );
                    })}
                  </div>
                </section>
              ),
          )
        )}
      </div>

      {/* Config modal — key forces remount when switching tools */}
      {currentTool && WEBSEARCH_TOOL_NAMES.has(currentTool.name) ? (
        <WebSearchConfigModal
          key={`${configAgentId}:${currentTool.name}`}
          tool={currentTool}
          visible={configModalVisible}
          onClose={() => setConfigModalVisible(false)}
          onSave={handleSaveConfig}
        />
      ) : (
        currentTool && (
          <ToolConfigModal
            key={`${configAgentId}:${currentTool.name}`}
            tool={currentTool}
            visible={configModalVisible}
            onClose={() => setConfigModalVisible(false)}
            onSave={handleSaveConfig}
          />
        )
      )}
    </CollectionPageShell>
  );
}
