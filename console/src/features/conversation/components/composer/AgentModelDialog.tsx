import { useModelLauncherFocus } from "./useModelLauncherFocus";
import { SettingsFeedback } from "./SettingsFeedback";
import { Button } from "antd";
import { Boxes, ChevronDown } from "lucide-react";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { OsModal } from "../../../../os/OsOverlay";
import { ConversationComposerControl } from "../plugins/ConversationComposerControl";
import styles from "./ConversationModel.module.less";

export function AgentModelDialog({
  title,
  label,
  pair,
  hint,
  disabled,
  saving,
  catalogLoading = false,
  error,
  retry,
  children,
  notice,
}: {
  title: string;
  label: string;
  pair?: readonly [string, string];
  hint: string;
  disabled: boolean;
  saving: boolean;
  catalogLoading?: boolean;
  error: string;
  retry(): void;
  children: ReactNode;
  notice?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { bindLauncher, restoreFocus } = useModelLauncherFocus();
  const show = () => setOpen(true);
  const panel = useRef<HTMLDivElement>(null);
  const changedField = useRef<HTMLSelectElement>();
  // Native selects can lose focus to the document when a save disables
  // both fields. Keep the dialog in the Tab order until the result arrives.
  useLayoutEffect(() => {
    const body = panel.current;
    const field = changedField.current;
    if (!open || !body) {
      changedField.current = undefined;
      return;
    }
    const active = body.ownerDocument.activeElement;
    if (
      field?.disabled &&
      body.contains(field) &&
      (active === field || active === body.ownerDocument.body)
    ) {
      body.focus({ preventScroll: true });
    }
    if (disabled || catalogLoading || saving) return;
    changedField.current = undefined;
    if (body.ownerDocument.activeElement !== body) return;
    if (!error && field && !field.disabled && body.contains(field)) {
      field.focus();
      return;
    }
    body
      .querySelector<HTMLElement>(
        error ? '[role="alert"] button:enabled' : "select:enabled",
      )
      ?.focus();
  }, [open, disabled, catalogLoading, saving, error]);
  const feedback = (
    <>
      {notice && <div role="status">{notice}</div>}
      {error && (
        <div role="alert" className={styles.error}>
          {error}
          <Button
            size="small"
            autoInsertSpace={false}
            disabled={disabled}
            onClick={(event) => {
              if (event.currentTarget === document.activeElement)
                panel.current?.focus({ preventScroll: true });
              retry();
            }}
          >
            {t("chat.reloadSettings")}
          </Button>
        </div>
      )}
    </>
  );
  return (
    <>
      <ConversationComposerControl
        target="model"
        bindLauncher={bindLauncher}
        label={label}
        disabled={disabled}
        pending={saving}
        onActivate={show}
      >
        <button
          type="button"
          className={styles.launcher}
          data-composer-control="model"
          aria-label={label}
          aria-expanded={open}
          aria-haspopup="dialog"
          title={[title, label].filter(Boolean).join("\n")}
          disabled={disabled}
          onClick={show}
        >
          <Boxes size={16} aria-hidden="true" className={styles.modelIcon} />
          {pair ? (
            <span className={styles.modelPair}>
              <span>{pair[0]}</span> → <span>{pair[1]}</span>
            </span>
          ) : (
            <span>{label}</span>
          )}
          <ChevronDown aria-hidden="true" size={14} />
        </button>
      </ConversationComposerControl>
      {!open && error && (
        <SettingsFeedback
          label={t("chat.modelUnconfirmed")}
          detail={error}
          retryLabel={t("chat.reloadSettings")}
          disabled={disabled}
          onRetry={retry}
        />
      )}
      <OsModal
        afterClose={restoreFocus}
        open={open}
        centered
        destroyOnHidden
        width={440}
        title={title}
        footer={null}
        onCancel={() => setOpen(false)}
      >
        {open && (
          <div
            className={styles.agentSettings}
            ref={panel}
            tabIndex={-1}
            onChangeCapture={({ target }) => {
              if (
                target instanceof HTMLSelectElement &&
                target === target.ownerDocument.activeElement
              )
                changedField.current = target;
            }}
          >
            <p>{hint}</p>
            {feedback}
            {children}
            {saving && <span role="status">{t("common.saving")}</span>}
          </div>
        )}
      </OsModal>
    </>
  );
}

/** Keep native select semantics and show the full selected label on small screens. */
export function AgentModelField({
  label,
  value,
  options,
  disabled,
  onChange,
}: {
  label: string;
  value: string;
  options: { value: string; label: string; disabled?: boolean }[];
  disabled: boolean;
  onChange(value: string): void;
}) {
  return (
    <label className={styles.field}>
      {label}
      <span>
        <span aria-hidden="true">
          {options.find((item) => item.value === value)?.label ?? value}
        </span>
        <ChevronDown size={16} aria-hidden="true" />
        <select
          aria-label={label}
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        >
          {options.map((item) => (
            <option
              key={item.value}
              value={item.value}
              disabled={item.disabled}
            >
              {item.label}
            </option>
          ))}
        </select>
      </span>
    </label>
  );
}
