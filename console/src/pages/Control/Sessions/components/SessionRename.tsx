import { useEffect, useRef, useState } from "react";
import { Check, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { IconButton } from "@/components/interaction/IconButton";
import styles from "../index.module.less";

export interface RenameActions {
  saving: boolean;
  cancel: () => void;
  save: (name: string) => void;
}

export function SessionRename({
  name,
  saving,
  cancel,
  save,
}: RenameActions & { name: string }) {
  const { t } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  const composing = useRef(false);
  const [draft, setDraft] = useState(name);
  useEffect(() => {
    if (!saving) {
      input.current?.focus();
      input.current?.select();
    }
  }, [saving]);
  const submit = () => {
    if (saving || composing.current) return;
    if (draft === name) cancel();
    else save(draft);
  };
  return (
    <div
      className={styles.rename}
      onKeyDown={(event) => {
        if (
          event.nativeEvent.isComposing ||
          event.nativeEvent.keyCode === 229 ||
          composing.current ||
          saving
        )
          return;
        if (event.key === "Escape") {
          event.stopPropagation();
          cancel();
        }
        if (event.key === "Enter" && event.target === input.current) {
          event.preventDefault();
          submit();
        }
      }}
    >
      <input
        ref={input}
        aria-label={t("chat.contextMenu.rename")}
        value={draft}
        disabled={saving}
        onChange={(e) => setDraft(e.target.value)}
        onCompositionStart={() => {
          composing.current = true;
        }}
        onCompositionEnd={() => {
          composing.current = false;
        }}
      />
      <IconButton
        icon={Check}
        label={t("common.save")}
        type="text"
        loading={saving}
        onClick={submit}
      />
      <IconButton
        icon={X}
        label={t("common.cancel")}
        type="text"
        disabled={saving}
        onClick={cancel}
      />
    </div>
  );
}
