import { useTranslation } from "react-i18next";
import { useMemo } from "react";
import { type Dayjs } from "dayjs";
import { reportLineChart } from "./lineChartChrome";

interface UseTokenTypeConfigProps {
  byDate: Record<
    string,
    {
      prompt_tokens: number;
      completion_tokens: number;
      call_count: number;
    }
  > | null;
  startDate: Dayjs;
  endDate: Dayjs;
  isDark: boolean;
}

export function useTokenTypeConfig({
  byDate,
  startDate,
  endDate,
  isDark,
}: UseTokenTypeConfigProps) {
  const { t } = useTranslation();
  return useMemo(() => {
    if (!byDate || Object.keys(byDate).length === 0) return null;

    const isDarkMode = isDark;

    const allDates: string[] = [];
    let current = startDate.clone();
    while (current.isBefore(endDate) || current.isSame(endDate, "day")) {
      allDates.push(current.format("YYYY-MM-DD"));
      current = current.add(1, "day");
    }

    const input = t("tokenUsage.promptTokens");
    const output = t("tokenUsage.completionTokens");
    const total = t("tokenUsage.totalTokens");

    const chartData: Array<{
      date: string;
      type: string;
      value: number;
    }> = [];

    allDates.forEach((date) => {
      const dayStats = byDate[date] || {
        prompt_tokens: 0,
        completion_tokens: 0,
        call_count: 0,
      };

      chartData.push(
        { date, type: input, value: dayStats.prompt_tokens },
        { date, type: output, value: dayStats.completion_tokens },
        {
          date,
          type: total,
          value: dayStats.prompt_tokens + dayStats.completion_tokens,
        },
      );
    });

    return {
      data: chartData,
      ...reportLineChart({
        isDark: isDarkMode,
        tickCount: Math.min(10, Math.max(3, allDates.length)),
        startDate,
        endDate,
        seriesField: "type",
        legend: {
          itemName: {
            style: {
              fill: isDarkMode ? "rgba(255, 255, 255, 0.85)" : "#333",
              fontSize: 12,
            },
          },
        },
      }),
      height: 224,
    };
  }, [byDate, startDate, endDate, isDark, t]);
}
