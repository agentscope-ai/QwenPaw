import { Tag, Avatar, Checkbox } from "antd";
import {
  MessageCircle,
  Hash,
  Send,
  MessageSquare,
  Mail,
  RefreshCw,
  Trash2,
  Brain,
  Clock3,
  HeartPulse,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PushMessage } from "../types";
import { COMMUNITY_EVENT_LABEL_KEYS } from "../utils/community";
import { IconButton } from "@/components/interaction/IconButton";
import { useRowPress } from "../../Control/Sessions/components/useRowPress";
import { normalizeDetailTaskName } from "../utils/traceUtils";
import { MessageTime } from "./MessageTime";
import styles from "./PushMessageCard.module.less";

interface PushMessageCardProps {
  message: PushMessage;
  onView: (id: string) => void;
  onDelete: (id: string, trigger: HTMLButtonElement) => void;
  selecting?: boolean;
  busy?: boolean;
  reviewing?: boolean;
  compact?: boolean;
  sourceLabel?: string;
  selected?: boolean;
  onSelectChange?: (id: string, checked: boolean) => void;
}

const CHANNEL_ICONS = {
  wechat: MessageCircle,
  slack: Hash,
  telegram: Send,
  discord: MessageSquare,
  email: Mail,
  memory: Brain,
  heartbeat: MessageCircle,
  skill: RefreshCw,
  community: MessageSquare,
};

export function PushMessageCard({
  message,
  onView,
  onDelete,
  selected = false,
  selecting = false,
  busy = false,
  reviewing = false,
  compact = false,
  sourceLabel,
  onSelectChange,
}: PushMessageCardProps) {
  const { t } = useTranslation();
  const source = message.metadata?.sourceType?.toLowerCase();
  const community = source === "community";
  const Icon =
    source === "cron"
      ? Clock3
      : source === "heartbeat"
      ? HeartPulse
      : CHANNEL_ICONS[message.channelType];
  const name =
    source === "cron" && message.title
      ? normalizeDetailTaskName(message.title)
      : message.title;
  const title = source === "cron" ? t("inbox.pushCronHeader", { name }) : name;
  const priority = message.metadata?.priority;
  const toggle = () => onSelectChange?.(message.id, !selected);
  const press = useRowPress(!!onSelectChange && !busy && !selecting, toggle);
  const activate = () => (selecting ? toggle() : onView(message.id));
  const time = (
    <MessageTime message={message} compact={compact} selecting={selecting} />
  );
  return (
    <article
      {...press}
      className={[
        styles.row,
        selected && styles.selected,
        selecting && styles.selecting,
      ]
        .filter(Boolean)
        .join(" ")}
      onClick={(e) => {
        if (e.target === e.currentTarget) activate();
      }}
    >
      {onSelectChange && (
        <Checkbox
          className={styles.check}
          checked={selected}
          disabled={busy}
          aria-label={t("inbox.selectMessage", { name: title })}
          onChange={(e) => onSelectChange(message.id, e.target.checked)}
        />
      )}
      <button
        type="button"
        className={[styles.open, !message.read && styles.unread]
          .filter(Boolean)
          .join(" ")}
        data-inbox-message={message.id}
        aria-pressed={selecting ? selected : undefined}
        onClick={activate}
      >
        <span className={styles.symbol}>
          {community && message.sender.avatarUrl ? (
            <Avatar
              src={message.sender.avatarUrl}
              size="small"
              icon={<Icon size={16} />}
            />
          ) : (
            <Icon size={18} aria-hidden />
          )}
          {!message.read && (
            <span
              role="img"
              aria-label={t("inbox.unread")}
              className={styles.unreadDot}
            />
          )}
        </span>
        <span className={styles.copy}>
          <span className={styles.title} title={title}>
            {name || title}
          </span>
          <span className={styles.meta}>
            <span>{sourceLabel || message.channelName}</span>
            <span
              title={t("inbox.fromSender", { name: message.sender.username })}
            >
              {message.sender.username}
            </span>
            {community && (
              <span>
                {t(
                  COMMUNITY_EVENT_LABEL_KEYS[
                    message.metadata?.eventType || ""
                  ] || "communityInbox.notification",
                )}
              </span>
            )}
            {priority && priority !== "normal" && (
              <Tag color={priority === "urgent" ? "error" : "warning"}>
                {priority.toUpperCase()}
              </Tag>
            )}
          </span>
          <span
            className={
              message.metadata?.status === "timeout"
                ? styles.warning
                : styles.body
            }
          >
            {message.content}
          </span>
        </span>
        {selecting && time}
      </button>
      {!selecting && (
        <>
          {time}
          <IconButton
            data-row-actions=""
            className={styles.remove}
            type="text"
            icon={Trash2}
            label={t("common.delete") + " " + title}
            tooltip={
              reviewing ||
              compact ||
              !window.matchMedia?.("(hover:hover) and (pointer:fine)").matches
                ? null
                : undefined
            }
            disabled={busy}
            onClick={(e) =>
              onDelete(message.id, e.currentTarget as HTMLButtonElement)
            }
          />
        </>
      )}
    </article>
  );
}
