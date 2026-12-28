import actionPaint from "@/styles/primaryAction.module.less";
import { Button, Dropdown } from "@agentscope-ai/design";
import { useRef } from "react";
import type { MenuProps } from "antd";
import {
  Package,
  LayoutGrid as AppstoreOutlined,
  Download as DownloadOutlined,
  Import as ImportOutlined,
  Plus as PlusOutlined,
  Upload as UploadOutlined,
} from "lucide-react";
import { useTranslation } from "react-i18next";

interface AddSkillDropdownProps {
  onCreate: () => void;
  /** Skills page only — omitted on the pool page (it IS the pool). */
  builtin?: { updatesAvailable?: boolean; hint: string; open: () => void };
  onFromPool?: () => void;
  onUploadZip: () => void;
  onFromUrl: () => void;
  onBrowseMarket: () => void;
  uploading?: boolean;
}

/**
 * Single entry point for every way of adding a skill: create, pull from the
 * skill pool, upload a zip, import from a hub URL, or browse the market.
 */
export function AddSkillDropdown({
  onCreate,
  onFromPool,
  builtin,
  onUploadZip,
  onFromUrl,
  onBrowseMarket,
  uploading,
}: AddSkillDropdownProps) {
  const { t } = useTranslation();

  const trigger = useRef<HTMLButtonElement>(null);
  const items: MenuProps["items"] = [
    {
      key: "create",
      label: t("skills.createSkill"),
      icon: <PlusOutlined size="1em" />,
      onClick: onCreate,
    },
    ...(builtin
      ? [
          {
            key: "builtin",
            label: (
              <span title={builtin.hint}>{t("skillPool.addBuiltin")}</span>
            ),
            icon: <Package size="1em" />,
            onClick: () => {
              // The menu disappears before the async catalogue is ready.
              // Give the modal a persistent return target.
              trigger.current?.focus({ preventScroll: true });
              builtin.open();
            },
          },
        ]
      : []),
    ...(onFromPool
      ? [
          {
            key: "from-pool",
            label: (
              <span data-settings-target="skills.downloadFromPool">
                {t("skills.downloadFromPool")}
              </span>
            ),
            icon: <DownloadOutlined size="1em" />,
            onClick: onFromPool,
          },
        ]
      : []),
    {
      key: "upload-zip",
      label: (
        <span data-settings-target="skills.uploadZip">
          {t("skills.uploadZip")}
        </span>
      ),
      icon: <UploadOutlined size="1em" />,
      disabled: uploading,
      onClick: onUploadZip,
    },
    {
      key: "from-url",
      label: (
        <span data-settings-target="skills.importHub">
          {t("skills.importHub")}
        </span>
      ),
      icon: <ImportOutlined size="1em" />,
      onClick: onFromUrl,
    },
    { type: "divider" },
    {
      key: "market",
      label: t("market.browseMarket"),
      icon: <AppstoreOutlined size="1em" />,
      onClick: onBrowseMarket,
    },
  ];

  return (
    <Dropdown menu={{ items }} trigger={["click"]} placement="bottomRight">
      <Button
        ref={trigger}
        data-settings-open="skill-add"
        aria-description={
          builtin?.updatesAvailable
            ? t("skillPool.builtinUpdateAvailable")
            : undefined
        }
        type="primary"
        className={actionPaint.primary}
        icon={<PlusOutlined size="1em" />}
        loading={uploading}
      >
        {t("skills.addSkill")}
      </Button>
    </Dropdown>
  );
}
