import { CopyableValue } from "@/components/interaction/CopyableValue";
import { DetailDescription } from "@/components/interaction/DetailDescription";
import detail from "@/components/interaction/RecordDetail.module.less";
import { useEffect, useState, useRef, useMemo } from "react";
import { Button, Dropdown, Empty, Grid, Pagination } from "antd";
import {
  ChevronRight,
  Ellipsis,
  ArrowDown,
  ArrowUp,
  LockKeyhole,
  Trash2,
  Download,
} from "lucide-react";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import { ActionConfirmation } from "@/components/interaction/ActionConfirmation";
import { useTranslation } from "react-i18next";
import dayjs from "dayjs";
import relativeTime from "dayjs/plugin/relativeTime";
import api from "@/api";
import { useAppMessage } from "@/hooks/useAppMessage";
import type { BackupMeta } from "@/api/types/backup";

import styles from "./BackupTable.module.less";

dayjs.extend(relativeTime);

// Backups are created manually, so total count stays low (typically < 100).
// Loading all at once and paginating client-side avoids backend complexity.
const PAGE_SIZE = 10;

interface Props {
  backups: BackupMeta[];
  searchQuery: string;
  onRestore: (backup: BackupMeta, trigger: HTMLElement) => void;
  onRefresh: () => void;
  onDeletingChange?: (pending: boolean) => void;
}

type Decision = {
  action: string;
  backup: BackupMeta;
  trigger: HTMLElement | null;
};

