import type { Dispatch, SetStateAction } from "react";
import { Input, Select } from "@agentscope-ai/design";
import {
  Search,
  List as UnorderedListOutlined,
  LayoutGrid as AppstoreOutlined,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { SkillFilterDropdown } from "./SkillFilterDropdown";
import styles from "../index.module.less";

interface SkillsToolbarProps {
  extra?: React.ReactNode;
  searchQuery: string;
  onSearchChange: (value: string) => void;
  searchTags: string[];
  onTagsChange: Dispatch<SetStateAction<string[]>>;
  allTags: string[];
  filterOpen: boolean;
  onFilterOpenChange: (open: boolean) => void;
  viewMode: "card" | "list";
  onViewModeChange: (mode: "card" | "list") => void;
}

export function SkillsToolbar({
  extra,
  searchQuery,
  onSearchChange,
  searchTags,
  onTagsChange,
  allTags,
  filterOpen,
  onFilterOpenChange,
  viewMode,
  onViewModeChange,
}: SkillsToolbarProps) {
  const { t } = useTranslation();

  return (
    <div
      className={
        extra ? `${styles.toolbar} ${styles.toolbarWithExtra}` : styles.toolbar
      }
    >
      <div className={styles.searchContainer}>
        <Input
          className={styles.searchInput}
          aria-label={t("skills.searchPlaceholder")}
          prefix={<Search size={16} aria-hidden />}
          allowClear
          placeholder={t("skills.searchPlaceholder")}
          value={searchQuery}
          onChange={(e) => onSearchChange(e.target.value)}
        />
        <Select
          aria-label={t("skills.filterByTag")}
          mode="multiple"
          className={styles.tagSelect}
          placeholder={t("skills.filterByTag")}
          value={searchTags}
          onChange={onTagsChange}
          open={filterOpen}
          onOpenChange={onFilterOpenChange}
          onInputKeyDown={(event) => {
            if (event.key === "Escape") {
              onFilterOpenChange(false);
            }
          }}
          allowClear
          maxTagCount="responsive"
          notFoundContent={<></>}
          popupRender={() =>
            allTags.length > 0 ? (
              <SkillFilterDropdown
                allTags={allTags}
                searchTags={searchTags}
                setSearchTags={onTagsChange}
                styles={styles}
              />
            ) : (
              <div className={styles.tagSelectEmpty}>{t("skills.noTags")}</div>
            )
          }
        />
      </div>
      <div className={styles.toolbarRight}>
        {extra}
        <div className={styles.viewToggle}>
          <button
            className={`${styles.viewToggleBtn} ${
              viewMode === "list" ? styles.viewToggleBtnActive : ""
            }`}
            onClick={() => onViewModeChange("list")}
            type="button"
            data-press
            aria-label={t("skills.listView")}
            aria-pressed={viewMode === "list"}
            title={t("skills.listView")}
          >
            <UnorderedListOutlined size="1em" />
          </button>
          <button
            className={`${styles.viewToggleBtn} ${
              viewMode === "card" ? styles.viewToggleBtnActive : ""
            }`}
            onClick={() => onViewModeChange("card")}
            type="button"
            data-press
            aria-label={t("skills.gridView")}
            aria-pressed={viewMode === "card"}
            title={t("skills.gridView")}
          >
            <AppstoreOutlined size="1em" />
          </button>
        </div>
      </div>
    </div>
  );
}
