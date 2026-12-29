import { useIsMobile } from "@/hooks/useIsMobile";
import { Cascade } from "@/components/interaction/Cascade";
import { Tooltip } from "antd";
import { compactCountFormat } from "@/utils/formatNumber";
import { Card } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import NumberFlow from "@number-flow/react";
import { useReducedMotion } from "motion/react";
import type { ReactNode } from "react";
import { cacheHitRate, formatPercent } from "../../../../utils/cacheUsage";
import styles from "../index.module.less";

interface SummaryCardsProps {
  totalCalls: number;
  totalPromptTokens: number;
  totalCompletionTokens: number;
  totalCacheReadTokens: number;
  totalCacheEligibleInputTokens: number;
}

export function SummaryCards({
  totalCalls,
  totalPromptTokens,
  totalCompletionTokens,
  totalCacheReadTokens,
  totalCacheEligibleInputTokens,
}: SummaryCardsProps) {
  const { t, i18n } = useTranslation();
  // On phones Tooltip maps hover to click, which cancels tap focus.
  const mobile = useIsMobile();
  const reducedMotion = useReducedMotion();
  const number = (value: number) => {
    const flow = (
      <NumberFlow
        value={value}
        locales={i18n.language}
        format={compactCountFormat}
        animated={!reducedMotion}
      />
    );
    const exact = value.toLocaleString(i18n.language);
    if (value.toLocaleString(i18n.language, compactCountFormat) === exact)
      return flow;
    return (
      <Tooltip title={exact} trigger={mobile ? "focus" : ["hover", "focus"]}>
        <span tabIndex={0}>{flow}</span>
      </Tooltip>
    );
  };
  const hitRate = cacheHitRate(
    totalCacheReadTokens,
    totalCacheEligibleInputTokens,
  );

  return (
    <UsageSummaryCards
      grouped
      items={[
        { label: t("tokenUsage.totalCalls"), value: number(totalCalls) },
        {
          label: t("tokenUsage.promptTokens"),
          value: number(totalPromptTokens),
        },
        {
          label: t("tokenUsage.cacheRead"),
          value: number(totalCacheReadTokens),
        },
        { label: t("tokenUsage.cacheHitRate"), value: formatPercent(hitRate) },
        {
          label: t("tokenUsage.completionTokens"),
          value: number(totalCompletionTokens),
        },
      ]}
    />
  );
}

export function UsageSummaryCards({
  items,
  grouped = false,
}: {
  grouped?: boolean;
  items: { label: string; value: ReactNode }[];
}) {
  return (
    <div className={styles.summaryCards}>
      {items.map((item, index) => (
        <Cascade key={item.label} index={index} animate={!grouped}>
          {grouped ? (
            <div className={styles.metric}>
              <div className={styles.cardLabel}>{item.label}</div>
              <div className={styles.cardValue}>{item.value}</div>
            </div>
          ) : (
            <Card className={styles.card}>
              <div className={styles.cardValue}>{item.value}</div>
              <div className={styles.cardLabel}>{item.label}</div>
            </Card>
          )}
        </Cascade>
      ))}
    </div>
  );
}
