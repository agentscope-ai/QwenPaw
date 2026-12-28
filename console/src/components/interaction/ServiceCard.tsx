import slot from "./SwitchSlot.module.less";
import { useState, type ReactNode } from "react";
import { Button, Switch } from "antd";
import { ChevronRight, Settings2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { motion, useReducedMotion } from "motion/react";
import InlineHelp from "@/components/InlineHelp";
import { InteractiveCard } from "./InteractiveCard";
import styles from "./ServiceCard.module.less";

export function ServiceCard({
  name,
  compact,
  description,
  metadata,
  enabled,
  onConfigure,
  onToggle,
  actions,
  surfaceId,
  disabled = false,
}: {
  surfaceId?: string;
  name: string;
  compact?: {
    icon: ReactNode;
    source?: string;
    notice?: ReactNode;
    list?: boolean;
  };
  description?: ReactNode;
  metadata?: ReactNode;
  enabled: boolean;
  onConfigure: () => void;
  onToggle: () => Promise<void> | void;
  actions?: ReactNode;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const reducedMotion = useReducedMotion();
  const [pending, setPending] = useState(false);
  const toggle = (
    <Switch
      disabled={disabled}
      checked={enabled}
      loading={pending}
      aria-label={`${t(enabled ? "common.disable" : "common.enable")}: ${name}`}
      onChange={async () => {
        setPending(true);
        try {
          await onToggle();
        } finally {
          setPending(false);
        }
      }}
    />
  );
  if (compact)
    return (
      <motion.div
        className={styles.compact}
        data-list={compact.list || undefined}
        data-service={actions ? true : undefined}
        layoutId={reducedMotion ? undefined : surfaceId}
      >
        <button
          type="button"
          className={styles.configure}
          disabled={disabled}
          onClick={onConfigure}
          aria-label={t("common.configure") + " " + name}
        >
          <span aria-hidden className={styles.glyph}>
            {compact.icon}
          </span>
          <span className={styles.identity}>
            <span className={styles.title}>
              <strong>{name}</strong>
              {compact.source && <small>{compact.source}</small>}
            </span>
            {metadata && <span className={styles.detail}>{metadata}</span>}
          </span>
          {!actions && <ChevronRight aria-hidden size={16} />}
        </button>
        {compact.notice}
        {compact.list && <span className={styles.summary}>{description}</span>}
        <div className={slot.slot}>
          {actions}
          {toggle}
        </div>
      </motion.div>
    );
  return (
    <motion.div
      layout
      transition={{
        layout: reducedMotion
          ? { duration: 0 }
          : { type: "spring", stiffness: 340, damping: 36 },
      }}
    >
      <InteractiveCard
        tilt={0}
        layoutId={reducedMotion ? undefined : surfaceId}
        style={{ borderRadius: 20 }}
        className={styles.card}
        onClick={(event) => {
          if (
            !(event.target instanceof Element) ||
            event.target.closest(
              'button, a, input, [role="button"], [role="switch"]',
            )
          )
            return;
          if (!disabled) onConfigure();
        }}
      >
        <div className={styles.heading}>
          <h3>
            <button type="button" disabled={disabled} onClick={onConfigure}>
              {name}
            </button>
          </h3>
          {description && <InlineHelp>{description}</InlineHelp>}
        </div>
        <div className={styles.metadata}>{metadata}</div>
        <div className={styles.actions}>
          <Button
            disabled={disabled}
            type="text"
            icon={<Settings2 size={16} />}
            onClick={onConfigure}
          >
            {t("common.configure")}
          </Button>
          <div className={styles.trailing}>
            {actions}
            {toggle}{" "}
          </div>
        </div>
      </InteractiveCard>
    </motion.div>
  );
}
