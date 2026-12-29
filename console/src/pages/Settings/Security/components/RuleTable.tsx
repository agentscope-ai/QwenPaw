import { SearchField } from "@/components/interaction/SearchField";
import { useMemo, useState } from "react";
import { Button, Switch, Tag, Empty, Popconfirm } from "antd";
import { Eye, Pencil, Trash2, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { LayoutGroup, motion, useReducedMotion } from "motion/react";
import NumberFlow from "@number-flow/react";
import { SharedModal } from "@/components/interaction/SharedModal";
import InlineHelp from "@/components/InlineHelp";
import type { MergedRule } from "../useToolGuard";
import styles from "./RuleTable.module.less";

interface RuleTableProps {
  rules: MergedRule[];
  enabled: boolean;
  onToggleRule: (ruleId: string, currentlyDisabled: boolean) => void;
  onToggleAutoDeny: (ruleId: string, currentlyAutoDeny: boolean) => void;
  onPreviewRule: (rule: MergedRule) => void;
  onEditRule: (rule: MergedRule) => void;
  onDeleteRule: (ruleId: string) => Promise<void>;
}

export function RuleTable({
  rules,
  enabled,
  onToggleRule,
  onToggleAutoDeny,
  onPreviewRule,
  onEditRule,
  onDeleteRule,
}: RuleTableProps) {
  const { t } = useTranslation();
  const reduced = useReducedMotion();
  const [category, setCategory] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const grouped = useMemo(() => {
    const groups: Record<string, MergedRule[]> = {};
    for (const rule of rules)
      (groups[rule.category || "other"] ??= []).push(rule);
    return groups;
  }, [rules]);
  const label = (key: string) =>
    t(`security.rules.categories.${key}`, {
      defaultValue: key.replace(/_/g, " "),
    });
  const description = (rule: MergedRule) =>
    t(`security.rules.descriptions.${rule.id}`, {
      defaultValue: rule.description,
    });
  const selected = category
    ? (grouped[category] ?? []).filter((rule) =>
        `${rule.id} ${description(rule)}`
          .toLowerCase()
          .includes(query.trim().toLowerCase()),
      )
    : [];
  return (
    <LayoutGroup>
      {!rules.length && (
        <Empty className={styles.empty} image={Empty.PRESENTED_IMAGE_SIMPLE} />
      )}
      <div className={styles.categories}>
        {Object.entries(grouped).map(([key, items]) => {
          const active = enabled
            ? items.filter((rule) => !rule.disabled).length
            : 0;
          return (
            <motion.button
              type="button"
              key={key}
              layoutId={reduced ? undefined : `rule-category:${key}`}
              className={styles.category}
              data-state={
                active === 0
                  ? "off"
                  : active === items.length
                  ? "all"
                  : "partial"
              }
              style={{ borderRadius: "var(--app-radius-card)" }}
              onClick={() => {
                setQuery("");
                setCategory(key);
              }}
              whileTap={reduced ? undefined : { scale: 0.98 }}
            >
              <strong>{label(key)}</strong>
              <span className={styles.count}>
                <span>{t(active ? "common.enabled" : "common.disabled")}</span>
                <span className={styles.ratio}>
                  <NumberFlow value={active} respectMotionPreference />
                  <span>/ {items.length}</span>
                </span>
              </span>
              <ChevronRight size={16} aria-hidden="true" />
            </motion.button>
          );
        })}
      </div>
      <SharedModal
        open={category !== null}
        surfaceId={category ? `rule-category:${category}` : undefined}
        title={category ? label(category) : ""}
        onCancel={() => setCategory(null)}
        footer={null}
        width={840}
      >
        <SearchField
          mode="instant"
          className={styles.search}
          value={query}
          onChange={setQuery}
          placeholder={t("common.search")}
        />
        <div className={styles.rules}>
          {selected.map((rule) => (
            <article
              className={styles.rule}
              key={rule.id}
              data-disabled={rule.disabled || undefined}
            >
              <div className={styles.ruleHeading}>
                <div>
                  <code>{rule.id}</code>
                  <p>{description(rule)}</p>
                </div>
                <Switch
                  disabled={!enabled}
                  checked={!rule.disabled}
                  aria-label={`${t("security.enabled")}: ${rule.id}`}
                  onChange={() => onToggleRule(rule.id, rule.disabled)}
                />
              </div>
              <div className={styles.ruleFooter}>
                <Tag>{rule.severity}</Tag>
                <span>
                  {t(
                    `security.rules.${
                      rule.source === "builtin" ? "builtin" : "custom"
                    }`,
                  )}
                </span>
                <div className={styles.actions}>
                  <span>
                    {t("security.rules.autoDeny")}{" "}
                    <InlineHelp>
                      {t("security.rules.autoDenyTooltip")}
                    </InlineHelp>
                  </span>
                  <Switch
                    size="small"
                    disabled={!enabled || rule.disabled}
                    checked={rule.autoDeny}
                    aria-label={`${t("security.rules.autoDeny")}: ${rule.id}`}
                    onChange={() => onToggleAutoDeny(rule.id, rule.autoDeny)}
                  />
                  <Button
                    type="text"
                    aria-label={`${t("common.view")}: ${rule.id}`}
                    icon={<Eye size={16} />}
                    onClick={() => onPreviewRule(rule)}
                  />
                  {rule.source === "custom" && (
                    <>
                      <Button
                        type="text"
                        disabled={!enabled}
                        aria-label={`${t("security.rules.edit")}: ${rule.id}`}
                        icon={<Pencil size={16} />}
                        onClick={() => onEditRule(rule)}
                      />
                      <Popconfirm
                        title={t("confirmation.deleteSecurityRule")}
                        description={t("confirmation.deleteSecurityRuleHint", {
                          name: rule.id,
                        })}
                        disabled={!enabled}
                        onConfirm={() => onDeleteRule(rule.id)}
                        okText={t("confirmation.deleteSecurityRule")}
                        cancelText={t("common.cancel")}
                        okButtonProps={{ danger: true }}
                      >
                        <Button
                          type="text"
                          danger
                          disabled={!enabled}
                          aria-label={`${t(
                            "confirmation.deleteSecurityRule",
                          )}: ${rule.id}`}
                          icon={<Trash2 size={16} />}
                        />
                      </Popconfirm>
                    </>
                  )}
                </div>
              </div>
            </article>
          ))}
          {!selected.length && (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={query.trim() ? t("market.noResults") : undefined}
            />
          )}
        </div>
      </SharedModal>
    </LayoutGroup>
  );
}