export default function BackupTable({
  backups,
  searchQuery,
  onRestore,
  onRefresh,
  onDeletingChange,
}: Props) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const compact = !Grid.useBreakpoint().md;
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(PAGE_SIZE);
  const [descending, setDescending] = useState(true);
  const [decision, setDecision] = useState<Decision | null>(null);
  const [busy, setBusy] = useState(false);
  const dismissed = useRef(false);
  const [failed, setFailed] = useState(false);
  const triggers = useRef(new Map<string, HTMLElement>());
  const directory = useRef<HTMLDivElement>(null);
  useEffect(() => setPage(1), [searchQuery]);
  const names = useMemo(() => {
    const counts = new Map<string, number>();
    for (const { name } of backups)
      counts.set(name, (counts.get(name) ?? 0) + 1);
    return counts;
  }, [backups]);
  const list = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return backups
      .filter((row) =>
        [row.name, row.id].some((value) => value.toLowerCase().includes(query)),
      )
      .sort(
        (a, b) =>
          (Date.parse(b.created_at) - Date.parse(a.created_at)) *
          (descending ? 1 : -1),
      );
  }, [backups, searchQuery, descending]);
  const limit = compact ? PAGE_SIZE : size;
  const current = Math.min(page, Math.ceil(list.length / limit) || 1);
  const deleting = decision?.action === "delete";
  function close() {
    setDecision(null);
    setFailed(false);
    decision?.trigger?.focus({ preventScroll: true });
  }
  async function apply() {
    if (!decision || busy) return;
    const { id, name } = decision.backup;
    dismissed.current = false;
    setBusy(true);
    setFailed(false);
    try {
      if (deleting) {
        onDeletingChange?.(true);
        const result = await api.deleteBackups([id]);
        if (!result.deleted.includes(id)) throw new Error("Deletion failed");
        message.success(t("backup.deleteSuccess"));
        onRefresh();
      } else await api.exportBackup(id, name);
      if (!dismissed.current) close();
    } catch {
      if (dismissed.current)
        message.error(
          t(deleting ? "confirmation.deleteFailed" : "backup.exportFailed"),
        );
      else setFailed(true);
    } finally {
      if (deleting) onDeletingChange?.(false);
      setBusy(false);
    }
  }
  if (!list.length)
    return (
      <Empty
        className={styles.empty}
        description={
          backups.length ? t("backup.noMatch") : t("backup.noBackups")
        }
      />
    );
  return (
    <>
      <div ref={directory} className={styles.directory}>
        {!compact && (
          <div className={`${styles.line} ${styles.headings}`}>
            <span>{t("backup.name")}</span>
            <span>{t("backup.scopeSummary")}</span>
            <button
              type="button"
              aria-pressed={descending}
              onClick={() => {
                setDescending(!descending);
                setPage(1);
              }}
            >
              {t("backup.createdAt")}{" "}
              {descending ? <ArrowDown size={14} /> : <ArrowUp size={14} />}
            </button>
            <span>{t("common.actions")}</span>
          </div>
        )}
        {list.slice((current - 1) * limit, current * limit).map((backup) => {
          const {
            scope,
            name,
            id,
            agent_count,
            created_at,
            accepted_via_trust,
          } = backup;
          const summary = [
            scope.include_agents && t("backup.agents", { count: agent_count }),
            scope.include_global_config && t("backup.globalConfig"),
            scope.include_skill_pool && t("backup.skillPool"),
          ]
            .filter(Boolean)
            .join(" · ");
          const duplicate = (names.get(name) ?? 0) > 1;
          const identity = duplicate ? name + " (" + id + ")" : name;
          return (
            <article key={id} className={styles.line} aria-label={identity}>
              <div className={styles.identity}>
                <ResponsiveDetail
                  compact={compact}
                  title={name}
                  triggerClassName={styles.name}
                  triggerTitle={t("backup.details") + " · " + identity}
                  placement="right"
                  bodyClassName={detail.body}
                  trigger={
                    <>
                      <span>{name}</span>
                      <ChevronRight size={14} />
                    </>
                  }
                >
                  {backup.description?.trim() && (
                    <DetailDescription>{backup.description}</DetailDescription>
                  )}
                  <dl>
                    <div>
                      <dt>{t("backup.createdAt")}</dt>
                      <dd>
                        <time dateTime={created_at}>
                          {dayjs(created_at).format("YYYY-MM-DD HH:mm:ss")}
                        </time>
                        <br />
                        <span className={detail.relative}>
                          {dayjs(created_at).fromNow()}
                        </span>
                      </dd>
                    </div>
                    <div>
                      <dt>{t("backup.scopeSummary")}</dt>
                      <dd>
                        {summary}
                        {scope.include_secrets && (
                          <span className={detail.warning}>
                            <LockKeyhole size={14} aria-hidden />
                            {t("backup.scopeSecrets")}
                          </span>
                        )}
                        {!summary && !scope.include_secrets && "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>{t("skills.source")}</dt>
                      <dd>
                        {t(
                          accepted_via_trust === false
                            ? "backup.trustLocalBanner"
                            : accepted_via_trust
                            ? "backup.manualTrust"
                            : "backup.unverified",
                        )}
                      </dd>
                    </div>
                  </dl>
                  <dl>
                    <div>
                      <dt>ID</dt>
                      <dd>
                        <CopyableValue label="ID" value={id} />
                      </dd>
                    </div>
                  </dl>
                </ResponsiveDetail>
                {duplicate && <code>{id}</code>}
                {accepted_via_trust !== false && (
                  <small>
                    {t(
                      accepted_via_trust
                        ? "backup.manualTrust"
                        : "backup.unverified",
                    )}
                  </small>
                )}
              </div>
              <div className={styles.scope}>
                {summary}
                {scope.include_secrets && (
                  <span>
                    <LockKeyhole size={13} />
                    {t("backup.secrets")}
                  </span>
                )}
              </div>
              <time dateTime={created_at}>
                {dayjs(created_at).format("YYYY-MM-DD HH:mm")}
              </time>
              <div className={styles.acts}>
                <Button
                  type="text"
                  onClick={(event) => onRestore(backup, event.currentTarget)}
                >
                  {t("backup.restore")}
                </Button>
                <Dropdown
                  disabled={busy}
                  onOpenChange={(open, info) => {
                    if (!open && info.source === "trigger")
                      triggers.current.get(id)?.focus({ preventScroll: true });
                  }}
                  autoFocus
                  trigger={["click"]}
                  menu={{
                    items: [
                      {
                        key: "export",
                        icon: <Download size={15} />,
                        label: t("backup.export"),
                      },
                      {
                        key: "delete",
                        danger: true,
                        icon: <Trash2 size={15} />,
                        label: t("backup.delete"),
                      },
                    ],
                    onClick: ({ key }) =>
                      setDecision({
                        action: key,
                        backup,
                        trigger: triggers.current.get(id) ?? null,
                      }),
                  }}
                >
                  <Button
                    ref={(node) => {
                      if (node) triggers.current.set(id, node);
                      else triggers.current.delete(id);
                    }}
                    type="text"
                    aria-label={t("common.actions") + " · " + identity}
                    icon={<Ellipsis size={18} />}
                  />
                </Dropdown>
              </div>
            </article>
          );
        })}
      </div>
      <footer className={styles.footer}>
        {t("backup.total", { count: list.length })}
        <Pagination
          current={current}
          simple={compact}
          pageSize={limit}
          pageSizeOptions={[10, 20, 50]}
          showSizeChanger={!compact}
          total={list.length}
          onChange={(next, n) => {
            setPage(next);
            if (!compact) setSize(n);
            directory.current?.parentElement?.scrollTo?.(0, 0);
          }}
        />
      </footer>
      {decision && (
        <ActionConfirmation
          title={t(
            deleting ? "backup.deleteTitle" : "backup.exportWarningTitle",
          )}
          confirmLabel={t(
            deleting
              ? "confirmation.deleteBackup"
              : "confirmation.exportBackup",
          )}
          danger
          busy={busy}
          onClose={() => {
            dismissed.current = true;
            close();
          }}
          onConfirm={apply}
        >
          <div className={styles.subject}>
            <strong>{decision.backup.name}</strong>
            <code>({decision.backup.id})</code>
            <p>
              {t(
                deleting
                  ? "backup.deleteWarning"
                  : "backup.exportWarningContent",
              )}
            </p>
            {failed && (
              <p role="alert">
                {t(
                  deleting
                    ? "confirmation.deleteFailed"
                    : "backup.exportFailed",
                )}
              </p>
            )}
          </div>
        </ActionConfirmation>
      )}
    </>
  );
}
