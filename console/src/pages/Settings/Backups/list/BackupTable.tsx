/**
 * Renders the paginated backup list with inline Restore / Export / Delete actions.
 * Accepts the full backup list and a searchQuery; filtering is done in-component
 * via useMemo so the parent doesn't need to maintain a filtered copy.
 *
 * Export shows a danger-confirmation modal before downloading the zip.
 * Delete calls the API directly and triggers onRefresh on success.
 * Restore delegates to the parent via onRestore (handled by useRestoreFlow).
 */
import { useEffect, useMemo, useState } from "react";
import {
  Button,
  Card,
  Empty,
  Modal,
  Pagination,
  Table,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useTranslation } from "react-i18next";
import dayjs from "dayjs";
import relativeTime from "dayjs/plugin/relativeTime";
import api from "@/api";
import { useAppMessage } from "@/hooks/useAppMessage";
import type { BackupMeta } from "@/api/types/backup";
import { DeleteAction } from "@/components/interaction/DeleteAction";
import ScopeTags from "./ScopeTags";
import styles from "./BackupTable.module.less";

dayjs.extend(relativeTime);

// Backups are created manually, so total count stays low (typically < 100).
// Loading all at once and paginating client-side avoids backend complexity.
const PAGE_SIZE = 10;

interface Props {
  backups: BackupMeta[];
  searchQuery: string;
  onRestore: (backup: BackupMeta) => void;
  onRefresh: () => void;
}

