import { InputNumber } from "@/components/interaction/LocalizedInputNumber";
import InlineHelp from "@/components/InlineHelp";
import { useState, useCallback } from "react";
import {
  Card,
  Table,
  Tag,
  Button,
  Modal,
  Tooltip,
  Empty,
  Tabs,
} from "@agentscope-ai/design";
import { useAppMessage } from "../../../../hooks/useAppMessage";
import { Select, Space } from "antd";
import { Trash2, ShieldCheck, Eye } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useSkillScanner } from "../useSkillScanner";
import type {
  BlockedSkillRecord,
  BlockedSkillFinding,
  SkillScannerWhitelistEntry,
  SkillScannerMode,
} from "../../../../api/modules/security";
import { skillApi } from "../../../../api/modules/skill";
import { useTheme } from "../../../../contexts/ThemeContext";
import styles from "../index.module.less";

function FindingsModal({
  findings,
  skillName,
  open,
  onClose,
}: {
  findings: BlockedSkillFinding[];
  skillName: string;
  open: boolean;
  onClose: () => void;
}) {
  const { t } = useTranslation();

  return (
    <Modal
      title={`${t(
        "security.skillScanner.scanAlerts.viewFindings",
      )} - ${skillName}`}
      open={open}
      onCancel={onClose}
      footer={null}
      width={700}
    >
      <Table
        dataSource={findings}
        rowKey={(_, idx) => String(idx)}
        pagination={false}
        size="small"
        showHeader={false}
        columns={[
          {
            key: "finding",
            render: (_: unknown, record: BlockedSkillFinding) => (
              <div className={styles.finding}>
                <strong>{record.title}</strong>
                <code>
                  {record.line_number
                    ? `${record.file_path}:${record.line_number}`
                    : record.file_path}
                </code>
                <span>{record.description}</span>
              </div>
            ),
          },
        ]}
      />
    </Modal>
  );
}

