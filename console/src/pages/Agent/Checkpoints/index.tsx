import { CopyableValue } from "@/components/interaction/CopyableValue";
import recordStyle from "@/components/interaction/RecordDetail.module.less";
import { InputNumber } from "@/components/interaction/LocalizedInputNumber";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Checkbox,
  Dropdown,
  Empty,
  Form,
  Input,
  type InputRef,
  Modal,
  Select,
  Spin,
  Switch,
} from "antd";
import {
  Camera,
  GitBranch,
  MoreHorizontal,
  RefreshCw,
  RotateCcw,
  Search,
  Settings2,
  Trash2,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import BottomSheet from "@/components/interaction/BottomSheet";
import { IconButton } from "@/components/interaction/IconButton";

import { useIsMobile } from "@/hooks/useIsMobile";
import { PageHeader } from "@/components/PageHeader";
import { checkpointsApi } from "@/api/modules/checkpoints";
import type {
  CheckpointGcSettings,
  CheckpointGraphResponse,
  CheckpointNode,
  CheckpointStatus,
} from "@/api/types/checkpoints";
import { useAgentStore } from "@/stores/agentStore";
import { useAppMessage } from "@/hooks/useAppMessage";
import { addRouterBasename } from "@/utils/navigationMode";
import { buildChatPath } from "@/utils/sessionRoute";
import { buildGraphRows, graphLaneCount } from "./graphLayout";
import { CheckpointGraph } from "./CheckpointGraph";
import { RestoreModal } from "./RestoreModal";
import styles from "./index.module.less";

const EMPTY_SUMMARY: CheckpointGraphResponse["summary"] = {
  total: 0,
  auto: 0,
  snapshots: 0,
  safety: 0,
  heads: 0,
};

function workspaceLabel(path: string) {
  const parts = path.split(/[\\/]/).filter(Boolean);
  return parts.length > 1 ? parts[parts.length - 1] : path;
}

export default function CheckpointsPage() {
  const { t, i18n } = useTranslation();
  const { message } = useAppMessage();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const mobile = useIsMobile();
  const agentName = useAgentStore(
    (state) => state.agents?.find((agent) => agent.id === selectedAgent)?.name,
  );
  const allScope = t("checkpoints.allScope", {
    agent: agentName || selectedAgent,
  });
  const [modal, modalContext] = Modal.useModal();
  const [status, setStatus] = useState<CheckpointStatus | null>(null);
  const [graph, setGraph] = useState<CheckpointGraphResponse>({
    nodes: [],
    sessions: [],
    summary: EMPTY_SUMMARY,
    truncated: false,
  });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [autoSaving, setAutoSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [kind, setKind] = useState("all");
  const [session, setSession] = useState("all");
  const [selected, setSelected] = useState<CheckpointNode | null>(null);
  const [restoreOpen, setRestoreOpen] = useState(false);
  const [snapshotOpen, setSnapshotOpen] = useState(false);
  const [snapshotName, setSnapshotName] = useState("");
  const [snapshotSession, setSnapshotSession] = useState("");
  const [snapshotSaving, setSnapshotSaving] = useState(false);
  const [gcSettingsOpen, setGcSettingsOpen] = useState(false);
  const [gcSettingsLoading, setGcSettingsLoading] = useState(false);
  const [gcSettingsSaving, setGcSettingsSaving] = useState(false);
  const [resetAgent, setResetAgent] = useState<string | null>(null);
  const [resetConfirmed, setResetConfirmed] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [gcSettingsForm] = Form.useForm<CheckpointGcSettings>();
  const loadVersion = useRef(0);
  const savedAutoVersion = useRef(0);
  const agentSignal = useRef<AbortSignal>();

  const load = useCallback(async (quiet = false, signal?: AbortSignal) => {
    const version = ++loadVersion.current;
    const autoVersion = savedAutoVersion.current;
    if (quiet) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);
    try {
      const [nextStatus, nextGraph] = await Promise.all([
        checkpointsApi.status(signal),
        checkpointsApi.graph(500, signal),
      ]);
      if (version !== loadVersion.current) return;
      // A graph refresh can straddle a successful auto-save. Keep only
      // the newer toggle without discarding unrelated status or graph data.
      setStatus((current) =>
        current && autoVersion !== savedAutoVersion.current
          ? { ...nextStatus, auto_enabled: current.auto_enabled }
          : nextStatus,
      );
      setGraph(nextGraph);
      setSelected((current) =>
        current
          ? nextGraph.nodes.find(
              (node) =>
                node.ref === current.ref && node.commit === current.commit,
            ) ?? null
          : null,
      );
    } catch (caught) {
      if (
        version === loadVersion.current &&
        (caught as Error).name !== "AbortError"
      )
        setError((caught as Error).message);
    } finally {
      if (version === loadVersion.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    agentSignal.current = controller.signal;
    setAutoSaving(false);
    setStatus(null);
    setGraph({
      nodes: [],
      sessions: [],
      summary: EMPTY_SUMMARY,
      truncated: false,
    });
    setSelected(null);
    setRestoreOpen(false);
    setSession("all");
    setSnapshotSession("");
    setResetAgent(null);
    setResetConfirmed(false);
    void load(false, controller.signal);
    return () => controller.abort();
  }, [selectedAgent, load]);

  const searchRef = useRef<InputRef>(null);
  const sessions = graph.sessions;
  const canSnapshot = sessions.some((item) => item.session_id);
  const hasHistory = graph.nodes.length > 0;

  useEffect(() => {
    const first = sessions.find((item) => item.session_id);
    if (!snapshotSession && first) setSnapshotSession(first.session_key);
  }, [sessions, snapshotSession]);

  const filteredNodes = useMemo(() => {
    const needle = search.trim().toLocaleLowerCase(i18n.resolvedLanguage);
    return graph.nodes.filter((node) => {
      if (kind !== "all" && node.kind !== kind) return false;
      if (session !== "all" && node.session_key !== session) return false;
      if (!needle) return true;
      return [
        node.query,
        node.name,
        node.subject,
        node.commit,
        node.session_title,
        node.session_id,
      ]
        .filter(Boolean)
        .some((value) =>
          String(value)
            .toLocaleLowerCase(i18n.resolvedLanguage)
            .includes(needle),
        );
    });
  }, [graph.nodes, search, kind, session, i18n.resolvedLanguage]);

  const rows = useMemo(() => buildGraphRows(filteredNodes), [filteredNodes]);
  const laneCount = useMemo(() => graphLaneCount(rows), [rows]);

  const filtering = !!search || kind !== "all" || session !== "all";
  const types = [
    { value: "all", label: t("common.all"), count: graph.summary.total },
    {
      value: "auto",
      label: t("checkpoints.kind.auto"),
      count: graph.summary.auto,
    },
    {
      value: "snap",
      label: t("checkpoints.kind.snapshot"),
      count: graph.summary.snapshots,
    },
    {
      value: "pre-restore",
      label: t("checkpoints.kind.safety"),
      count: graph.summary.safety,
    },
  ];
  const toggleAuto = async (enabled: boolean) => {
    const scope = agentSignal.current;
    setAutoSaving(true);
    try {
      const result = await checkpointsApi.setAuto(enabled);
      if (scope?.aborted) return;
      savedAutoVersion.current++;
      setStatus((current) =>
        current ? { ...current, auto_enabled: result.auto_enabled } : current,
      );
      message.success(
        enabled ? t("checkpoints.autoEnabled") : t("checkpoints.autoDisabled"),
      );
    } catch (caught) {
      if (scope?.aborted) return;
      const detail = (caught as Error).message;
      message.error(
        detail === "Failed to fetch" ? t("tools.networkFailure") : detail,
      );
    } finally {
      if (!scope?.aborted) setAutoSaving(false);
    }
  };

  const createSnapshot = async () => {
    const target = sessions.find(
      (item) => item.session_key === snapshotSession,
    );
    if (!target) return;
    setSnapshotSaving(true);
    try {
      await checkpointsApi.snapshot({
        session_id: target.session_id,
        user_id: target.user_id,
        channel: target.channel,
        name: snapshotName.trim(),
      });
      setSnapshotOpen(false);
      setSnapshotName("");
      message.success(t("checkpoints.snapshotCreated"));
      await load(true);
    } catch (caught) {
      message.error((caught as Error).message);
    } finally {
      setSnapshotSaving(false);
    }
  };

  const runGc = async (compact = false) => {
    const body = compact ? { compact: true } : {};
    const titleKey = compact
      ? "checkpoints.gc.thoroughTitle"
      : "checkpoints.gc.title";
    const descriptionKey = compact
      ? "checkpoints.gc.thoroughDescription"
      : "checkpoints.gc.description";
    const confirmKey = compact
      ? "checkpoints.gc.thoroughConfirm"
      : "checkpoints.gc.confirm";
    const successKey = compact
      ? "checkpoints.gc.thoroughSuccess"
      : "checkpoints.gc.success";
    try {
      const preview = await checkpointsApi.previewGc(body);
      if (useAgentStore.getState().selectedAgent !== selectedAgent) return;
      // Await the hook modal so a rejected onOk stays open for retry
      // without Ant Design propagating an unhandled rejection.
      await modal.confirm({
        title: t(titleKey),
        centered: true,
        content: (
          <>
            <p>{allScope}</p>
            {t(descriptionKey, {
              count: preview.deleted_refs.length,
            })}
          </>
        ),
        okText: t(confirmKey),
        cancelText: t("common.cancel"),
        okButtonProps: { danger: true },
        autoFocusButton: "cancel",
        onOk: async () => {
          if (useAgentStore.getState().selectedAgent !== selectedAgent) return;
          const result = await checkpointsApi.gc(body).catch((error: Error) => {
            message.error(error.message);
            throw error;
          });
          if (useAgentStore.getState().selectedAgent !== selectedAgent) return;
          message.success(t(successKey, { count: result.deleted_refs.length }));
          await load(true);
        },
      });
    } catch (caught) {
      message.error((caught as Error).message);
    }
  };

  const openGcSettings = async () => {
    setGcSettingsOpen(true);
    setGcSettingsLoading(true);
    try {
      const settings = await checkpointsApi.getGcSettings();
      gcSettingsForm.setFieldsValue(settings);
    } catch (caught) {
      setGcSettingsOpen(false);
      message.error((caught as Error).message);
    } finally {
      setGcSettingsLoading(false);
    }
  };

  const saveGcSettings = async () => {
    let values: CheckpointGcSettings;
    try {
      values = await gcSettingsForm.validateFields();
    } catch {
      return;
    }
    setGcSettingsSaving(true);
    try {
      const saved = await checkpointsApi.updateGcSettings(values);
      gcSettingsForm.setFieldsValue(saved);
      setGcSettingsOpen(false);
      message.success(t("checkpoints.gc.settingsSaved"));
    } catch (caught) {
      message.error((caught as Error).message);
    } finally {
      setGcSettingsSaving(false);
    }
  };

  const openReset = () => {
    setResetConfirmed(false);
    setResetAgent(selectedAgent);
  };

  const reset = async () => {
    if (
      !resetConfirmed ||
      resetting ||
      resetAgent !== useAgentStore.getState().selectedAgent
    ) {
      return;
    }
    setResetting(true);
    try {
      await checkpointsApi.reset();
      if (resetAgent !== useAgentStore.getState().selectedAgent) return;
      setResetAgent(null);
      setSelected(null);
      message.success(t("checkpoints.reset.success"));
      await load(true);
    } catch (caught) {
      message.error((caught as Error).message);
    } finally {
      setResetting(false);
    }
  };

  const opener = useRef<HTMLButtonElement | null>(null);
  const focusRow = () => opener.current?.focus({ preventScroll: true });
  const dismissDetail = () => {
    setSelected(null);
    focusRow();
  };
  const restoreAction = (
    <Button
      type="default"
      icon={<RotateCcw size={15} />}
      className={styles.restoreAction}
      block={mobile}
      onClick={() => setRestoreOpen(true)}
      disabled={!selected?.session_id}
    >
      {t("checkpoints.restore.action")}
    </Button>
  );
  const detailBody = selected && (
    <div className={recordStyle.body}>
      <div className={styles.detailTitle}>
        {selected.is_head && (
          <div>
            <span className={styles.headTag}>{t("checkpoints.current")}</span>
          </div>
        )}
        {selected.query || selected.name || selected.subject}
      </div>
      {!selected.session_id && <span>{t("checkpoints.missingSession")}</span>}
      <dl>
        {" "}
        <div>
          <dt>{t("checkpoints.type")}</dt>
          <dd>
            {t(
              `checkpoints.kind.${
                selected.kind === "snap"
                  ? "snapshot"
                  : selected.kind === "pre-restore"
                  ? "safety"
                  : selected.kind === "sha"
                  ? "commit"
                  : selected.kind
              }`,
            )}
          </dd>
        </div>
        <div>
          <dt>{t("checkpoints.session")}</dt>
          <dd>
            {selected.session_title ||
              selected.session_id ||
              selected.session_key}
          </dd>
        </div>
        <div>
          <dt>{t("checkpoints.channel")}</dt>
          <dd>{selected.channel}</dd>
        </div>
        <div>
          <dt>{t("checkpoints.createdAt")}</dt>
          <dd>
            {new Intl.DateTimeFormat(i18n.resolvedLanguage, {
              dateStyle: "medium",
              timeStyle: "medium",
            }).format(selected.timestamp_ms)}
          </dd>
        </div>
      </dl>
      <dl>
        <div>
          <dt>{t("checkpoints.commit")}</dt>
          <dd className={styles.commitValue}>
            <CopyableValue
              label={t("checkpoints.commit")}
              value={selected.commit}
            />
          </dd>
        </div>
        {selected.parent_commit && (
          <div>
            <dt>{t("checkpoints.parent")}</dt>
            <dd>
              <code>{selected.parent_commit.slice(0, 12)}</code>
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
  const detail =
    selected && !restoreOpen
      ? {
          ref: selected.ref,
          dismiss: dismissDetail,
          content: !mobile && (
            <>
              <div className={styles.detailHeader}>
                <strong>{t("checkpoints.details")}</strong>
                <IconButton
                  type="text"
                  size="small"
                  icon={X}
                  label={t("common.close")}
                  onClick={dismissDetail}
                />
              </div>
              {detailBody}
              <div className={styles.detailFooter}>{restoreAction}</div>
            </>
          ),
        }
      : undefined;

  return (
    <div className={styles.page}>
      {modalContext}
      <PageHeader
        className={styles.pageHeader}
        current={t("checkpoints.title")}
        afterBreadcrumb={
          status?.workspace_dir ? (
            <span title={status.workspace_dir} className={styles.workspacePath}>
              {workspaceLabel(status.workspace_dir)}
            </span>
          ) : null
        }
        extra={
          <div className={styles.headerActions}>
            <label className={styles.autoControl}>
              <span>{t("checkpoints.auto")}</span>
              <Switch
                size="small"
                checked={status?.auto_enabled ?? false}
                loading={autoSaving}
                disabled={!status || loading}
                onChange={toggleAuto}
              />
            </label>
            <IconButton
              label={t("checkpoints.refresh")}
              icon={RefreshCw}
              loading={refreshing}
              onClick={() => void load(true)}
            />
            <Button
              type="primary"
              icon={<Camera size={16} />}
              disabled={!canSnapshot}
              onClick={() => setSnapshotOpen(true)}
            >
              {t("checkpoints.snapshot")}
            </Button>
            <Dropdown
              trigger={["click"]}
              menu={{
                items: [
                  {
                    key: "gc",
                    icon: <Trash2 size={15} />,
                    label: t("checkpoints.gc.action"),
                    onClick: () => void runGc(),
                  },
                  {
                    key: "compact-gc",
                    danger: true,
                    icon: <Trash2 size={15} />,
                    label: t("checkpoints.gc.thoroughAction"),
                    onClick: () => void runGc(true),
                  },
                  {
                    key: "gc-settings",
                    icon: <Settings2 size={15} />,
                    label: t("checkpoints.gc.settingsAction"),
                    onClick: () => void openGcSettings(),
                  },
                  { type: "divider" },
                  {
                    key: "reset",
                    danger: true,
                    icon: <RotateCcw size={15} />,
                    label: t("checkpoints.reset.action"),
                    onClick: openReset,
                  },
                ],
              }}
            >
              <Button
                aria-label={t("checkpoints.more")}
                icon={<MoreHorizontal size={17} />}
              />
            </Dropdown>
          </div>
        }
      />

      <div className={styles.content}>
        {hasHistory && (
          <>
            <div className={styles.toolbar}>
              <div
                className={styles.tabs}
                role="group"
                aria-label={t("checkpoints.type")}
              >
                {types.map(({ value, label, count }) => (
                  <button
                    key={value}
                    type="button"
                    aria-pressed={kind === value}
                    onClick={() => setKind(value)}
                  >
                    {label} <small>{count}</small>
                  </button>
                ))}
              </div>
              <Input
                ref={searchRef}
                aria-label={t("checkpoints.search")}
                allowClear
                prefix={<Search size={15} />}
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder={
                  mobile
                    ? t("checkpoints.searchShort")
                    : t("checkpoints.search")
                }
                className={styles.searchInput}
              />
              <Select
                aria-label={t("checkpoints.session")}
                value={session}
                onChange={setSession}
                className={styles.sessionFilter}
                options={[
                  { value: "all", label: t("checkpoints.allSessions") },
                  ...sessions.map((item) => ({
                    value: item.session_key,
                    label: item.title || item.session_id || item.session_key,
                  })),
                ]}
              />
            </div>

            {(filtering || graph.truncated) && (
              <div className={styles.result} role="status">
                {graph.truncated && (
                  <span>
                    {t("checkpoints.showingLatest", {
                      count: graph.nodes.length,
                    })}
                  </span>
                )}
                {filtering && (
                  <>
                    <span>
                      {t("checkpoints.matches", { count: rows.length })}
                    </span>
                    <Button
                      type="link"
                      onClick={() => {
                        setSearch("");
                        searchRef.current?.focus();
                        setKind("all");
                        setSession("all");
                      }}
                    >
                      {t("checkpoints.clearFilters")}
                    </Button>
                  </>
                )}
              </div>
            )}
          </>
        )}
        <div
          className={styles.mainArea}
          data-compact={!hasHistory || !!error || loading || undefined}
        >
          {loading ? (
            <div className={styles.centerState}>
              <Spin />
            </div>
          ) : error ? (
            <div className={styles.centerState}>
              <p>{t("checkpoints.loadFailed")}</p>
              <Button onClick={() => void load()}>
                {t("checkpoints.retry")}
              </Button>
            </div>
          ) : !hasHistory ? (
            <Empty
              className={styles.firstUse}
              image={<GitBranch size={22} aria-hidden />}
              imageStyle={{ height: "auto" }}
              description={
                <div role="status">
                  <strong>{t("checkpoints.empty")}</strong>
                  <p>
                    {t(
                      canSnapshot
                        ? "checkpoints.startHistory"
                        : "checkpoints.needSession",
                    )}
                  </p>
                </div>
              }
            />
          ) : (
            <CheckpointGraph
              key={JSON.stringify([kind, session, search])}
              rows={rows}
              laneCount={laneCount}
              selectedCommit={selected?.commit ?? null}
              detail={detail}
              onSelect={(node, trigger) => {
                opener.current = trigger;
                setSelected(node);
              }}
              emptyDescription={t("checkpoints.noMatches")}
            />
          )}
        </div>
      </div>

      {mobile && !restoreOpen && (
        <BottomSheet
          open={!!selected}
          title={t("checkpoints.details")}
          onOpenChange={(visible) => {
            if (!visible) setSelected(null);
          }}
          onCloseFocus={focusRow}
          footer={restoreAction}
        >
          {detailBody}
        </BottomSheet>
      )}

      <Modal
        open={resetAgent !== null && resetAgent === selectedAgent}
        centered
        title={t("checkpoints.reset.title")}
        onCancel={() => setResetAgent(null)}
        onOk={reset}
        okText={t("checkpoints.reset.confirm")}
        cancelText={t("common.cancel")}
        confirmLoading={resetting}
        okButtonProps={{ danger: true, disabled: !resetConfirmed }}
        cancelButtonProps={{ disabled: resetting }}
        closable={!resetting}
        keyboard={!resetting}
        maskClosable={false}
      >
        <p>{allScope}</p>
        <p>{t("checkpoints.reset.description")}</p>
        <Checkbox
          checked={resetConfirmed}
          disabled={resetting}
          onChange={(event) => setResetConfirmed(event.target.checked)}
        >
          {t("confirmation.acknowledgeCheckpointReset")}
        </Checkbox>
      </Modal>

      <Modal
        open={snapshotOpen}
        keyboard={!snapshotSaving}
        maskClosable={false}
        closable={!snapshotSaving}
        cancelButtonProps={{ disabled: snapshotSaving }}
        title={t("checkpoints.snapshotDialog.title")}
        onCancel={() => setSnapshotOpen(false)}
        onOk={() => void createSnapshot()}
        confirmLoading={snapshotSaving}
        okText={t("checkpoints.snapshot")}
      >
        <div className={styles.snapshotForm}>
          <label>{t("checkpoints.snapshotDialog.session")}</label>
          <Select
            disabled={snapshotSaving}
            value={snapshotSession}
            onChange={setSnapshotSession}
            options={sessions
              .filter((item) => item.session_id)
              .map((item) => ({
                value: item.session_key,
                label: item.title || item.session_id,
              }))}
          />
          <label>{t("checkpoints.snapshotDialog.name")}</label>
          <Input
            disabled={snapshotSaving}
            value={snapshotName}
            maxLength={200}
            onChange={(event) => setSnapshotName(event.target.value)}
            placeholder={t("checkpoints.snapshotDialog.placeholder")}
          />
        </div>
      </Modal>

      <Modal
        open={gcSettingsOpen}
        keyboard={!gcSettingsSaving}
        maskClosable={false}
        closable={!gcSettingsSaving}
        cancelButtonProps={{ disabled: gcSettingsSaving }}
        title={t("checkpoints.gc.settingsTitle")}
        onCancel={() => setGcSettingsOpen(false)}
        onOk={() => void saveGcSettings()}
        confirmLoading={gcSettingsSaving}
        okButtonProps={{ disabled: gcSettingsLoading }}
        okText={t("common.save")}
        cancelText={t("common.cancel")}
        destroyOnHidden
      >
        <Spin spinning={gcSettingsLoading}>
          <Form
            disabled={gcSettingsSaving}
            form={gcSettingsForm}
            layout="vertical"
          >
            <Form.Item
              name="gc_keep_count"
              label={t("checkpoints.gc.keepCount")}
              rules={[{ required: true }]}
            >
              <InputNumber
                min={0}
                max={1_000_000}
                precision={0}
                style={{ width: "100%" }}
              />
            </Form.Item>
            <Form.Item
              name="gc_keep_days"
              label={t("checkpoints.gc.keepDays")}
              rules={[{ required: true }]}
            >
              <InputNumber
                min={0}
                max={36_500}
                precision={0}
                style={{ width: "100%" }}
              />
            </Form.Item>
            <Form.Item
              name="pre_restore_retention_days"
              label={t("checkpoints.gc.preRestoreDays")}
              rules={[{ required: true }]}
            >
              <InputNumber
                min={0}
                max={36_500}
                precision={0}
                style={{ width: "100%" }}
              />
            </Form.Item>
          </Form>
        </Spin>
      </Modal>

      <RestoreModal
        open={restoreOpen}
        node={selected}
        onClose={() => {
          setRestoreOpen(false);
          focusRow();
        }}
        onRestored={() => {
          if (selected?.chat_id) {
            window.location.assign(
              addRouterBasename(
                window.location.pathname,
                buildChatPath(selected.chat_id),
              ),
            );
            return;
          }
          void load(true);
        }}
      />
    </div>
  );
}
