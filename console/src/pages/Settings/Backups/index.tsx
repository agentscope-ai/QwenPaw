import actionPaint from "@/styles/primaryAction.module.less";
/**
 * Backups page — thin assembly layer.
 * Owns the shared data (backup list + agent list) and composes the
 * sub-feature modules (list/, create/, restore/, import/) together.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Spin } from "antd";
import { Plus as PlusOutlined, RefreshCw, TriangleAlert } from "lucide-react";
import { useTranslation } from "react-i18next";
import api, { agentsApi } from "@/api";
import { CollectionPageShell } from "@/components/PageShell";
import type { BackupJobSnapshot, BackupMeta } from "@/api/types/backup";
import type { AgentSummary } from "@/api/types/agents";

import BackupTable from "./list/BackupTable";
import BackupToolbar from "./list/BackupToolbar";
import ImportButton from "./import/ImportButton";
import ImportConflictModal from "./import/ImportConflictModal";
import { useImportFlow } from "./import/useImportFlow";
import BackupTrustDialog from "./trust/BackupTrustDialog";
import CreateBackupModal from "./create/CreateBackupModal";
import SilentBackupModal from "./create/SilentBackupModal";
import PreRestoreConfirmModal from "./restore/PreRestoreConfirmModal";
import RestoreBackupModal from "./restore/RestoreBackupModal";
import { useRestoreFlow } from "./restore/useRestoreFlow";
import styles from "./index.module.less";

export default function BackupsPage() {
  const { t } = useTranslation();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const [backups, setBackups] = useState<BackupMeta[]>([]);
  const [agents, setAgents] = useState<AgentSummary[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [resumeJob, setResumeJob] = useState<BackupJobSnapshot | null>(null);
  const requestIdRef = useRef(0);

  // Refresh only after leaving the restore form so a failed list read
  // cannot unmount a pending decision or discard custom selections.
  const snapshotCreated = useRef(false);
  const restoreTrigger = useRef<HTMLElement | null>(null);
  const content = useRef<HTMLDivElement>(null);
  const focusAfterRefresh = useRef(false);
  useEffect(() => {
    if (loading || !focusAfterRefresh.current || createOpen) return;
    focusAfterRefresh.current = false;
    // A retry may settle after the user has moved to another control.
    if (document.activeElement === document.body) {
      content.current?.querySelector("input")?.focus();
    }
  }, [loading, createOpen]);

  /** Fetches backups and agents in parallel; both are needed before rendering the table. */
  const fetchData = useCallback(async () => {
    const requestId = ++requestIdRef.current;
    const isCurrent = () => requestIdRef.current === requestId;
    focusAfterRefresh.current =
      content.current !== null || focusAfterRefresh.current;
    setLoading(true);
    setError(null);
    try {
      const [backupRes, agentRes, activeJob] = await Promise.all([
        api.listBackups(),
        agentsApi.listAgents(),
        api.getActiveBackupJob(),
      ]);
      if (!isCurrent()) return;
      setBackups(backupRes);
      setAgents(agentRes.agents);
      setResumeJob(activeJob);
      if (activeJob) setCreateOpen(true);
    } catch (reason) {
      if (!isCurrent()) return;
      setBackups([]);
      setAgents([]);
      setResumeJob(null);
      setCreateOpen(false);
      setError(
        reason instanceof Error ? reason : new Error("Failed to load backups"),
      );
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchData();
    return () => {
      requestIdRef.current += 1;
    };
  }, [fetchData]);

  const importFlow = useImportFlow({ onSuccess: fetchData });
  const restoreFlow = useRestoreFlow();

  if (loading) {
    return (
      <CollectionPageShell className={styles.page} title={t("backup.title")}>
        <div
          role="status"
          aria-label={t("common.loading")}
          className={styles.centerState}
        >
          <Spin />
        </div>
      </CollectionPageShell>
    );
  }

  if (error) {
    return (
      <CollectionPageShell className={styles.page} title={t("backup.title")}>
        <div className={styles.centerState} role="alert">
          <TriangleAlert size={28} aria-hidden="true" />
          <span>{t("backup.loadFailed")}</span>
          <Button
            icon={<RefreshCw size="1em" />}
            autoFocus
            onClick={() => {
              focusAfterRefresh.current = true;
              void fetchData();
            }}
          >
            {t("common.retry")}
          </Button>
        </div>
      </CollectionPageShell>
    );
  }

  return (
    <CollectionPageShell
      className={styles.page}
      busy={importFlow.pending || deleting}
      title={t("backup.title")}
      extra={
        <div className={styles.headerRight}>
          <ImportButton
            pending={importFlow.pending}
            onPick={importFlow.handleImport}
          />
          <Button
            type="primary"
            className={actionPaint.primary}
            icon={<PlusOutlined size={16} />}
            onClick={() => {
              setResumeJob(null);
              setCreateOpen(true);
            }}
          >
            {t("backup.create")}
          </Button>
        </div>
      }
    >
      <div ref={content} className={styles.content}>
        <BackupToolbar
          searchQuery={searchQuery}
          onSearchChange={setSearchQuery}
        />
        <BackupTable
          backups={backups}
          searchQuery={searchQuery}
          onRestore={(backup, trigger) => {
            restoreTrigger.current = trigger;
            restoreFlow.handleRestore(backup);
          }}
          onRefresh={fetchData}
          onDeletingChange={setDeleting}
        />
      </div>

      {/* Import flow */}
      <ImportConflictModal
        conflictMeta={importFlow.conflictMeta}
        fileName={importFlow.fileName}
        pending={importFlow.pending}
        failed={importFlow.overwriteFailed}
        onChoice={importFlow.handleConflictChoice}
        onCancel={importFlow.clearConflict}
      />
      <BackupTrustDialog
        action="import"
        open={!!importFlow.trustFileName}
        mode={importFlow.trustMode ?? "foreign"}
        backupName={importFlow.trustFileName ?? undefined}
        confirmLoading={importFlow.trustLoading}
        onConfirm={importFlow.handleTrustConfirm}
        onCancel={importFlow.clearTrust}
      />

      {/* Create flow */}
      <CreateBackupModal
        open={createOpen}
        agents={agents}
        resumeJob={resumeJob}
        onClose={() => {
          setCreateOpen(false);
          setResumeJob(null);
        }}
        onSuccess={fetchData}
      />

      {/* Restore flow */}
      <PreRestoreConfirmModal
        target={restoreFlow.preRestoreConfirmTarget}
        onCancel={restoreFlow.cancelPreRestore}
        onNoBackup={restoreFlow.confirmRestoreWithoutBackup}
        onYesBackup={restoreFlow.confirmRestoreWithBackup}
      />

      <SilentBackupModal
        target={restoreFlow.preRestoreBackupTarget}
        agentIds={agents.map((a) => a.id)}
        onClose={restoreFlow.onPreRestoreBackupClose}
        onSuccess={() => {
          snapshotCreated.current = true;
          restoreFlow.onPreRestoreBackupSuccess();
        }}
      />

      {restoreFlow.restoreTarget && (
        <RestoreBackupModal
          backup={restoreFlow.restoreTarget}
          agents={agents}
          open={!!restoreFlow.restoreTarget}
          onClose={() => {
            restoreFlow.setRestoreTarget(null);
            if (snapshotCreated.current) {
              snapshotCreated.current = false;
              void fetchData();
            } else restoreTrigger.current?.focus();
          }}
          onSuccess={() => {
            snapshotCreated.current = false;
            void fetchData();
          }}
        />
      )}
    </CollectionPageShell>
  );
}
