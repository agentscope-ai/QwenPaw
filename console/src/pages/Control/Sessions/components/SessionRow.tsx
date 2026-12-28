import { useRef } from "react";
import { Dropdown, Checkbox } from "antd";
import {
  Archive,
  ArchiveRestore,
  ArrowDown,
  ArrowUp,
  Ellipsis,
  ExternalLink,
  Pencil,
  Trash2,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  formatTime,
  type Ordering,
  type Session,
  type SortKey,
} from "./constants";
import type { RenameActions } from "./SessionRename";
import { SessionRename } from "./SessionRename";
import { Channel, SessionDetail } from "./SessionDetail";
import { useRowPress } from "./useRowPress";
import styles from "../index.module.less";

export const timeLabels = {
  archived_at: "sessions.archivedAtColumn",
  updated_at: "sessions.updated",
  created_at: "sessions.created",
} as const;

export function SortMenu({
  archived,
  order,
  change,
  compact,
}: {
  archived: boolean;
  order: Ordering;
  change: (value: Ordering) => void;
  compact: boolean;
}) {
  const { t } = useTranslation();
  const Icon = order.descending ? ArrowDown : ArrowUp;
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <Dropdown
      trigger={["click"]}
      menu={{
        selectedKeys: [order.field, order.descending ? "desc" : "asc"],
        items: [
          ...Object.entries(timeLabels)
            .filter(([k]) => archived || k !== "archived_at")
            .map(([key, l]) => ({ key, label: t(l) })),
          { type: "divider" },
          {
            key: "desc",
            icon: <ArrowDown size={16} />,
            label: t("sessions.newest"),
          },
          {
            key: "asc",
            icon: <ArrowUp size={16} />,
            label: t("sessions.oldest"),
          },
        ],
        onClick: ({ key }) => {
          change(
            key === "desc" || key === "asc"
              ? { ...order, descending: key === "desc" }
              : { ...order, field: key as SortKey },
          );
          trigger.current?.focus();
        },
      }}
    >
      <button
        ref={trigger}
        className={compact ? styles.control : styles.sort}
        aria-label={
          t("sessions.sort") +
          " · " +
          t(timeLabels[order.field]) +
          " · " +
          t(order.descending ? "sessions.newest" : "sessions.oldest")
        }
      >
        {!compact && t(timeLabels[order.field])}
        <Icon size={15} />
        {compact && (
          <span className={styles.optional}>{t("sessions.sort")}</span>
        )}
      </button>
    </Dropdown>
  );
}

export type RowAction = "open" | "edit" | "delete" | "archive" | "restore";

export function SessionRow({
  row,
  hint,
  owner,
  field,
  rename,
  batch,
  compact = false,
  selectionDisabled = false,
  checked,
  blocked,
  failed,
  toggle,
  act,
}: {
  row: Session;
  hint?: string;
  owner: string;
  field: SortKey;
  rename?: RenameActions;
  batch: boolean;
  compact?: boolean;
  selectionDisabled?: boolean;
  checked: boolean;
  blocked: boolean;
  failed: boolean;
  toggle: () => void;
  act: (action: RowAction, trigger: HTMLElement) => void;
}) {
  const { t } = useTranslation();
  const name = row.name || row.id;
  const title = hint ? `${name} · ${hint}` : name;
  const more = useRef<HTMLButtonElement>(null);
  const stamp = formatTime(row[field] ?? null);
  const label = t(row.archived ? "sessions.restore" : "chat.contextMenu.open");
  const press = useRowPress(
    compact && !batch && !blocked && !selectionDisabled && !rename,
    toggle,
  );
  const disabled = blocked && !!row.archived;
  return (
    <div
      className={styles.item}
      {...press}
      data-selected={checked}
      data-editing={!!rename}
      onClick={(event) => {
        if (
          rename ||
          (event.target as HTMLElement).closest(
            "button,label,input,[role=menu]",
          ) ||
          !event.currentTarget.contains(event.target as Node) ||
          window.getSelection()?.toString()
        )
          return;
        if (batch) {
          if (!blocked) {
            event.currentTarget
              .querySelector("input")
              ?.focus({ preventScroll: true });
            toggle();
          }
        } else {
          const opener = event.currentTarget.querySelector<HTMLButtonElement>(
            "." + styles.name,
          );
          opener?.focus({ preventScroll: true });
          opener?.click();
        }
      }}
    >
      <div className={styles.subject}>
        {(!compact || batch) && (
          <Checkbox
            className={styles.check}
            aria-label={t("sessions.selectSession", { name: title })}
            checked={checked}
            disabled={blocked || selectionDisabled}
            onChange={toggle}
          />
        )}
        <div>
          {rename ? (
            <SessionRename name={row.name ?? ""} {...rename} />
          ) : batch ? (
            <span className={styles.name}>{name}</span>
          ) : (
            <SessionDetail row={row} owner={owner} hint={hint} />
          )}
          {hint && <small>{hint}</small>}
          {failed && (
            <small className={styles.failure}>{t("sessions.failed")}</small>
          )}
        </div>
      </div>
      <div className={styles.meta}>
        <Channel channel={row.channel} />
        <time title={stamp} aria-label={t(timeLabels[field]) + " " + stamp}>
          {stamp.replace(/^\d{4}\//, "")}
        </time>
      </div>
      {!batch && !rename && (
        <div className={styles.actions} data-row-actions>
          <button
            disabled={disabled}
            className={styles.primary}
            aria-label={label + " · " + title}
            onClick={(e) =>
              act(row.archived ? "restore" : "open", e.currentTarget)
            }
          >
            {row.archived ? (
              <ArchiveRestore size={16} />
            ) : (
              <ExternalLink size={16} />
            )}
            {label}
          </button>
          <Dropdown
            trigger={["click"]}
            menu={{
              items: [
                !row.archived
                  ? {
                      key: "edit",
                      label: t("chat.contextMenu.rename"),
                      icon: <Pencil size={16} />,
                      disabled: blocked,
                    }
                  : null,
                !row.archived
                  ? {
                      key: "archive",
                      label: t("sessions.archive.action"),
                      icon: <Archive size={16} />,
                      disabled: blocked,
                    }
                  : null,
                !row.archived ? { type: "divider" } : null,
                {
                  key: "delete",
                  label: t("common.delete"),
                  icon: <Trash2 size={16} />,
                  danger: true,
                  disabled: blocked,
                },
              ],
              onClick: ({ key }) => {
                if (more.current) act(key as RowAction, more.current);
              },
            }}
          >
            <button
              ref={more}
              className={styles.more}
              aria-label={t("sessions.more") + " · " + title}
            >
              <Ellipsis size={18} />
            </button>
          </Dropdown>
        </div>
      )}
    </div>
  );
}
