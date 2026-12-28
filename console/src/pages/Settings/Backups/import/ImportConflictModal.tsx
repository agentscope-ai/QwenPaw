import { useEffect, useRef } from "react";
/**
 * Shown when importing a zip whose ID already exists in the store (HTTP 409).
 * Presents the conflicting backup's metadata and lets the user choose to
 * replace it or cancel. The resolution is handled by useImportFlow.
 */
import { Button, Modal } from "antd";
import { useTranslation } from "react-i18next";
import dayjs from "dayjs";
import type { BackupMeta } from "@/api/types/backup";

interface Props {
  pending?: boolean;
  failed?: boolean;
  fileName?: string;
  conflictMeta: BackupMeta | null;
  onChoice: () => void;
  onCancel: () => void;
}

export default function ImportConflictModal({
  conflictMeta,
  pending,
  failed,
  fileName,
  onChoice,
  onCancel,
}: Props) {
  const { t } = useTranslation();
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (failed && !pending) cancel.current?.focus();
  }, [failed, pending]);

  return (
    <Modal
      open={!!conflictMeta}
      title={t("backup.importConflictTitle")}
      closable={!pending}
      onCancel={() => {
        if (!pending) onCancel();
      }}
      footer={[
        <Button key="cancel" ref={cancel} disabled={pending} onClick={onCancel}>
          {t(failed ? "common.close" : "common.cancel")}
        </Button>,
        <Button
          key="replace"
          disabled={failed}
          loading={pending}
          type="primary"
          danger
          onClick={() => onChoice()}
        >
          {t("confirmation.overwriteBackup")}
        </Button>,
      ]}
    >
      <p>{t("backup.importConflictDesc")}</p>
      {fileName && (
        <p style={{ overflowWrap: "anywhere" }}>
          {t("backup.incoming")} · <strong>{fileName}</strong>
        </p>
      )}
      {failed && <p role="alert">{t("backup.overwriteFailed")}</p>}
      {conflictMeta && (
        <div
          style={{
            overflowWrap: "anywhere",
            background: "var(--app-fill-faint)",
            padding: 12,
            borderRadius: 6,
            marginTop: 8,
          }}
        >
          <div>
            <strong>{t("backup.name")}:</strong> {conflictMeta.name}
          </div>
          <div>
            <strong>ID:</strong>{" "}
            <span style={{ fontFamily: "monospace", fontSize: 12 }}>
              {conflictMeta.id}
            </span>
          </div>
          <div>
            <strong>{t("backup.createdAt")}:</strong>{" "}
            {dayjs(conflictMeta.created_at).format("YYYY-MM-DD HH:mm:ss")}
          </div>
        </div>
      )}
    </Modal>
  );
}
