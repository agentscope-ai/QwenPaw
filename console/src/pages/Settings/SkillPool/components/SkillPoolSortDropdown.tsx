import { Button, Dropdown } from "@agentscope-ai/design";
import type { MenuProps } from "antd";
import { ArrowDown, ArrowUp } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { SkillPoolSort, SkillPoolSortField } from "../skillSort";
import styles from "../index.module.less";

interface SkillPoolSortDropdownProps {
  sort: SkillPoolSort;
  onChange: (field: SkillPoolSortField) => void;
}

const SORT_FIELDS: SkillPoolSortField[] = ["name", "last_updated"];

export function SkillPoolSortDropdown({
  sort,
  onChange,
}: SkillPoolSortDropdownProps) {
  const { t } = useTranslation();
  const fieldLabel = (field: SkillPoolSortField) =>
    field === "name" ? t("skillPool.sortName") : t("skillPool.sortUpdated");
  const currentFieldLabel = fieldLabel(sort.field);
  const directionLabel =
    sort.direction === "asc"
      ? t("skillPool.sortAscending")
      : t("skillPool.sortDescending");
  const accessibleLabel = `${t(
    "skillPool.sortBy",
  )}: ${currentFieldLabel} (${directionLabel})`;

  const items: MenuProps["items"] = SORT_FIELDS.map((field) => ({
    key: field,
    label: (
      <span className={styles.sortOptionLabel}>
        <span>{fieldLabel(field)}</span>
        {sort.field === field &&
          (sort.direction === "asc" ? (
            <ArrowUp size="1em" aria-hidden />
          ) : (
            <ArrowDown size="1em" aria-hidden />
          ))}
      </span>
    ),
    onClick: () => onChange(field),
  }));

  return (
    <Dropdown
      menu={{ items, selectedKeys: [sort.field] }}
      trigger={["click"]}
      placement="bottomRight"
    >
      <Button
        type="default"
        className={styles.sortButton}
        icon={
          sort.direction === "asc" ? (
            <ArrowUp size="1em" />
          ) : (
            <ArrowDown size="1em" />
          )
        }
        aria-label={accessibleLabel}
        title={accessibleLabel}
      >
        {currentFieldLabel}
      </Button>
    </Dropdown>
  );
}
