import { useRef, useState } from "react";
import dayjs from "dayjs";
import { useTranslation } from "react-i18next";
import type { TokenUsageSummary } from "../api/types/tokenUsage";
import styles from "./sidebarA.module.less";

const compact = new Intl.NumberFormat("en", {
  notation: "compact",
  maximumFractionDigits: 1,
});
export default function SidebarUsageTrend({
  summary,
  start,
}: {
  summary: TokenUsageSummary;
  start: string;
}) {
  const { t } = useTranslation();
  const [day, setDay] = useState<number | null>(null);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = dayjs(start).add(index, "day");
    const stats = summary.by_date?.[date.format("YYYY-MM-DD")];
    return {
      date,
      stats,
      total: stats ? stats.prompt_tokens + stats.completion_tokens : null,
    };
  });
  const peak = Math.max(1, ...days.map((d) => d.total ?? 0));
  const current = day === null ? null : days[day];
  const input = current
    ? current.stats?.prompt_tokens
    : summary.total_prompt_tokens;
  const output = current
    ? current.stats?.completion_tokens
    : summary.total_completion_tokens;
  const calls = current ? current.stats?.call_count : summary.total_calls;
  const total = input == null || output == null ? null : input + output;
  const number = (n?: number) =>
    n == null ? (
      "—"
    ) : (
      <span title={n.toLocaleString()}>{compact.format(n)}</span>
    );
  return (
    <div className={styles.week}>
      <div className={styles.weekHeader}>
        <div aria-live="polite">
          <span>
            {current
              ? current.date.format("YYYY-MM-DD")
              : t("sidebar.rangeTotal")}
          </span>
          <strong>
            {total === null ? t("sidebar.noRecord") : number(total)}
            {total !== null && <small> Tokens</small>}
          </strong>
        </div>
        {day === null ? (
          <span>
            {days[0].date.format("MM/DD")} – {days[6].date.format("MM/DD")}
          </span>
        ) : (
          <button
            type="button"
            onClick={() => {
              buttons.current[day]?.focus();
              setDay(null);
            }}
          >
            {t("sidebar.backToWeek")}
          </button>
        )}
      </div>
      <div className={styles.weekBars}>
        {days.map(({ date, total }, i) => (
          <button
            type="button"
            key={date.format("YYYY-MM-DD")}
            ref={(node) => {
              buttons.current[i] = node;
            }}
            aria-pressed={day === i}
            aria-label={
              date.format("YYYY-MM-DD") +
              " · " +
              (total === null
                ? t("sidebar.noRecord")
                : total.toLocaleString() + " Tokens")
            }
            onClick={() => setDay(day === i ? null : i)}
          >
            <span className={styles.weekPlot}>
              {total === null ? (
                "—"
              ) : total === 0 ? (
                "0"
              ) : (
                <span style={{ height: (total / peak) * 100 + "%" }} />
              )}
            </span>
            <span>{date.format("M/D")}</span>
          </button>
        ))}
      </div>
      {days.some((d) => d.total === null) && (
        <div className={styles.weekNote}>{t("sidebar.missingDays")}</div>
      )}
      <dl className={styles.weekStats}>
        <div>
          <dt>{t("sidebar.usageInput")}</dt>
          <dd>{number(input)}</dd>
        </div>
        <div>
          <dt>{t("sidebar.usageOutput")}</dt>
          <dd>{number(output)}</dd>
        </div>
        <div>
          <dt>{t("sidebar.usageCalls")}</dt>
          <dd>{calls?.toLocaleString() ?? "—"}</dd>
        </div>
      </dl>
    </div>
  );
}
