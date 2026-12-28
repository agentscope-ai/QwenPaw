import { Button } from "@agentscope-ai/design";
import { Dropdown } from "antd";
import { Ellipsis, SquareCheckBig } from "lucide-react";
import { useTranslation } from "react-i18next";
import { AddSkillDropdown } from "./AddSkillDropdown";
import styles from "../index.module.less";

interface HeaderActionsProps {
  actionsRef?: React.RefObject<HTMLDivElement>;
  batchModeEnabled: boolean;
  canSelect: boolean;
  loading: boolean;
  uploading: boolean;
  fileInputRef: React.RefObject<HTMLInputElement>;
  onToggleBatchMode: () => void;
  onHardRefresh: () => void;
  onOpenDownloadPool: () => void;
  onOpenUploadPool: () => void;
  onUploadClick: () => void;
  onImportHub: () => void;
  onCreate: () => void;
  onBrowseMarket: () => void;
  onFileChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
}

export function HeaderActions({
  actionsRef,
  batchModeEnabled,
  canSelect,
  loading,
  uploading,
  fileInputRef,
  onToggleBatchMode,
  onHardRefresh,
  onOpenDownloadPool,
  onOpenUploadPool,
  onUploadClick,
  onImportHub,
  onCreate,
  onBrowseMarket,
  onFileChange,
}: HeaderActionsProps) {
  const { t } = useTranslation();

  return (
    <div ref={actionsRef} className={styles.headerRight}>
      <input
        type="file"
        accept=".zip"
        ref={fileInputRef}
        onChange={onFileChange}
        style={{ display: "none" }}
      />
      <Button
        data-selection-menu=""
        aria-label={t("skills.choose")}
        aria-pressed={batchModeEnabled}
        disabled={!batchModeEnabled && !canSelect}
        onClick={onToggleBatchMode}
      >
        <SquareCheckBig
          size={16}
          aria-hidden
          className={styles.selectionIcon}
        />
        <span className={styles.selectionText}>{t("skills.choose")}</span>
      </Button>
      <AddSkillDropdown
        onCreate={onCreate}
        onFromPool={onOpenDownloadPool}
        onUploadZip={onUploadClick}
        onFromUrl={onImportHub}
        onBrowseMarket={onBrowseMarket}
        uploading={uploading}
      />
      <Dropdown
        trigger={["click"]}
        autoFocus
        menu={{
          items: [
            {
              key: "refresh",
              label: t("skills.refreshHint"),
              disabled: loading,
              onClick: () => onHardRefresh(),
            },
            {
              key: "upload",
              label: t("skills.uploadToPool"),
              onClick: onOpenUploadPool,
            },
          ],
        }}
      >
        <Button
          aria-label={t("common.actions")}
          icon={<Ellipsis size={18} />}
        />
      </Dropdown>
    </div>
  );
}
