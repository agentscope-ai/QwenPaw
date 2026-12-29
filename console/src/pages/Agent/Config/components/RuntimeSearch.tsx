import { Select } from "antd";
import { Search } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  searchSettingsItems,
  settingsSearchTarget,
  settingsSearchUnavailableReason,
  type SettingsSearchAvailability,
} from "@/pages/SettingsCenter/settingsSearch";
import type { SettingsSearchTarget } from "@/plugins/settingsSearch";
import styles from "../index.module.less";

export function RuntimeSearch({
  availability,
  onChoose,
}: {
  availability: SettingsSearchAvailability;
  onChoose: (target: SettingsSearchTarget) => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const page = "agent-config";
  const options = searchSettingsItems(page, query, t).map((key) => {
    const target = settingsSearchTarget(page, key, t);
    const reason = settingsSearchUnavailableReason(page, key, availability, t);
    return {
      value: key,
      label: [target.tab !== target.label && target.tab, target.label, reason]
        .filter(Boolean)
        .join(" · "),
      disabled: Boolean(reason),
      "aria-disabled": Boolean(reason),
    };
  });
  return (
    <Select
      className={styles.runtimeSearch}
      classNames={{ popup: { root: styles.results } }}
      // Keep the Select from scheduling a refocus after pointer selection.
      popupRender={(menu) => (
        <div onMouseDown={(event) => event.stopPropagation()}>{menu}</div>
      )}
      aria-label={t("settingsCenter.searchPlaceholder")}
      placeholder={t("settingsCenter.searchPlaceholder")}
      suffixIcon={<Search size={16} aria-hidden />}
      showSearch
      value={null}
      searchValue={query}
      onSearch={setQuery}
      onBlur={() => setQuery("")}
      filterOption={false}
      options={options}
      virtual={false}
      notFoundContent={query.trim() ? t("settingsCenter.noResults") : null}
      onSelect={(key) => {
        if (key === null) return;
        setQuery("");
        onChoose(settingsSearchTarget(page, key, t));
      }}
    />
  );
}
