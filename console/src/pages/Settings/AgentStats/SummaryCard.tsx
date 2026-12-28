import { useIsMobile } from "@/hooks/useIsMobile";
import { Tooltip } from "antd";
import { useTranslation } from "react-i18next";
import { compactCountFormat } from "../../../utils/formatNumber";
import styles from "./index.module.less";

interface SummaryCardProps {
  value: number | null | undefined;
  label: string;
  tooltip: string;
  formatValue?: (value: number | null | undefined) => string;
}

export function SummaryCard({
  value,
  label,
  tooltip,
  formatValue,
}: SummaryCardProps) {
  const { i18n } = useTranslation();
  // On phones Tooltip maps hover to click, which cancels tap focus.
  const mobile = useIsMobile();
  const count =
    value != null && Number.isFinite(value) && value >= 0 ? value : 0;
  const display = formatValue
    ? formatValue(value)
    : count.toLocaleString(i18n.language, compactCountFormat);
  const exact = !formatValue && count.toLocaleString(i18n.language);
  return (
    <Tooltip
      title={exact && exact !== display ? `${tooltip} · ${exact}` : tooltip}
      placement="bottom"
      trigger={mobile ? "focus" : ["hover", "focus"]}
    >
      <section tabIndex={0} className={styles.card}>
        <div className={styles.cardLabel}>{label}</div>
        <div className={styles.cardValue}>{display}</div>
      </section>
    </Tooltip>
  );
}
