import { memo, useMemo } from "react";
import { Button } from "@agentscope-ai/design";
import BottomSheet from "@/components/interaction/BottomSheet";
import { SharedModal } from "@/components/interaction/SharedModal";
import { useIsMobile } from "@/hooks/useIsMobile";
import { useTranslation } from "react-i18next";
import type { MarketResult } from "../../../../api/modules/market";
import { SkillIcon } from "./SkillIcon";
import { sourceLabel } from "./skillSources";
import styles from "./DetailDrawer.module.less";

interface DetailDrawerProps {
  item: MarketResult | null;
  progress?: string;
  actionWithTarget: string;
  onCloseFocus: () => void;
  onInstall: () => void;
  onClose: () => void;
}

const STAT_KEY_LABELS: Record<string, string> = {
  downloads: "market.stats.downloads",
  installs: "market.stats.installs",
  stars: "market.stats.stars",
  likes: "market.stats.likes",
  views: "market.stats.views",
  category: "market.stats.category",
  updated_at: "market.stats.updatedAt",
};

function formatStatValue(key: string, value: string | number): string {
  if (key === "updated_at" && typeof value === "string") {
    const date = new Date(value);
    if (!Number.isNaN(date.getTime())) return date.toLocaleDateString();
  }
  if (typeof value === "number") return value.toLocaleString();
  return String(value);
}

export const DetailDrawer = memo(function DetailDrawer({
  item,
  progress,
  actionWithTarget,
  onCloseFocus,
  onInstall,
  onClose,
}: DetailDrawerProps) {
  const { t } = useTranslation();
  const mobile = useIsMobile();
  const open = !!item;
  const missing = t("market.detail.missing");

  const rows = useMemo<Array<[string, React.ReactNode]>>(() => {
    if (!item) return [];
    const result: Array<[string, React.ReactNode]> = [
      [t("market.detail.author"), item.author || missing],
      [t("market.detail.version"), item.version || missing],
      [
        t("market.detail.sourceUrl"),
        <code key="src" className={styles.mono}>
          {item.source_url}
        </code>,
      ],
      [
        t("market.detail.slug"),
        <code key="slug" className={styles.mono}>
          {item.slug}
        </code>,
      ],
    ];
    if (item.stats) {
      for (const [key, value] of Object.entries(item.stats)) {
        const labelKey = STAT_KEY_LABELS[key];
        const label = labelKey ? t(labelKey) : key;
        result.push([label, formatStatValue(key, value)]);
      }
    }
    return result;
  }, [item, t, missing]);

  const title = t("market.detail.title");
  const footer = item ? (
    <div className={styles.drawerFooter}>
      <Button
        className={progress ? styles.progress : undefined}
        type={progress ? "default" : "primary"}
        onClick={onInstall}
      >
        {progress ? `${progress} · ${t("market.viewTask")}` : actionWithTarget}
      </Button>
    </div>
  ) : null;
  const body = item && (
    <>
      <div className={styles.detailHeader}>
        <SkillIcon url={item.icon_url} alt={item.name} source={item.source} />
        <div className={styles.detailHeaderText}>
          <h3 className={styles.detailTitle}>{item.name}</h3>
          <div className={styles.detailMeta}>
            <span className={styles.sourceBadge}>
              {sourceLabel(item.source, item.source_label)}
            </span>
          </div>
        </div>
      </div>

      <div className={styles.detailDescription}>
        {item.description || t("market.noDescription")}
      </div>

      <dl className={styles.detailRows}>
        {rows.map(([key, value]) => (
          <div className={styles.detailRow} key={key}>
            <dt className={styles.detailKey}>{key}</dt>
            <dd className={styles.detailValue}>{value}</dd>
          </div>
        ))}
      </dl>
    </>
  );
  if (mobile)
    return (
      <BottomSheet
        open={open}
        title={title}
        footer={footer}
        onCloseFocus={onCloseFocus}
        onOpenChange={(next) => {
          if (!next) onClose();
        }}
      >
        {body}
      </BottomSheet>
    );
  return (
    <SharedModal
      open={open}
      width={500}
      title={title}
      onCancel={onClose}
      footer={footer}
      focusTriggerAfterClose={false}
      afterClose={onCloseFocus}
      styles={{ body: { maxHeight: "65dvh", overflow: "auto" } }}
    >
      {body}
    </SharedModal>
  );
});
