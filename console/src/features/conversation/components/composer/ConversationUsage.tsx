import { useId, useLayoutEffect, useRef, useState } from "react";
import { Button, Popover } from "antd";
import { Gauge } from "lucide-react";
import { useTranslation } from "react-i18next";
import { formatCompact } from "../../../../utils/formatNumber";
import { cacheHitRate, formatPercent } from "../../../../utils/cacheUsage";
import type { TurnUsageSnapshot } from "../../../../utils/turnUsageSnapshot";

import {
  ContextUsageMetrics,
  FusionUsageDial,
} from "../../../../components/ContextUsageMetrics";
import styles from "./ConversationUsage.module.less";

/** Presentation only: usage belongs to the explicitly scoped conversation. */
export function ConversationUsage({
  compact = false,
  snapshot,
  disabled,
  onCommand,
  maxInputLength,
}: {
  compact?: boolean;
  snapshot: TurnUsageSnapshot | null | undefined;
  disabled?: boolean;
  onCommand?: (command: "/compact" | "/new") => void;
  maxInputLength?: number | null;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  const limit =
    maxInputLength === undefined
      ? snapshot?.context_usage?.max_input_length
      : maxInputLength;
  const label = t("models.maxInputLengthLabel");
  const capacity =
    limit && Number.isFinite(limit) && limit > 0 ? (
      <span
        className={styles.capacity}
        title={`${label} ${limit.toLocaleString()} tokens`}
      >
        <span className={styles.capacityLabel}>{label} </span>
        <span className={styles.shortLabel} aria-hidden="true">
          {t("chat.contextLimitShort")}{" "}
        </span>
        {formatCompact(limit)}
        <span className={styles.capacityLabel}> tokens</span>
      </span>
    ) : null;
  const reported = snapshot?.usage || snapshot?.context_usage;
  const interactive = Boolean(reported || (capacity && (compact || onCommand)));
  const [available, setAvailable] = useState<number>();
  useLayoutEffect(() => {
    if (!open) return;
    const button = trigger.current;
    if (!button) {
      setOpen(false);
      return;
    }
    const fit = () => {
      const rect = button.getBoundingClientRect();
      const space = Math.max(rect.top, window.innerHeight - rect.bottom);
      // Reserve the popover padding, arrow and a viewport gutter.
      setAvailable(Math.max(80, Math.floor(space - 52)));
    };
    fit();
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, [open, interactive]);
  function dismiss() {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  }
  if (!interactive) {
    return compact ? (
      <span
        data-usage-compact
        className={styles.unavailable}
        role="img"
        aria-label={`${label} —`}
        title={`${label} —`}
      >
        <Gauge size={16} aria-hidden="true" />
      </span>
    ) : (
      capacity
    );
  }
  const usage = snapshot?.usage;
  const context = snapshot?.context_usage;
  const contextRate =
    context &&
    Number.isFinite(context.estimated_tokens) &&
    context.estimated_tokens >= 0 &&
    limit &&
    Number.isFinite(limit) &&
    limit > 0
      ? cacheHitRate(context.estimated_tokens, limit)
      : null;
  const total =
    usage?.total_tokens ??
    (usage?.prompt_tokens ?? 0) + (usage?.completion_tokens ?? 0);
  const cacheRate = usage?.session_cache_observed
    ? usage.session_cache_hit_rate ??
      cacheHitRate(
        usage.session_cache_read_tokens ?? 0,
        usage.session_cache_eligible_input_tokens ?? 0,
      )
    : null;
  const title = t("chat.turnUsagePopover.manageContext");
  const contextLabel = t("chat.turnUsagePopover.contextLabel");
  const turn = t(
    usage?.estimated
      ? "chat.turnUsagePopover.turnEstimated"
      : "chat.turnUsagePopover.turn",
  );
  const panel = (
    <section
      id={id}
      tabIndex={-1}
      className={styles.panel}
      style={{ maxHeight: available && Math.min(440, available) }}
      role="dialog"
      aria-label={title}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation();
        event.preventDefault();
        dismiss();
      }}
      onBlur={(event) => {
        if (
          event.relatedTarget &&
          !event.currentTarget.contains(event.relatedTarget) &&
          event.relatedTarget !== trigger.current
        )
          setOpen(false);
      }}
    >
      {reported ? (
        <ContextUsageMetrics
          usage={usage}
          estimatedTokens={context?.estimated_tokens}
          limit={limit}
          contextRate={contextRate}
          cacheRate={cacheRate}
        />
      ) : (
        capacity
      )}
      {contextRate !== null && (
        <progress aria-label={contextLabel} value={contextRate} max={100} />
      )}
      {usage && (
        <details>
          <summary>
            {turn} · {formatCompact(total)} tokens
          </summary>
          <small>
            {t("chat.usageInput")} {formatCompact(usage.prompt_tokens ?? 0)}
            {" · "}
            {t("chat.usageOutput")}{" "}
            {formatCompact(usage.completion_tokens ?? 0)}
          </small>
          {usage.model_name && <small>{usage.model_name}</small>}
        </details>
      )}
      {onCommand && (
        <footer>
          <div>{title}</div>
          {(["/compact", "/new"] as const).map((command) => (
            <Button
              key={command}
              size="small"
              htmlType="button"
              autoInsertSpace={false}
              disabled={disabled}
              onClick={() => {
                dismiss();
                onCommand(command);
              }}
            >
              {command === "/compact"
                ? t("chat.turnUsagePopover.compact")
                : t("chat.turnUsagePopover.new")}
            </Button>
          ))}
        </footer>
      )}
    </section>
  );
  return (
    <Popover
      trigger={["hover", "click"]}
      mouseEnterDelay={0.15}
      placement="top"
      open={open}
      onOpenChange={setOpen}
      fresh
      destroyOnHidden
      content={<>{open && panel}</>}
    >
      <button
        type="button"
        ref={trigger}
        className={styles.trigger}
        data-usage-compact={compact || undefined}
        aria-label={[
          context && `${contextLabel} ${formatPercent(contextRate)}`,
          context &&
            `${t("chat.turnUsagePopover.cacheLabel")} ${formatPercent(
              cacheRate,
            )}`,
          usage && `${turn} ${formatCompact(total)} tokens`,
          !reported && limit && `${label} ${formatCompact(limit)} tokens`,
        ]
          .filter(Boolean)
          .join(" · ")}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={open ? id : undefined}
        title={title}
        onKeyDown={(event) => {
          if (open && event.key === "Escape") dismiss();
          if (open && event.key === "Tab" && !event.shiftKey) {
            const panel = document.getElementById(id);
            if (panel) {
              event.preventDefault();
              (
                panel.querySelector<HTMLElement>("summary, button:enabled") ??
                panel
              ).focus();
            }
          }
        }}
      >
        {compact && contextRate !== null ? (
          <FusionUsageDial contextRate={contextRate} cacheRate={cacheRate} />
        ) : (
          <Gauge size={16} aria-hidden="true" />
        )}
        {context && <span>{formatPercent(contextRate)}</span>}
        {usage ? (
          <span className={context ? styles.turnDetail : undefined}>
            {context && " · "}
            {turn} {formatCompact(total)} tokens
          </span>
        ) : (
          !context && capacity
        )}
      </button>
    </Popover>
  );
}