export default function BackupTable({
  backups,
  searchQuery,
  onRestore,
  onRefresh,
}: Props) {
  const { t } = useTranslation();
  const { message } = useAppMessage();

  // Filter is applied to the full in-memory list so search covers all pages, not just the current one.
  const filteredBackups = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return backups;
    return backups.filter(
      (s) => s.name.toLowerCase().includes(q) || s.id.toLowerCase().includes(q),
    );
  }, [backups, searchQuery]);

  const [page, setPage] = useState(1);

  // Keep mobile cards sorted by created time (desc) to match the desktop table default.
  const sortedFilteredBackups = useMemo(() => {
    return [...filteredBackups].sort(
      (a, b) => dayjs(b.created_at).unix() - dayjs(a.created_at).unix(),
    );
  }, [filteredBackups]);

  useEffect(() => {
    setPage(1);
  }, [searchQuery]);

  const totalBackups = sortedFilteredBackups.length;
  const maxPage = Math.max(1, Math.ceil(totalBackups / PAGE_SIZE));
  const currentPage = Math.min(page, maxPage);
  const startIndex = (currentPage - 1) * PAGE_SIZE;
  const paginatedBackups = sortedFilteredBackups.slice(
    startIndex,
    startIndex + PAGE_SIZE,
  );

  /** Deletes a single backup by ID and refreshes the list on success. */
  const handleDelete = async (id: string) => {
    const result = await api.deleteBackups([id]);
    if (!result.deleted.includes(id)) {
      throw new Error(result.failed.find((entry) => entry.id === id)?.reason);
    }
    message.success(t("backup.deleteSuccess"));
    onRefresh();
  };

  const renderDeleteAction = (backup: BackupMeta) => (
    <DeleteAction
      label={t("backup.deleteConfirm", { name: backup.name, id: backup.id })}
      title={t("backup.deleteTitle")}
      description={
        <div className={styles.deleteSubject}>
          <strong>{backup.name}</strong>{" "}
          <span className={styles.deleteId}>({backup.id})</span>
        </div>
      }
      warning={t("backup.deleteWarning")}
      confirmText={t("confirmation.deleteBackup")}
      onConfirm={() => handleDelete(backup.id)}
    />
  );

  /**
   * Shows a danger-confirmation modal warning the user about sensitive data
   * before triggering the zip download via the API.
   */
  const handleExport = (backup: BackupMeta) => {
    Modal.confirm({
      title: t("backup.exportWarningTitle"),
      content: t("backup.exportWarningContent"),
      okText: t("confirmation.exportBackup"),
      cancelText: t("common.cancel"),
      okButtonProps: { danger: true },
      autoFocusButton: "cancel",
      centered: true,
      onOk: async () => {
        try {
          await api.exportBackup(backup.id, backup.name);
        } catch {
          message.error(t("backup.exportFailed"));
        }
      },
    });
  };

  const columns: ColumnsType<BackupMeta> = [
    {
      title: "ID",
      dataIndex: "id",
      key: "id",
      width: 300,
      render: (id: string) => <span className={styles.idCell}>{id}</span>,
    },
    {
      title: t("backup.name"),
      dataIndex: "name",
      key: "name",
      ellipsis: true,
    },
    {
      title: t("backup.scopeSummary"),
      key: "scope",
      width: 320,
      render: (_, record) => (
        <ScopeTags scope={record.scope} agentCount={record.agent_count} />
      ),
    },
    {
      title: t("backup.descriptionLabel"),
      dataIndex: "description",
      key: "description",
      ellipsis: true,
    },
    {
      title: t("backup.createdAt"),
      dataIndex: "created_at",
      key: "created_at",
      width: 160,
      render: (val: string) => (
        <Tooltip title={dayjs(val).format("YYYY-MM-DD HH:mm:ss")}>
          {dayjs(val).fromNow()}
        </Tooltip>
      ),
      sorter: (a, b) => dayjs(a.created_at).unix() - dayjs(b.created_at).unix(),
      defaultSortOrder: "descend",
    },
    {
      title: t("common.actions"),
      key: "actions",
      width: 200,
      render: (_, record) => (
        <span className={styles.actions}>
          <Button type="link" size="small" onClick={() => onRestore(record)}>
            {t("backup.restore")}
          </Button>
          <Button type="link" size="small" onClick={() => handleExport(record)}>
            {t("backup.export")}
          </Button>
          {renderDeleteAction(record)}
        </span>
      ),
    },
  ];

  const renderMobileCard = (backup: BackupMeta) => (
    <Card
      key={backup.id}
      className={styles.mobileCard}
      size="small"
      title={
        <div className={styles.mobileCardHeader}>
          <Typography.Text
            ellipsis={{ tooltip: true }}
            className={styles.mobileId}
          >
            {backup.id}
          </Typography.Text>
          <span className={styles.mobileTime}>
            {dayjs(backup.created_at).format("YYYY-MM-DD HH:mm")}
          </span>
        </div>
      }
    >
      <div className={styles.mobileRow}>
        <span className={styles.mobileLabel}>{t("backup.name")}</span>
        <Typography.Text
          ellipsis={{ tooltip: true }}
          className={styles.mobileValue}
        >
          {backup.name}
        </Typography.Text>
      </div>
      {backup.description ? (
        <div className={styles.mobileRow}>
          <span className={styles.mobileLabel}>
            {t("backup.descriptionLabel")}
          </span>
          <Typography.Text
            ellipsis={{ tooltip: true }}
            className={styles.mobileValue}
          >
            {backup.description}
          </Typography.Text>
        </div>
      ) : null}
      <div className={styles.mobileRow}>
        <span className={styles.mobileLabel}>{t("backup.scopeSummary")}</span>
        <ScopeTags
          scope={backup.scope}
          agentCount={backup.agent_count}
          compact
        />
      </div>
      <div className={styles.mobileActions}>
        <Button
          type="primary"
          size="small"
          ghost
          onClick={() => onRestore(backup)}
        >
          {t("backup.restore")}
        </Button>
        <Button size="small" onClick={() => handleExport(backup)}>
          {t("backup.export")}
        </Button>
        {renderDeleteAction(backup)}
      </div>
    </Card>
  );

  return (
    <>
      <Card className={styles.tableCard}>
        {backups.length === 0 ? (
          <Empty
            description={t("backup.noBackups")}
            style={{ padding: "40px 0" }}
          />
        ) : (
          <Table<BackupMeta>
            rowKey="id"
            dataSource={filteredBackups}
            columns={columns}
            size="middle"
            pagination={{
              pageSize: PAGE_SIZE,
              showSizeChanger: true,
              showTotal: (total) => t("backup.total", { count: total }),
              pageSizeOptions: ["10", "20", "50"],
            }}
          />
        )}
      </Card>
      <div className={styles.mobileCards}>
        {totalBackups === 0 ? (
          <Empty
            description={t("backup.noBackups")}
            style={{ padding: "40px 0" }}
          />
        ) : (
          <>
            {paginatedBackups.map(renderMobileCard)}
            <div className={styles.mobilePagination}>
              <Pagination
                current={currentPage}
                pageSize={PAGE_SIZE}
                total={totalBackups}
                size="small"
                simple
                onChange={(p) => setPage(p)}
              />
            </div>
          </>
        )}
      </div>
    </>
  );
}