export function SkillScannerSection() {
  const { t } = useTranslation();
  const { isDark } = useTheme();
  const darkBtnStyle = isDark ? { color: "rgba(255,255,255,0.75)" } : undefined;
  const {
    config,
    blockedHistory,
    whitelist,
    loading,
    error,
    fetchAll,
    updateConfig,
    addToWhitelist,
    removeFromWhitelist,
    removeBlockedEntry,
    clearBlockedHistory,
  } = useSkillScanner();

  const { message, modal } = useAppMessage();
  const [saving, setSaving] = useState(false);
  const [findingsModal, setFindingsModal] = useState<{
    open: boolean;
    findings: BlockedSkillFinding[];
    skillName: string;
  }>({ open: false, findings: [], skillName: "" });

  const handleModeChange = useCallback(
    async (mode: SkillScannerMode) => {
      setSaving(true);
      const ok = await updateConfig({ mode });
      if (ok) message.success(t("security.skillScanner.saveSuccess"));
      else message.error(t("security.skillScanner.saveFailed"));
      setSaving(false);
    },
    [updateConfig, message, t],
  );

  const [pendingTimeout, setPendingTimeout] = useState<number | null>(null);

  const handleTimeoutBlur = useCallback(async () => {
    const value = pendingTimeout;
    if (value === null || value < 5 || value > 300) {
      setPendingTimeout(null);
      return;
    }
    setSaving(true);
    const ok = await updateConfig({ timeout: value });
    if (ok) message.success(t("security.skillScanner.saveSuccess"));
    else message.error(t("security.skillScanner.saveFailed"));
    setPendingTimeout(null);
    setSaving(false);
  }, [pendingTimeout, updateConfig, message, t]);

  const handleAllowSkill = useCallback(
    async (record: BlockedSkillRecord, index: number) => {
      const ok = await addToWhitelist(record.skill_name, record.content_hash);
      if (ok) {
        message.success(t("security.skillScanner.whitelist.addSuccess"));
        if (!(await removeBlockedEntry(index)))
          message.error(t("confirmation.deleteFailed"));
      } else {
        message.error(t("security.skillScanner.whitelist.addFailed"));
      }
    },
    [addToWhitelist, message, removeBlockedEntry, t],
  );

  const handleRemoveWhitelist = useCallback(
    async (skillName: string) => {
      modal.confirm({
        title: t("security.skillScanner.whitelist.removeConfirm"),
        content: `${skillName} — ${t(
          "security.skillScanner.whitelist.removeWillDisable",
        )}`,
        okButtonProps: { danger: true },
        okText: t("confirmation.removeAndDisable"),
        autoFocusButton: "cancel",
        onOk: async () => {
          const ok = await removeFromWhitelist(skillName);
          if (!ok) {
            message.error(t("security.skillScanner.whitelist.removeFailed"));
            return;
          }
          try {
            await skillApi.disableSkill(skillName);
            message.success(
              t("security.skillScanner.whitelist.removeAndDisabled"),
            );
          } catch {
            message.warning(t("confirmation.skillRemovedButNotDisabled"));
          }
        },
      });
    },
    [message, modal, removeFromWhitelist, t],
  );

  const handleClearHistory = useCallback(() => {
    modal.confirm({
      title: t("security.skillScanner.scanAlerts.clearConfirm"),
      okText: t("confirmation.clearScanHistory"),
      okButtonProps: { danger: true },
      autoFocusButton: "cancel",
      onOk: async () => {
        if (!(await clearBlockedHistory())) {
          const error = t("confirmation.clearScanHistoryFailed");
          message.error(error);
          throw new Error(error);
        }
      },
    });
  }, [clearBlockedHistory, message, modal, t]);

  if (error)
    return (
      <div role="alert" className={styles.centerState}>
        {error}
        <Button onClick={fetchAll}>{t("common.retry")}</Button>
      </div>
    );
  if (loading || !config) return null;

  const enabled = config.mode !== "off";

  const blockedColumns = [
    {
      title: t("security.skillScanner.scanAlerts.skillName"),
      dataIndex: "skill_name",
      key: "skill_name",
      width: 180,
    },
    {
      title: t("security.skillScanner.scanAlerts.action"),
      dataIndex: "action",
      key: "action",
      width: 100,
      render: (action: string) => (
        <Tag color={action === "blocked" ? "red" : "orange"}>
          {action === "blocked"
            ? t("security.skillScanner.scanAlerts.actionBlocked")
            : t("security.skillScanner.scanAlerts.actionWarned")}
        </Tag>
      ),
    },
    {
      title: t("security.skillScanner.scanAlerts.time"),
      dataIndex: "blocked_at",
      key: "blocked_at",
      width: 180,
      render: (val: string) => {
        try {
          return new Date(val).toLocaleString();
        } catch {
          return val;
        }
      },
    },
    {
      title: t("security.skillScanner.scanAlerts.actions"),
      key: "actions",
      width: 200,
      render: (_: unknown, record: BlockedSkillRecord) => (
        <Space size="small" wrap>
          <Tooltip title={t("security.skillScanner.scanAlerts.viewFindings")}>
            <Button
              type="text"
              size="middle"
              style={darkBtnStyle}
              aria-label={t("security.skillScanner.scanAlerts.viewFindings")}
              onClick={() =>
                setFindingsModal({
                  open: true,
                  findings: record.findings,
                  skillName: record.skill_name,
                })
              }
            >
              <Eye size={14} />
            </Button>
          </Tooltip>
          <Tooltip title={t("security.skillScanner.scanAlerts.allowSkill")}>
            <Button
              type="text"
              size="middle"
              style={darkBtnStyle}
              aria-label={t("security.skillScanner.scanAlerts.allowSkill")}
              onClick={() =>
                modal.confirm({
                  title: t("security.skillScanner.scanAlerts.allowSkill"),
                  content: (
                    <div className={styles.finding}>
                      <strong>{record.skill_name}</strong>
                      <code>{record.content_hash}</code>
                      {t("security.skillScanner.description")}
                    </div>
                  ),
                  okText: t("security.skillScanner.scanAlerts.allowSkill"),
                  cancelText: t("common.cancel"),
                  autoFocusButton: "cancel",
                  onOk: () =>
                    handleAllowSkill(record, blockedHistory.indexOf(record)),
                })
              }
            >
              <ShieldCheck size={14} />
            </Button>
          </Tooltip>
          <Tooltip title={t("security.skillScanner.scanAlerts.remove")}>
            <Button
              type="text"
              size="middle"
              danger
              aria-label={t("security.skillScanner.scanAlerts.remove")}
              onClick={async () => {
                if (!(await removeBlockedEntry(blockedHistory.indexOf(record))))
                  message.error(t("confirmation.deleteFailed"));
              }}
            >
              <Trash2 size={14} />
            </Button>
          </Tooltip>
        </Space>
      ),
    },
  ];

  const whitelistColumns = [
    {
      title: t("security.skillScanner.whitelist.skillName"),
      dataIndex: "skill_name",
      key: "skill_name",
      width: 200,
    },
    {
      title: t("security.skillScanner.whitelist.contentHash"),
      dataIndex: "content_hash",
      key: "content_hash",
      width: 200,
      ellipsis: true,
      render: (hash: string) =>
        hash ? (
          <Tooltip title={hash}>
            <code className={styles.codeHash}>{hash.substring(0, 16)}...</code>
          </Tooltip>
        ) : (
          <span className={styles.emptyText}>any</span>
        ),
    },
    {
      title: t("security.skillScanner.whitelist.addedAt"),
      dataIndex: "added_at",
      key: "added_at",
      width: 180,
      render: (val: string) => {
        try {
          return new Date(val).toLocaleString();
        } catch {
          return val;
        }
      },
    },
    {
      title: t("security.skillScanner.whitelist.actions"),
      key: "actions",
      width: 100,
      render: (_: unknown, record: SkillScannerWhitelistEntry) => (
        <Tooltip title={t("security.skillScanner.whitelist.remove")}>
          <Button
            type="text"
            size="middle"
            danger
            aria-label={t("security.skillScanner.whitelist.remove")}
            onClick={() => handleRemoveWhitelist(record.skill_name)}
          >
            <Trash2 size={14} />
          </Button>
        </Tooltip>
      ),
    },
  ];

  return (
    <>
      <Card className={styles.formCard}>
        <div className={styles.skillScannerConfig}>
          <div className={styles.skillScannerConfigItem}>
            <span className={styles.skillScannerLabel}>
              {t("security.skillScanner.mode")}
            </span>
            <Select
              aria-label={t("security.skillScanner.mode")}
              value={config.mode}
              onChange={handleModeChange}
              disabled={saving}
              style={{ width: 140 }}
              options={[
                {
                  value: "block",
                  label: t("security.skillScanner.modeBlock"),
                },
                { value: "warn", label: t("security.skillScanner.modeWarn") },
                { value: "off", label: t("security.skillScanner.modeOff") },
              ]}
            />
          </div>

          <div className={styles.skillScannerConfigItem}>
            <span className={styles.skillScannerLabel}>
              {t("security.skillScanner.timeout")}
              <InlineHelp>
                {t("security.skillScanner.timeoutTooltip")}
              </InlineHelp>
            </span>
            <InputNumber
              aria-label={t("security.skillScanner.timeout")}
              min={5}
              max={300}
              value={pendingTimeout ?? config.timeout}
              onChange={(v) => setPendingTimeout(v)}
              onBlur={handleTimeoutBlur}
              onPressEnter={handleTimeoutBlur}
              disabled={!enabled || saving}
              style={{ width: 100 }}
            />
          </div>
        </div>
      </Card>

      <Tabs
        className={styles.innerTabs}
        items={[
          {
            key: "scanAlerts",
            label: (
              <span>
                {t("security.skillScanner.scanAlerts.title")}
                {blockedHistory.length > 0 && (
                  <span className={styles.tabBadge}>
                    {blockedHistory.length}
                  </span>
                )}
              </span>
            ),
            children: (
              <div>
                {blockedHistory.length > 0 && (
                  <div className={styles.tabPanelHeader}>
                    <Button size="small" danger onClick={handleClearHistory}>
                      {t("security.skillScanner.scanAlerts.clearAll")}
                    </Button>
                  </div>
                )}
                <Card className={styles.tableCard}>
                  {blockedHistory.length === 0 ? (
                    <div className={styles.emptyState}>
                      <Empty
                        description={
                          <span className={styles.emptyText}>
                            {t("security.skillScanner.scanAlerts.empty")}
                          </span>
                        }
                      />
                    </div>
                  ) : (
                    <Table
                      dataSource={blockedHistory}
                      columns={blockedColumns}
                      rowKey={(_, idx) => String(idx)}
                      pagination={{
                        pageSize: 10,
                        hideOnSinglePage: true,
                        showSizeChanger: false,
                      }}
                      size="small"
                    />
                  )}
                </Card>
              </div>
            ),
          },
          {
            key: "whitelist",
            label: (
              <span>
                {t("security.skillScanner.whitelist.title")}
                {whitelist.length > 0 && (
                  <span className={styles.tabBadge}>{whitelist.length}</span>
                )}
              </span>
            ),
            children: (
              <div>
                <Card className={styles.tableCard}>
                  {whitelist.length === 0 ? (
                    <div className={styles.emptyState}>
                      <Empty
                        description={
                          <span className={styles.emptyText}>
                            {t("security.skillScanner.whitelist.empty")}
                          </span>
                        }
                      />
                    </div>
                  ) : (
                    <Table
                      dataSource={whitelist}
                      columns={whitelistColumns}
                      rowKey="skill_name"
                      pagination={{
                        pageSize: 10,
                        hideOnSinglePage: true,
                        showSizeChanger: false,
                      }}
                      size="small"
                    />
                  )}
                </Card>
              </div>
            ),
          },
        ]}
      />

      <FindingsModal
        findings={findingsModal.findings}
        skillName={findingsModal.skillName}
        open={findingsModal.open}
        onClose={() =>
          setFindingsModal({ open: false, findings: [], skillName: "" })
        }
      />
    </>
  );
}
