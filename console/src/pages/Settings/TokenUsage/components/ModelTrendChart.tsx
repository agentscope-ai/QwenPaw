import type { LineConfig } from "@ant-design/plots";
import { Card } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import { SnapTrend } from "@/components/interaction/SnapTrend";
import styles from "../index.module.less";

interface ModelTrendChartProps {
  direct?: boolean;
  chartConfig: LineConfig | null;
}

export function ModelTrendChart({ chartConfig, direct }: ModelTrendChartProps) {
  const { t } = useTranslation();

  if (!chartConfig) return null;

  return (
    <Card
      className={styles.chartCard}
      title={
        <span className={styles.chartTitle}>{t("tokenUsage.modelTrend")}</span>
      }
    >
      <SnapTrend
        readoutLabel={t("tokenUsage.dailyUsage")}
        config={chartConfig}
        direct={direct}
        label={t(direct ? "tokenUsage.modelTrend" : "tokenUsage.date")}
      />
    </Card>
  );
}
