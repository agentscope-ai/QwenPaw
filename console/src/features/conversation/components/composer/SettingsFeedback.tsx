import { useId, useContext, useLayoutEffect } from "react";
import { SettingsFeedbackTarget } from "./settingsFeedbackTarget";
import { createPortal } from "react-dom";
import { ChevronRight, CircleAlert } from "lucide-react";
import styles from "./SettingsFeedback.module.less";

export function SettingsFeedback({
  label,
  detail,
  retryLabel,
  disabled,
  focusEditorOnRetry,
  onRetry,
}: {
  label: string;
  detail?: string;
  retryLabel: string;
  disabled?: boolean;
  focusEditorOnRetry?: boolean;
  onRetry(): void;
}) {
  const labelId = useId();
  const host = useContext(SettingsFeedbackTarget);
  const register = host?.registerFeedback;
  useLayoutEffect(() => register?.(labelId, label), [register, labelId, label]);
  const row = (
    <div className={styles.row} role="alert">
      {!detail && <CircleAlert size={15} aria-hidden />}
      {detail ? (
        <details>
          <summary id={labelId}>
            {label}
            <ChevronRight size={14} aria-hidden />
          </summary>
          <div>{detail}</div>
        </details>
      ) : (
        <span id={labelId}>{label}</span>
      )}
      <button
        type="button"
        aria-describedby={labelId}
        disabled={disabled}
        onClick={(event) => {
          if (focusEditorOnRetry) {
            host?.focusEditor();
          } else if (event.detail === 0 && host?.target) {
            const next = Array.from(
              host.target.querySelectorAll<HTMLButtonElement>("button:enabled"),
            ).find((button) => button !== event.currentTarget);
            if (next) next.focus();
            else host.focusEditor();
          }
          onRetry();
        }}
      >
        {retryLabel}
      </button>
    </div>
  );
  if (!host) return row;
  return host.target ? createPortal(row, host.target) : null;
}
