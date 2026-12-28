import { Alert, Modal } from "antd";
import { useTranslation } from "react-i18next";

/**
 * Shared confirmation for backups that do not verify with the local signing
 * key. Import and restore both use this dialog so the trust decision is
 * explicit before the backend accepts or signs a foreign/legacy archive.
 */
interface Props {
  action: "import" | "restore";
  open: boolean;
  mode: "foreign" | "legacy";
  preserveLocalConfig?: boolean | null;
  backupId?: string;
  backupName?: string;
  confirmLoading?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export default function BackupTrustDialog({
  action,
  open,
  mode,
  backupName,
  backupId,
  preserveLocalConfig,
  confirmLoading,
  onConfirm,
  onCancel,
}: Props) {
  const { t } = useTranslation();
  const isLegacy = mode === "legacy";

  return (
    <Modal
      title={
        isLegacy
          ? t("backup.trustLegacyTitle", {
              defaultValue: "Trust legacy backup?",
            })
          : t("backup.trustForeignTitle", {
              defaultValue: "Trust this backup?",
            })
      }
      open={open}
      onOk={onConfirm}
      onCancel={confirmLoading ? undefined : onCancel}
      keyboard={!confirmLoading}
      maskClosable={false}
      closable={!confirmLoading}
      cancelButtonProps={{ disabled: confirmLoading }}
      confirmLoading={confirmLoading}
      okButtonProps={{ danger: true }}
      okText={t(
        action === "import"
          ? "confirmation.trustImport"
          : "confirmation.trustRestore",
      )}
      cancelText={t("common.cancel")}
      centered
    >
      <Alert
        style={{ overflowWrap: "anywhere" }}
        type="warning"
        showIcon
        message={
          backupId ? (
            <>
              {backupName} <code>{backupId}</code>
            </>
          ) : (
            backupName ||
            t("backup.unknownBackupName", { defaultValue: "Backup archive" })
          )
        }
        description={
          action === "import"
            ? t("confirmation.trustImportHint")
            : isLegacy
            ? t("backup.trustLegacyDesc", {
                defaultValue:
                  "This older backup has no local signature. Only continue if you trust where it came from; this instance will sign it before restore.",
              })
            : t("backup.trustForeignDesc", {
                defaultValue:
                  "This backup was not signed by this instance. Only continue if you trust the source.",
              })
        }
      />
      {action === "restore" && preserveLocalConfig != null && (
        <p>
          <strong>{t("backup.restoreStrategy")}</strong>{" "}
          {t(
            preserveLocalConfig
              ? "backup.restoreStrategyPreserveDesc"
              : "backup.restoreStrategyRestoreDesc",
          )}
        </p>
      )}
    </Modal>
  );
}
