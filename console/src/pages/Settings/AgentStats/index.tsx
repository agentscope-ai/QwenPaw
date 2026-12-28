import { DateRangeControl } from "@/components/interaction/DateRangeControl";
import { type ReactNode, useEffect, useMemo, useState } from "react";
import { Card, Empty, Button } from "@agentscope-ai/design";
import { Spin, Tooltip } from "antd";
import type { Dayjs } from "dayjs";
import dayjs from "dayjs";
import { useTranslation } from "react-i18next";
import { Column, Pie } from "@ant-design/plots";
import api from "../../../api";
import type { AgentStatsSummary } from "../../../api/types/agentStats";
import { PageShell } from "@/components/PageShell";
import { formatCompact } from "../../../utils/formatNumber";
import { formatPercent } from "../../../utils/cacheUsage";
import { useTheme } from "../../../contexts/ThemeContext";
import { useAgentStore } from "../../../stores/agentStore";
import { getAgentDisplayName } from "../../../utils/agentDisplayName";
import { SummaryCard } from "./SummaryCard";
import { chartTheme } from "../../../utils/chartTheme";
import styles from "./index.module.less";

type ChartDataItem = {
  date: string;
  chats: number;
  activeSessions: number;
  userMessages: number;
  assistantMessages: number;
  toolCalls: number;
  agentPromptTokens: number;
  agentCompletionTokens: number;
  agentCacheReadTokens: number;
  agentLlmCalls: number;
};

interface ColumnSeries {
  key: Exclude<keyof ChartDataItem, "date">;
  label: string;
}

function formatDateLabel(dateStr: string, crossesYear: boolean): string {
  const date = dayjs(dateStr);
  return crossesYear ? date.format("YY/MM-DD") : date.format("MM-DD");
}

function getColumnConfig(
  chartData: ChartDataItem[],
  series: ColumnSeries[],
  colors: string[],
  isDarkMode: boolean,
  crossesYear: boolean,
  options?: {
    yAxisFormatter?: (v: number) => string;
    tooltipFormatter?: (v: number) => string;
  },
) {
  const config = {
    data: chartData.flatMap((d) =>
      series.map((s) => ({
        date: d.date,
        value: d[s.key],
        category: s.label,
      })),
    ),
    xField: "date",
    yField: "value",
    seriesField: "category",
    colorField: "category",
    isGroup: true,
    height: 184,
    autoFit: true,
    theme: isDarkMode ? "dark" : "light",
    legend: {
      color: { position: "top" as const, ...chartTheme(isDarkMode).legend },
    },
    scale: {
      color: { range: colors },
    },
    axis: {
      x: {
        ...chartTheme(isDarkMode).axis,
        labelFormatter: (d: string) => formatDateLabel(d, crossesYear),
      },
      y: {
        ...chartTheme(isDarkMode).axis,
        ...(options?.yAxisFormatter
          ? { labelFormatter: options.yAxisFormatter }
          : {}),
      },
    },
    tooltip: {
      title: "date",
      items: [
        (datum: { date: string; value: number; category: string }) => ({
          name: datum.category,
          value: options?.tooltipFormatter
            ? options.tooltipFormatter(datum.value)
            : datum.value?.toLocaleString(),
        }),
      ],
    },
  };

  return config;
}

type ChartRow =
  | { date: string; category: string; value: number }
  | { date: string; segment: string; displayValue: number }
  | { channel: string; value: number };

// Read the same values as the chart tooltips, including the full input
// amount rather than just the non-cached segment of a stacked bar.
function ChartReader({
  label,
  rows,
  children,
}: {
  label: string;
  rows: ChartRow[];
  children: ReactNode;
}) {
  const samples = useMemo(() => {
    const groups = new Map<string, string[]>();
    for (const row of rows) {
      const key = "date" in row ? row.date : row.channel;
      const name =
        "segment" in row ? row.segment : "category" in row ? row.category : "";
      const value = "displayValue" in row ? row.displayValue : row.value;
      const fields = groups.get(key) ?? [];
      fields.push([name, value?.toLocaleString() ?? "—"].join(" ").trim());
      groups.set(key, fields);
    }
    return Array.from(groups, ([key, fields]) => [key, ...fields].join(" · "));
  }, [rows]);
  const [cursor, setCursor] = useState<number>();
  const last = samples.length - 1;
  const current = Math.min(cursor ?? last, last);
  return (
    <div
      className={styles.reader}
      role="group"
      aria-label={label}
      tabIndex={last >= 0 ? 0 : undefined}
      aria-keyshortcuts="ArrowLeft ArrowRight Home End Escape"
      onFocus={(e) => {
        if (
          e.target === e.currentTarget &&
          e.currentTarget.matches(":focus-visible")
        )
          setCursor(last);
      }}
      onBlur={() => setCursor(undefined)}
      onKeyDown={(e) => {
        if (
          e.target !== e.currentTarget ||
          e.altKey ||
          e.ctrlKey ||
          e.metaKey ||
          last < 0
        )
          return;
        if (e.key === "Escape") {
          setCursor(undefined);
          return;
        }
        const keys: Record<string, number> = {
          Home: 0,
          End: last,
          ArrowLeft: current - 1,
          ArrowRight: current + 1,
        };
        if (!Object.prototype.hasOwnProperty.call(keys, e.key)) return;
        e.preventDefault();
        setCursor(Math.min(last, Math.max(0, keys[e.key])));
      }}
    >
      {children}
      {cursor !== undefined && last >= 0 && (
        <output className={styles.readout}>{samples[current]}</output>
      )}
    </div>
  );
}

