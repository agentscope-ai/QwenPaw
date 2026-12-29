import { createPortal } from "react-dom";
import { useState, useEffect, useMemo, useRef, type ReactNode } from "react";
import {
  Button,
  Popconfirm as Confirmation,
  type PopconfirmProps,
  Table,
  Typography,
} from "antd";
import { ChevronDown, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CopyableValue } from "./CopyableValue";
import { SearchField } from "./SearchField";
import styles from "./AccessRecords.module.less";

// A sheet listens in capture. Dismiss only its innermost confirmation.
export function AccessConfirm({
  onOpenChange,
  description,
  ...props
}: PopconfirmProps) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const escape = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    };
    window.addEventListener("keydown", escape, true);
    return () => window.removeEventListener("keydown", escape, true);
  }, [open]);
  return (
    <Confirmation
      {...props}
      description={
        <div className={styles.targets}>{description as ReactNode}</div>
      }
      open={open}
      onOpenChange={(v, e) => {
        if (v) trigger.current = document.activeElement as HTMLElement;
        setOpen(v);
        onOpenChange?.(v, e);
      }}
    />
  );
}

type Identity = {
  name: string;
  source: string;
  id: string;
  remark: string;
  timestamp?: number;
  subject?: string;
  preview?: string;
  onName?: (value: string) => void;
  onRemark?: (value: string) => void;
};
type Action = "approve" | "deny" | "dismiss";
export function Decisions({
  run,
  busy,
  mail,
  target,
  count,
  guard,
}: {
  run: (action: Action) => void;
  busy: boolean;
  mail?: boolean;
  target: string;
  count?: number;
  guard?: () => boolean;
}) {
  const { t } = useTranslation();
  const labels = mail
    ? ["inbox.approveSender", "inbox.deny", "inbox.dismiss"]
    : ["channels.approve", "channels.deny", "channels.dismiss"];
  const batch = mail
    ? ["inbox.batchApprove", "inbox.batchDeny", "inbox.batchDismiss"]
    : ["channels.batchApprove", "channels.batchDeny", "channels.batchDismiss"];
  return (
    <>
      {(["approve", "deny", "dismiss"] as const).map((action, i) => {
        const label = t((count ? batch : labels)[i]);
        const direct = !count && action === "approve";
        const button = (
          <Button
            key={action}
            aria-label={label}
            type="text"
            className={i === 0 ? styles.allow : undefined}
            danger={i === 1}
            loading={busy}
            onClick={direct ? () => run(action) : undefined}
          >
            {count ? (
              t(["inbox.approveSender", "inbox.deny", "inbox.dismiss"][i])
            ) : mail || i === 2 ? (
              label
            ) : (
              <span>
                <span className={styles.longLabel}>{label}</span>
                <span className={styles.shortLabel}>
                  {t(i === 0 ? "inbox.approveSender" : "inbox.deny")}
                </span>
              </span>
            )}
          </Button>
        );
        return direct ? (
          button
        ) : (
          <AccessConfirm
            key={action}
            title={label}
            description={target}
            onConfirm={() => run(action)}
            okButtonProps={{ danger: i === 1 }}
            okText={t(
              [
                "confirmation.approveSelected",
                "confirmation.blockSelected",
                "confirmation.dismissSelected",
              ][i],
            )}
            disabled={busy}
            onOpenChange={(v) => {
              if (v) guard?.();
            }}
          >
            {button}
          </AccessConfirm>
        );
      })}
    </>
  );
}

