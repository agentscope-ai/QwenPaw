import { type ReactNode, Fragment, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Copy } from "lucide-react";
import { copyText } from "@/utils/clipboard";
import { IconButton } from "./IconButton";
import styles from "./CopyableValue.module.less";

interface Props {
  label: string;
  value: string;
  /** Optional compact presentation. Copy always uses the full value. */
  children?: ReactNode;
}

export function CopyableValue(props: Props) {
  return <Value key={props.value} {...props} />;
}

function Value({ label, value, children }: Props) {
  const { t } = useTranslation();
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const pending = useRef(false);
  useEffect(() => {
    if (state !== "copied") return;
    const timer = window.setTimeout(() => setState("idle"), 1600);
    return () => window.clearTimeout(timer);
  }, [state]);
  async function copy() {
    if (pending.current || state === "copied") return;
    pending.current = true;
    try {
      await copyText(value);
      setState("copied");
    } catch {
      setState("failed");
    } finally {
      pending.current = false;
    }
  }
  const copied = state === "copied";
  return (
    <span className={styles.value}>
      {children ?? (
        <span>
          {value.split(/([/\\])/).map((part, i) => (
            <Fragment key={i}>
              {part}
              {i % 2 === 1 && <wbr />}
            </Fragment>
          ))}
        </span>
      )}
      <IconButton
        type="text"
        size="small"
        icon={copied ? Check : Copy}
        className={styles.action}
        data-copy-state={state}
        label={t("common.copy") + " · " + label}
        tooltip={t(copied ? "common.copied" : "common.copy")}
        onClick={copy}
      />
      <span
        role="status"
        className={state === "failed" ? styles.error : styles.sr}
      >
        {copied
          ? t("common.copied")
          : state === "failed"
          ? t("common.copyFailed")
          : ""}
      </span>
    </span>
  );
}
