import { useRef, type ReactNode } from "react";
import { Button } from "antd";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SharedModal } from "./SharedModal";
import styles from "./ActionConfirmation.module.less";

type Props = {
  title: string;
  confirmLabel: string;
  busy: boolean;
  danger?: boolean;
  secondary?: { label: string; onClick: () => void };
  onClose: () => void;
  onConfirm: () => void;
  children: ReactNode;
};

/** Mount for one decision. Dismissal never cancels an in-flight request.
 * The owner handles focus after removal or transition to another surface.
 */
export function ActionConfirmation({
  title,
  confirmLabel,
  busy,
  danger,
  secondary,
  onClose,
  onConfirm,
  children,
}: Props) {
  const { t } = useTranslation();
  const cancel = useRef<HTMLButtonElement>(null);
  return (
    <SharedModal
      open
      title={title}
      width={480}
      closeIcon={<X size={18} />}
      onCancel={onClose}
      focusTriggerAfterClose={false}
      afterOpenChange={(visible) => {
        if (visible) cancel.current?.focus();
      }}
      footer={
        <div className={styles.actions}>
          {secondary && (
            <Button type="link" disabled={busy} onClick={secondary.onClick}>
              {secondary.label}
            </Button>
          )}
          <Button ref={cancel} onClick={onClose}>
            {t(busy ? "common.close" : "common.cancel")}
          </Button>
          <Button
            type="primary"
            danger={danger}
            loading={busy}
            onClick={() => {
              if (!busy) onConfirm();
            }}
          >
            {confirmLabel}
          </Button>
        </div>
      }
    >
      {children}
    </SharedModal>
  );
}