function RecordLine({
  data,
  children,
  mail,
}: {
  data: Identity;
  children: ReactNode;
  mail?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const {
    name,
    source,
    id,
    remark,
    subject,
    preview,
    timestamp,
    onName,
    onRemark,
  } = data;
  const title = name && name !== "-" ? name : "—";
  const date = timestamp
    ? new Date(timestamp * 1000).toLocaleString(i18n?.language, {
        dateStyle: "short",
        timeStyle: "short",
      })
    : "";
  const more = t("approval.details");
  return (
    <div className={styles.record}>
      <div className={styles.identity}>
        <div className={styles.name}>
          <strong>{title}</strong>
          <span>{source}</span>
        </div>
        <CopyableValue
          value={id}
          label={t(mail ? "inbox.senderAddress" : "channels.userId")}
        />
      </div>
      <div className={styles.summary} data-open={expanded}>
        {(subject || preview) && <div>{subject || preview}</div>}
        <span>
          {[date, remark].filter(Boolean).join(" · ") ||
            (!preview && !subject ? "—" : null)}
        </span>
      </div>
      <div className={styles.actions}>
        <Button
          type="text"
          aria-expanded={expanded}
          aria-label={more + " · " + id}
          onClick={() => setExpanded(!expanded)}
          icon={
            <ChevronDown
              size={16}
              style={{ transform: expanded ? "rotate(180deg)" : undefined }}
            />
          }
        />
        {children}
      </div>
      {expanded && (
        <div className={styles.more}>
          {subject && preview && (
            <div>
              <small>{t("inbox.bodyPreview")}</small>
              {preview}
            </div>
          )}
          {onName && (
            <div data-field="username">
              <small>{t("channels.username")}</small>
              <Typography.Text editable={{ text: name, onChange: onName }}>
                {title}
              </Typography.Text>
            </div>
          )}
          <div data-field="remark">
            <small>{t("channels.remark")}</small>
            <Typography.Text
              editable={onRemark ? { text: remark, onChange: onRemark } : false}
            >
              {remark || "—"}
            </Typography.Text>
          </div>
        </div>
      )}
    </div>
  );
}

export function AccessRecords<T extends object>({
  slot,
  rows,
  identify,
  describe,
  actions,
  filter,
  add,
  selection,
  setSelection,
  batch,
  loading,
  empty,
  mail,
  busy,
}: {
  slot: HTMLElement | null;
  rows: T[];
  identify: (r: T) => string;
  describe: (r: T) => Identity;
  actions: (r: T) => ReactNode;
  filter: ReactNode;
  add?: ReactNode;
  selection: React.Key[];
  setSelection: (s: string[]) => void;
  batch: ReactNode;
  loading: boolean;
  empty?: string;
  mail?: boolean;
  busy?: boolean;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const term = query.trim().toLocaleLowerCase();
  const items = useMemo(
    () =>
      term
        ? rows.filter((r) => {
            const v = describe(r);
            return [
              v.name,
              v.id,
              v.source,
              v.remark,
              v.subject,
              v.preview,
            ].some((s) => s?.toLocaleLowerCase().includes(term));
          })
        : rows,
    [term, rows, describe],
  );
  const clear = () => setSelection([]);
  const visible = useMemo(
    () => new Set(items.map(identify)),
    [items, identify],
  );
  useEffect(() => {
    if (selection.some((key) => !visible.has(String(key))))
      setSelection(selection.map(String).filter((key) => visible.has(key)));
  }, [visible, selection, setSelection]);
  const all =
    items.length > 0 &&
    selection.length === items.length &&
    selection.every((k) => visible.has(String(k)));
  return (
    <div className={styles.scope}>
      <div className={styles.toolbar}>
        {filter}
        <SearchField
          mode="instant"
          value={query}
          onChange={(v) => {
            setQuery(v);
            clear();
          }}
          placeholder={t("common.search")}
        />
        {add}
        {slot &&
          createPortal(
            <Button
              type="text"
              disabled={busy || loading || !items.length}
              onClick={() => setSelection(all ? [] : items.map(identify))}
            >
              {t(all ? "skills.clearSelection" : "settingsCenter.selectAll")}
            </Button>,
            slot,
          )}
      </div>
      <Table<T>
        dataSource={items}
        rowKey={identify}
        showHeader={false}
        tableLayout="fixed"
        columns={[
          {
            key: "record",
            render: (_, r) => (
              <RecordLine mail={mail} data={describe(r)}>
                {actions(r)}
              </RecordLine>
            ),
          },
        ]}
        rowSelection={{
          columnWidth: 44,
          renderCell: (_, r, __, node) => {
            const data = describe(r);
            return (
              <span className={styles.pick}>
                {!selection.length && (
                  <span aria-hidden className={styles.avatar}>
                    {Array.from(
                      data.name && data.name !== "-" ? data.name : data.id,
                    )
                      .slice(0, 2)
                      .join("")}
                  </span>
                )}
                {node}
              </span>
            );
          },
          selectedRowKeys: selection,
          onChange: (keys) => setSelection(keys.map(String)),
          getCheckboxProps: (r) => ({
            disabled: busy,
            "aria-label": describe(r).source + " · " + describe(r).id,
          }),
        }}
        loading={loading}
        size="small"
        pagination={{
          pageSize: 10,
          showSizeChanger: false,
          hideOnSinglePage: true,
        }}
        locale={term || !empty ? undefined : { emptyText: empty }}
      />
      {selection.length > 0 && (
        <div className={styles.batch}>
          <span>
            {t("channels.selectedCount", { count: selection.length })}
          </span>
          <Button
            type="text"
            aria-label={t("skills.clearSelection")}
            icon={<X size={16} />}
            onClick={clear}
            disabled={busy}
          />
          {batch}
        </div>
      )}
    </div>
  );
}
