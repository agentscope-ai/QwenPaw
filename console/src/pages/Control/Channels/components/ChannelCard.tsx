import { useTranslation } from "react-i18next";
import React from "react";
import { ChevronRight } from "lucide-react";
import { ChannelIcon } from "./ChannelIcon";
import { getChannelLabel, type ChannelKey } from "./constants";
import styles from "../index.module.less";

interface ChannelCardProps {
  channelKey: ChannelKey;
  isBuiltin: boolean;
  config: Record<string, unknown>;
  onClick: React.MouseEventHandler<HTMLButtonElement>;
  iconUrl?: string;
}

export const ChannelCard = React.memo(function ChannelCard({
  channelKey,
  config,
  isBuiltin,
  onClick,
  iconUrl,
}: ChannelCardProps) {
  const { t } = useTranslation();
  const label = getChannelLabel(channelKey, t);
  const botPrefix =
    typeof config.bot_prefix === "string" ? config.bot_prefix : "";
  return (
    <button
      type="button"
      data-press
      onClick={onClick}
      className={styles.channelCard}
      aria-label={label}
      aria-haspopup="dialog"
    >
      <span className={styles.iconPad} aria-hidden>
        <ChannelIcon channelKey={channelKey} size={28} iconUrl={iconUrl} />
      </span>
      <span className={styles.identity}>
        <span className={styles.cardTitle}>{label}</span>
        <span className={styles.statusText}>
          {t(isBuiltin ? "channels.builtin" : "channels.custom")}
        </span>
        {botPrefix && (
          <span className={styles.prefix}>
            {t("channels.botPrefix")}: {botPrefix}
          </span>
        )}
      </span>
      <span className={styles.configureAction}>
        <ChevronRight size={16} aria-hidden />
      </span>
    </button>
  );
});
