import layout from "@/components/extensions/ExtensionLayout.module.less";
import { memo } from "react";
import { Download, Star } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CommunityFeedback } from "@/components/CommunityFeedback";
import { skillMarketResource } from "@/utils/communityResources";
import type { MarketResult } from "../../../../api/modules/market";
import { SkillIcon } from "./SkillIcon";
import { sourceLabel } from "./skillSources";
import styles from "./ResultCard.module.less";

interface ResultCardProps {
  item: MarketResult;
  progress?: string;
  actionLabel: string;
  actionWithTarget: string;
  ambiguous: boolean;
  onInstall: () => void;
  onOpenDetail: (button: HTMLElement) => void;
}

export const ResultCard = memo(function ResultCard({
  item,
  progress,
  actionLabel,
  actionWithTarget,
  ambiguous,
  onInstall,
  onOpenDetail,
}: ResultCardProps) {
  const { t } = useTranslation();
  const stats = item.stats;
  const downloads = stats?.downloads ?? stats?.installs;
  const action = progress ? t("market.viewTask") : actionWithTarget;
  return (
    <article
      className={`${styles.card} ${layout.tile} ${layout.skillTile}`}
      onClick={(event) => {
        if (
          !event.currentTarget.contains(event.target as Node) ||
          (event.target as Element).closest("button") ||
          window.getSelection()?.toString()
        )
          return;
        onOpenDetail(event.currentTarget.querySelector("button")!);
      }}
    >
      <div className={`${styles.header} ${layout.head}`}>
        <SkillIcon url={item.icon_url} alt={item.name} source={item.source} />
        <div className={styles.identity}>
          <button
            type="button"
            className={styles.name}
            onClick={(event) => onOpenDetail(event.currentTarget)}
          >
            {item.name.split(/(?<=[_/-])/).map((part, index) => (
              <span key={index}>
                {index > 0 && <wbr />}
                {part}
              </span>
            ))}
          </button>
          <div>
            {sourceLabel(item.source, item.source_label)}
            {ambiguous &&
              ` · ${item.slug}${item.version ? " · " + item.version : ""}`}
          </div>
        </div>
        <CommunityFeedback
          origin={skillMarketResource(item)?.origin}
          resourceName={item.name}
          variant="icon"
        />
      </div>
      <p>{item.description || t("market.noDescription")}</p>
      <div className={`${styles.footer} ${layout.foot}`}>
        {downloads != null && String(downloads).trim() !== "" && (
          <span title={t("market.stats.downloads")}>
            <Download size={14} />
            {downloads.toLocaleString()}
          </span>
        )}
        {stats?.stars != null && (
          <span title={t("market.stats.stars")}>
            <Star size={14} />
            {stats.stars.toLocaleString()}
          </span>
        )}
        <button
          type="button"
          className={styles.save}
          data-active={!!progress}
          aria-label={`${item.name} · ${
            progress ? progress + " · " : ""
          }${action}`}
          title={action}
          onClick={onInstall}
        >
          {progress || actionLabel}
        </button>
      </div>
    </article>
  );
});