function AgentStatsPage() {
  const { t } = useTranslation();
  const { isDark: isDarkMode } = useTheme();

  const { selectedAgent, agents, refreshAgents } = useAgentStore();
  useEffect(() => {
    // The collapsed navigation may not mount the agent selector.
    if (!agents.length)
      void refreshAgents().catch(() => {
        // The selected ID still identifies the scope when names are unavailable.
      });
  }, [agents.length, refreshAgents]);
  const selectedAgentInfo = agents.find((a) => a.id === selectedAgent);
  const agentName = selectedAgentInfo
    ? getAgentDisplayName(selectedAgentInfo, t)
    : selectedAgent;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<AgentStatsSummary | null>(null);
  const [startDate, setStartDate] = useState<Dayjs>(dayjs().subtract(6, "day"));
  const [endDate, setEndDate] = useState<Dayjs>(dayjs());

  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let current = true;
    setLoading(true);
    setError(null);
    setData(null);
    async function load() {
      try {
        const summary = await api.getAgentStats({
          start_date: startDate.format("YYYY-MM-DD"),
          end_date: endDate.format("YYYY-MM-DD"),
        });
        if (current) setData(summary);
      } catch {
        if (current) setError(t("agentStats.loadFailed"));
      } finally {
        if (current) setLoading(false);
      }
    }
    void load();
    return () => {
      current = false;
    };
  }, [selectedAgent, startDate, endDate, retry, t]);

  const handleDateChange = (dates: [Dayjs | null, Dayjs | null] | null) => {
    const newStart = dates?.[0] || startDate;
    const newEnd = dates?.[1] || endDate;
    if (dates?.[0]) setStartDate(newStart);
    if (dates?.[1]) setEndDate(newEnd);
  };

  const crossesYear = useMemo(
    () => startDate.year() !== endDate.year(),
    [startDate, endDate],
  );

  const chartData = useMemo(() => {
    if (!data?.by_date) return [];
    return data.by_date.map((d) => ({
      date: d.date,
      chats: d.chats,
      activeSessions: d.active_sessions,
      userMessages: d.user_messages,
      assistantMessages: d.assistant_messages,
      toolCalls: d.tool_calls,
      agentPromptTokens: d.agent_prompt_tokens ?? 0,
      agentCompletionTokens: d.agent_completion_tokens ?? 0,
      agentCacheReadTokens: d.agent_cache_read_tokens,
      agentLlmCalls: d.agent_llm_calls ?? 0,
    }));
  }, [data?.by_date]);

  const hasData =
    data &&
    ((data.total_active_sessions ?? 0) > 0 ||
      (data.total_messages ?? 0) > 0 ||
      (data.total_tool_calls ?? 0) > 0 ||
      (data.agent_llm_calls ?? 0) > 0);

  const messageColumnConfig = useMemo(
    () =>
      getColumnConfig(
        chartData,
        [
          { key: "userMessages", label: t("agentStats.userMessages") },
          {
            key: "assistantMessages",
            label: t("agentStats.assistantMessages"),
          },
        ],
        [chartTheme(isDarkMode).series[1], chartTheme(isDarkMode).series[0]],
        isDarkMode,
        crossesYear,
      ),
    [chartData, t, isDarkMode, crossesYear],
  );

  const chatColumnConfig = useMemo(
    () =>
      getColumnConfig(
        chartData,
        [
          { key: "chats", label: t("agentStats.newSessions") },
          { key: "activeSessions", label: t("agentStats.activeSessions") },
        ],
        chartTheme(isDarkMode).series.slice(0, 2),
        isDarkMode,
        crossesYear,
      ),
    [chartData, t, isDarkMode, crossesYear],
  );

  const agentTokenColumnConfig = useMemo(() => {
    const inputLabel = t("agentStats.totalInputTokens");
    const outputLabel = t("agentStats.completionTokens");
    const cacheHitLabel = t("tokenUsage.cacheRead");
    const tokenData = chartData.flatMap((day) => {
      const cacheHit = Math.min(
        Math.max(day.agentCacheReadTokens, 0),
        day.agentPromptTokens,
      );
      return [
        {
          date: day.date,
          value: cacheHit,
          displayValue: cacheHit,
          barType: inputLabel,
          segment: cacheHitLabel,
        },
        {
          date: day.date,
          value: Math.max(day.agentPromptTokens - cacheHit, 0),
          displayValue: day.agentPromptTokens,
          barType: inputLabel,
          segment: inputLabel,
        },
        {
          date: day.date,
          value: day.agentCompletionTokens,
          displayValue: day.agentCompletionTokens,
          barType: outputLabel,
          segment: outputLabel,
        },
      ];
    });

    return {
      data: tokenData,
      xField: "date",
      yField: "value",
      seriesField: "barType",
      colorField: "segment",
      stack: {
        groupBy: ["x", "series"],
        series: false,
      },
      height: 184,
      autoFit: true,
      theme: isDarkMode ? "dark" : "light",
      legend: {
        color: { position: "top" as const, ...chartTheme(isDarkMode).legend },
      },
      style: { stroke: chartTheme(isDarkMode).separator, lineWidth: 1 },
      scale: {
        color: {
          domain: [inputLabel, cacheHitLabel, outputLabel],
          range: chartTheme(isDarkMode).series.slice(1, 4),
        },
      },
      axis: {
        x: {
          ...chartTheme(isDarkMode).axis,
          labelFormatter: (date: string) => formatDateLabel(date, crossesYear),
        },
        y: { ...chartTheme(isDarkMode).axis, labelFormatter: formatCompact },
      },
      tooltip: {
        title: "date",
        items: [
          (datum: { displayValue: number; segment: string }) => ({
            name: datum.segment,
            value: formatCompact(datum.displayValue),
          }),
        ],
      },
    };
  }, [chartData, t, isDarkMode, crossesYear]);

  const llmToolColumnConfig = useMemo(
    () =>
      getColumnConfig(
        chartData,
        [
          {
            key: "agentLlmCalls",
            label: t("agentStats.currentAgentLlmCalls"),
          },
          { key: "toolCalls", label: t("agentStats.toolCalls") },
        ],
        [chartTheme(isDarkMode).series[4], chartTheme(isDarkMode).series[2]],
        isDarkMode,
        crossesYear,
      ),
    [chartData, t, isDarkMode, crossesYear],
  );

  const channelCharts = useMemo(() => {
    const channels = data?.channel_stats;
    if (!channels?.length) return null;
    const config = (field: "session_count" | "total_messages") => {
      const values = new Map(
        channels.map((item) => [item.channel, item[field]]),
      );
      return {
        data: channels.map((item) => ({
          channel: item.channel,
          value: Number(item[field]),
        })),
        height: 240,
        autoFit: true,
        angleField: "value",
        colorField: "channel",
        innerRadius: 0.62,
        style: { stroke: chartTheme(isDarkMode).separator, lineWidth: 1 },
        scale: { color: { range: chartTheme(isDarkMode).series } },
        theme: isDarkMode ? "dark" : "light",
        legend: {
          color: {
            position: "bottom" as const,
            ...chartTheme(isDarkMode).legend,
            labelFormatter: (channel: string) =>
              `${channel}  ${values.get(channel)?.toLocaleString() ?? "—"}`,
          },
        },
      };
    };
    return {
      sessions: config("session_count"),
      messages: config("total_messages"),
    };
  }, [data?.channel_stats, isDarkMode]);

  return (
    <PageShell
      title={t("agentStats.title")}
      className={styles.page}
      contentClassName={styles.content}
    >
      <div className={styles.report}>
        <div className={styles.filters}>
          <h2 className={styles.scope}>{agentName}</h2>
          <DateRangeControl
            value={[startDate, endDate]}
            onChange={handleDateChange}
            className={styles.datePicker}
            classNames={{ popup: { root: styles.calendar } }}
          />
        </div>
        {error ? (
          <div className={styles.error} role="alert">
            <p>{error}</p>
            <Button type="primary" onClick={() => setRetry((n) => n + 1)}>
              {t("agentStats.retry")}
            </Button>
          </div>
        ) : loading ? (
          <div className={styles.loading} role="status">
            <Spin />
            <p>{t("common.loading")}</p>
          </div>
        ) : hasData ? (
          <>
            <div className={styles.summaryCards}>
              <SummaryCard
                value={data.total_active_sessions}
                label={t("agentStats.totalSessions")}
                tooltip={t("agentStats.totalSessionsTooltip")}
              />
              <SummaryCard
                value={data.total_messages}
                label={t("agentStats.totalMessages")}
                tooltip={t("agentStats.totalMessagesTooltip")}
              />
              <SummaryCard
                value={data.agent_prompt_tokens ?? 0}
                label={t("agentStats.promptTokens")}
                tooltip={t("agentStats.currentAgentPromptTokensTooltip")}
              />
              <SummaryCard
                value={data.agent_cache_hit_rate}
                label={t("tokenUsage.cacheHitRate")}
                tooltip={t("agentStats.currentAgentCacheHitRateTooltip")}
                formatValue={(value) => formatPercent(value ?? null)}
              />
              <SummaryCard
                value={data.agent_completion_tokens ?? 0}
                label={t("agentStats.completionTokens")}
                tooltip={t("agentStats.currentAgentCompletionTokensTooltip")}
              />
              <SummaryCard
                value={data.agent_llm_calls ?? 0}
                label={t("agentStats.currentAgentLlmCalls")}
                tooltip={t("agentStats.currentAgentLlmCallsTooltip")}
              />
              <SummaryCard
                value={data.total_tool_calls}
                label={t("agentStats.toolCalls")}
                tooltip={t("agentStats.toolCallsTooltip")}
              />
            </div>

            <div className={styles.trendRow}>
              <Card
                className={styles.chartCard}
                title={
                  <Tooltip
                    title={t("agentStats.messageTrendTooltip")}
                    placement="bottom"
                  >
                    <span tabIndex={0} className={styles.chartTitle}>
                      {t("agentStats.messageTrend")}
                    </span>
                  </Tooltip>
                }
              >
                <ChartReader
                  label={t("agentStats.messageTrend")}
                  rows={messageColumnConfig.data}
                >
                  <Column {...messageColumnConfig} />
                </ChartReader>
              </Card>

              <Card
                className={styles.chartCard}
                title={
                  <Tooltip
                    title={t("agentStats.sessionTrendTooltip")}
                    placement="bottom"
                  >
                    <span tabIndex={0} className={styles.chartTitle}>
                      {t("agentStats.sessionTrend")}
                    </span>
                  </Tooltip>
                }
              >
                <ChartReader
                  label={t("agentStats.sessionTrend")}
                  rows={chatColumnConfig.data}
                >
                  <Column {...chatColumnConfig} />
                </ChartReader>
              </Card>

              <Card
                className={styles.chartCard}
                title={
                  <Tooltip
                    title={t("agentStats.currentAgentTokenTrendTooltip")}
                    placement="bottom"
                  >
                    <span tabIndex={0} className={styles.chartTitle}>
                      {t("agentStats.tokenTrend")}
                    </span>
                  </Tooltip>
                }
              >
                <ChartReader
                  label={t("agentStats.tokenTrend")}
                  rows={agentTokenColumnConfig.data}
                >
                  <Column {...agentTokenColumnConfig} />
                </ChartReader>
              </Card>

              <Card
                className={styles.chartCard}
                title={
                  <Tooltip
                    title={t("agentStats.llmAndToolTrendTooltip")}
                    placement="bottom"
                  >
                    <span tabIndex={0} className={styles.chartTitle}>
                      {t("agentStats.llmAndToolTrend")}
                    </span>
                  </Tooltip>
                }
              >
                <ChartReader
                  label={t("agentStats.llmAndToolTrend")}
                  rows={llmToolColumnConfig.data}
                >
                  <Column {...llmToolColumnConfig} />
                </ChartReader>
              </Card>
            </div>

            {channelCharts && (
              <div className={styles.pieChartsRow}>
                {channelCharts.sessions && (
                  <Card
                    className={styles.chartCard}
                    title={
                      <Tooltip
                        title={t("agentStats.sessionsByChannelTooltip")}
                        placement="bottom"
                      >
                        <span tabIndex={0} className={styles.chartTitle}>
                          {t("agentStats.sessionsByChannel")}
                        </span>
                      </Tooltip>
                    }
                  >
                    <ChartReader
                      label={t("agentStats.sessionsByChannel")}
                      rows={channelCharts.sessions.data}
                    >
                      <Pie {...channelCharts.sessions} />
                    </ChartReader>
                  </Card>
                )}

                {channelCharts.messages && (
                  <Card
                    className={styles.chartCard}
                    title={
                      <Tooltip
                        title={t("agentStats.messagesByChannelTooltip")}
                        placement="bottom"
                      >
                        <span tabIndex={0} className={styles.chartTitle}>
                          {t("agentStats.messagesByChannel")}
                        </span>
                      </Tooltip>
                    }
                  >
                    <ChartReader
                      label={t("agentStats.messagesByChannel")}
                      rows={channelCharts.messages.data}
                    >
                      <Pie {...channelCharts.messages} />
                    </ChartReader>
                  </Card>
                )}
              </div>
            )}
          </>
        ) : (
          <Empty
            description={t("agentStats.noData")}
            style={{ marginTop: 48 }}
          />
        )}
      </div>
    </PageShell>
  );
}

export default AgentStatsPage;
