import { ViewToggle } from "@/components/interaction/ViewToggle";
import { CollectionToolbar } from "../../CollectionToolbar";
import { SKILL_TAG_FILTER_PREFIX } from "@/constants/skill";
import { Facets } from "./CollectionControls";
import type { Collection } from "../skillCollection";
import { useRef } from "react";
import type { Dispatch, SetStateAction } from "react";
import { Input, Select } from "@agentscope-ai/design";
import { Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SkillFilterDropdown } from "./SkillFilterDropdown";
import styles from "../index.module.less";

interface SkillsToolbarProps {
  collection?: Collection;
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
  collection,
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
  const input = useRef<HTMLInputElement>(null);
  const { t } = useTranslation();

  if (collection) {
    const { pool } = collection;
    const hasSource = !pool && collection.source !== "all";
    const active = hasSource || searchTags.length > 0;
    const focus = () => input.current?.focus();
    return (
      <CollectionToolbar
        counts={collection.counts}
        status={pool ? collection.source : collection.status}
        onStatus={pool ? collection.setSource : collection.setStatus}
        statusValues={pool ? ["all", "builtin", "custom"] : undefined}
        groupLabel={pool ? t("skills.source") : undefined}
        statusLabels={
          pool
            ? [t("common.all"), t("skills.builtin"), t("skills.custom")]
            : undefined
        }
        query={searchQuery}
        onQuery={onSearchChange}
        placeholder={t(
          pool ? "skills.searchPlaceholder" : "skills.searchSkills",
        )}
        searchRef={input}
        view={viewMode}
        onView={onViewModeChange}
        matched={collection.matched}
        onReset={collection.reset}
        action={
          ((!pool && collection.mixed) || allTags.length > 0 || active) && (
            <Facets
              c={collection}
              tags={allTags}
              selected={searchTags}
              set={onTagsChange}
              focusSearch={focus}
            />
          )
        }
        chips={
          active && (
            <>
              {hasSource && (
                <button
                  type="button"
                  onClick={() => {
                    collection.setSource("all");
                    focus();
                  }}
                >
                  {t("skills." + collection.source)}
                  <X size={14} aria-hidden />
                </button>
              )}
              {searchTags.map((tag) => (
                <button
                  type="button"
                  key={tag}
                  onClick={() => {
                    onTagsChange(searchTags.filter((v) => v !== tag));
                    focus();
                  }}
                >
                  {tag.slice(SKILL_TAG_FILTER_PREFIX.length)}
                  <X size={14} aria-hidden />
                </button>
              ))}
            </>
          )
        }
      />
    );
  }

  return (
    <div className={styles.toolbar}>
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
        <ViewToggle
          className={styles.viewToggle}
          buttonClassName={styles.viewToggleBtn}
          value={viewMode}
          onChange={onViewModeChange}
        />
      </div>
    </div>
  );
}
