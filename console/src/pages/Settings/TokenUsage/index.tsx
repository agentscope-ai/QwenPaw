import { DateRangeControl } from "@/components/interaction/DateRangeControl";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { DatePicker, Segmented, Tooltip } from "antd";
import { Card } from "@agentscope-ai/design";
import { Line } from "@ant-design/plots";
import { useTranslation } from "react-i18next";
import dayjs, { type Dayjs } from "dayjs";
import { useTheme } from "../../../contexts/ThemeContext";
import api from "../../../api";
import type { TokenUsageRecord } from "../../../api/types/tokenUsage";
import type { LlmToolDaily } from "../../../api/modules/agentStats";
import { PageShell } from "@/components/PageShell";
import { PageHeader } from "@/components/PageHeader";
import {
  LoadingState,
  SummaryCards,
  ModelTrendChart,
  TokenTypeChart,
  DataTables,
  EmptyState,
} from "./components";
import { useAgentStore } from "../../../stores/agentStore";
import { getAgentDisplayName } from "../../../utils/agentDisplayName";
import { useDataAggregation } from "./hooks/useDataAggregation";
import { reportLineChart } from "./hooks/lineChartChrome";
import { useModelTrendConfig } from "./hooks/useModelTrendConfig";
import { useTokenTypeConfig } from "./hooks/useTokenTypeConfig";
import { buildByDateRows } from "./tokenUsageRows";
import { ChartNoAxesCombined, CalendarDays } from "lucide-react";
import { UsageActivity } from "./components/UsageActivity";

import styles from "./index.module.less";

const DEFAULT_DAYS = 7;

// Ref detachment runs before React removes the focused element.
// Wait for the commit to distinguish removals from ref reattachment.
function useFocusOwner(detached: { current: Element | null }) {
  const owner = useRef<HTMLElement | null>(null);
  return useCallback(
    (node: HTMLElement | null) => {
      if (!node && owner.current?.contains(document.activeElement)) {
        detached.current = document.activeElement;
      }
      owner.current = node;
    },
    [detached],
  );
}

function TokenUsagePage() {
  const { t } = useTranslation();
  const { isDark } = useTheme();
  const [chartView, setChartView] = useState<"trends" | "activity">("trends");
  const [series, setSeries] = useState<"model" | "type" | "call" | "compare">(
    "model",
  );
  const [activityYear, setActivityYear] = useState(dayjs().year());
  const agents = useAgentStore((state) => state.agents);
  const refreshAgents = useAgentStore((state) => state.refreshAgents);
  useEffect(() => {
    if (!agents.length) {
      // A collapsed sidebar may leave the agent directory unloaded.
      void refreshAgents().catch(() => {
        // Details retain the agent ID if the directory is unavailable.
      });
    }
  }, [agents.length, refreshAgents]);
  const agentsById = useMemo(
    () => new Map(agents.map((agent) => [agent.id, agent])),
    [agents],
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [records, setRecords] = useState<TokenUsageRecord[]>([]);
  const [llmToolDays, setLlmToolDays] = useState<LlmToolDaily[] | null>(null);
  const [trendLoading, setTrendLoading] = useState(true);
  const [trendError, setTrendError] = useState(false);
  const [startDate, setStartDate] = useState<Dayjs>(
    dayjs().subtract(DEFAULT_DAYS - 1, "day"),
  );
  const [endDate, setEndDate] = useState<Dayjs>(dayjs());
  const detailsAbortRef = useRef<AbortController | null>(null);
  const trendAbortRef = useRef<AbortController | null>(null);

  const dateRange = useMemo(
    () => ({
      start_date: (chartView === "activity"
        ? dayjs().year(activityYear).startOf("year")
        : startDate
      ).format("YYYY-MM-DD"),
      end_date: (chartView === "activity"
        ? activityYear === dayjs().year()
          ? dayjs()
          : dayjs().year(activityYear).endOf("year")
        : endDate
      ).format("YYYY-MM-DD"),
    }),
    [startDate, endDate, chartView, activityYear],
  );

  const fetchTrend = useCallback(async () => {
    trendAbortRef.current?.abort();
    const controller = new AbortController();
    trendAbortRef.current = controller;
    const { signal } = controller;
    setTrendLoading(true);
    try {
      const data = await api.getGlobalLlmToolTrend(dateRange, { signal });
      if (signal.aborted) return;
      setTrendError(false);
      setLlmToolDays(data);
    } catch (err) {
      if (signal.aborted) return;
      console.error("Failed to load llm/tool trend:", err);
      setLlmToolDays(null);
      setTrendError(true);
    } finally {
      if (!signal.aborted) setTrendLoading(false);
    }
  }, [dateRange]);

  const fetchDetails = useCallback(async () => {
    detailsAbortRef.current?.abort();
    const controller = new AbortController();
    detailsAbortRef.current = controller;
    const { signal } = controller;
    setLoading(true);
    try {
      const data = await api.getTokenUsageDetails(dateRange, { signal });
      if (signal.aborted) return;
      setError(false);
      setRecords(data);
    } catch (err) {
      if (signal.aborted) return;
      console.error("Failed to load token usage:", err);
      setRecords([]);
      setError(true);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [dateRange]);

  useLayoutEffect(() => {
    // Invalidate both sources before painting a different range. Retrying
    // only one source must keep the other result and its controls mounted.
    setError(false);
    setTrendError(false);
    void fetchDetails();
    if (chartView === "trends") void fetchTrend();
    return () => {
      detailsAbortRef.current?.abort();
      trendAbortRef.current?.abort();
    };
  }, [chartView, fetchDetails, fetchTrend]);

  const handleDateChange = (dates: [Dayjs | null, Dayjs | null] | null) => {
    if (!dates || !dates[0] || !dates[1]) {
      return;
    }
    setStartDate(dates[0]);
    setEndDate(dates[1]);
  };

  const aggregatedData = useDataAggregation(records);

  const modelTrendConfig = useModelTrendConfig({
    byDateModel: aggregatedData?.by_date_model ?? null,
    startDate,
    endDate,
    isDark,
  });

  const tokenTypeConfig = useTokenTypeConfig({
    byDate: aggregatedData?.by_date ?? null,
    startDate,
    endDate,
    isDark,
  });

  const llmToolConfig = useMemo(() => {
    const days = llmToolDays ?? [];
    const llmLabel = t("tokenUsage.recordedTurnsAllAgents");
    const toolLabel = t("tokenUsage.toolCalls");
    return {
      data: days.flatMap((row) => [
        { date: row.date, type: llmLabel, value: row.agent_llm_calls },
        { date: row.date, type: toolLabel, value: row.tool_calls },
      ]),
      ...reportLineChart({
        isDark,
        tickCount: Math.min(10, Math.max(3, days.length)),
        startDate,
        endDate,
        seriesField: "type",
        colors: isDark ? ["#ffad66", "#c59e80"] : ["#b54c08", "#2463ac"],
      }),
    };
  }, [llmToolDays, startDate, endDate, isDark, t]);

  const byModelData = useMemo(() => {
    if (!aggregatedData?.by_model) return [];
    return Object.entries(aggregatedData.by_model).map(([key, stats]) => ({
      key,
      model: key,
      prompt_tokens: stats.prompt_tokens,
      completion_tokens: stats.completion_tokens,
      cache_read_tokens: stats.cache_read_tokens,
      cache_eligible_input_tokens: stats.cache_eligible_input_tokens,
      call_count: stats.call_count,
    }));
  }, [aggregatedData?.by_model]);

  const byDateData = useMemo(
    () => buildByDateRows(aggregatedData?.by_date),
    [aggregatedData?.by_date],
  );

  const byAgentData = useMemo(() => {
    if (!aggregatedData?.by_agent) return [];
    return Object.entries(aggregatedData.by_agent)
      .map(([key, stats]) => {
        const agentId = stats.agent_id;
        let agent: string;
        if (!agentId) {
          agent = t("tokenUsage.unattributed");
        } else {
          const profile = agentsById.get(agentId);
          agent = profile ? getAgentDisplayName(profile, t) : agentId;
        }
        return {
          key,
          agent,
          prompt_tokens: stats.prompt_tokens,
          completion_tokens: stats.completion_tokens,
          cache_read_tokens: stats.cache_read_tokens,
          cache_eligible_input_tokens: stats.cache_eligible_input_tokens,
          call_count: stats.call_count,
        };
      })
      .sort(
        (a, b) =>
          b.prompt_tokens +
          b.completion_tokens -
          (a.prompt_tokens + a.completion_tokens),
      );
  }, [aggregatedData?.by_agent, agentsById, t]);

  const tablesEmpty = byModelData.length === 0 && byDateData.length === 0;

  const trendEmpty = (llmToolDays ?? []).every(
    (day) => day.agent_llm_calls === 0 && day.tool_calls === 0,
  );
  const preparing = loading && !error;
  const showTrend =
    chartView === "trends" &&
    (preparing || trendLoading || trendError || !trendEmpty || !tablesEmpty);
  const canChoose = preparing || (!!aggregatedData && !tablesEmpty && !error);
  const showCalls =
    showTrend && (!canChoose || series === "call" || series === "compare");
  const busy = loading || (chartView === "trends" && trendLoading);
  const report = useRef<HTMLDivElement>(null);
  const detached = useRef<Element | null>(null);
  const detachedRetry = useRef<Element | null>(null);
  // Key each alert separately from its loading state so the retry button
  // is still attached when the owner ref records keyboard focus.
  const trackRetry = useFocusOwner(detachedRetry);
  const trackDetails = useFocusOwner(detached);
  const trackBreakdown = useFocusOwner(detached);
  const trackCharts = useFocusOwner(detached);
  const trackCallTitle = useFocusOwner(detached);
  useLayoutEffect(() => {
    const retry = detachedRetry.current;
    detachedRetry.current = null;
    const previous = retry ?? detached.current;
    detached.current = null;
    if (
      previous &&
      !previous.isConnected &&
      document.activeElement === document.body
    ) {
      // The same retry action moves between the calls card and the series bar.
      const target =
        retry &&
        report.current?.querySelector<HTMLButtonElement>(
          "[data-calls-error] button:enabled",
        );
      if (target) target.focus();
      else
        report.current
          ?.querySelector<HTMLInputElement>("input:not([type=radio]):enabled")
          ?.focus();
    }
  });
  const title = t("tokenUsage.title");
  const controls = (
    <div className={styles.toolbar}>
      <Segmented
        value={chartView}
        onChange={setChartView}
        options={[
          {
            value: "trends",
            label: t("tokenUsage.trends", "Trends"),
            icon: <ChartNoAxesCombined size={15} />,
          },
          {
            value: "activity",
            label: t("tokenUsage.activity", "Activity"),
            icon: <CalendarDays size={15} />,
          },
        ]}
      />
      {chartView === "activity" ? (
        <DatePicker
          picker="year"
          classNames={{ popup: { root: styles.yearPopup } }}
          allowClear={false}
          value={dayjs().year(activityYear)}
          onChange={(value) => {
            if (value) setActivityYear(value.year());
          }}
          disabledDate={(current) => current.year() > dayjs().year()}
          aria-label={t("tokenUsage.year", "Year")}
        />
      ) : (
        <DateRangeControl
          maxDays={365}
          classNames={{
            popup: { root: styles.mobileRangePopup },
          }}
          presets={[DEFAULT_DAYS, 30, 90, 365].map((days) => ({
            label: t("tokenUsage.lastDays", {
              count: days,
              defaultValue: "Last {{count}} days",
            }),
            value: [dayjs().subtract(days - 1, "day"), dayjs()],
          }))}
          value={[startDate, endDate]}
          onChange={handleDateChange}
        />
      )}
    </div>
  );

  return (
    <PageShell title={title} mode="compat">
      <div className={styles.container} data-settings-frame="" ref={report}>
        <PageHeader current={title} extra={controls} />

        <div className={styles.content}>
          <div className={styles.report} aria-busy={busy}>
            <div className={styles.totals}>
              {loading ? (
                <div role="status">
                  <LoadingState message={t("common.loading", "Loading...")} />
                </div>
              ) : error ? (
                <div key="detailsError" ref={trackDetails} role="alert">
                  <LoadingState
                    message={t("tokenUsage.loadFailed")}
                    error
                    retryLabel={t("common.retry")}
                    onRetry={fetchDetails}
                  />
                </div>
              ) : (
                aggregatedData && (
                  <SummaryCards
                    totalCalls={aggregatedData.total_calls}
                    totalPromptTokens={aggregatedData.total_prompt_tokens}
                    totalCompletionTokens={
                      aggregatedData.total_completion_tokens
                    }
                    totalCacheReadTokens={
                      aggregatedData.total_cache_read_tokens
                    }
                    totalCacheEligibleInputTokens={
                      aggregatedData.total_cache_eligible_input_tokens
                    }
                  />
                )
              )}
            </div>
            {chartView === "trends" && canChoose && (
              <div
                ref={trackBreakdown}
                className={styles.trendOptions}
                role="group"
                aria-label={t("tokenUsage.trendChoice")}
              >
                {(["model", "type", "call", "compare"] as const).map((key) => (
                  <button
                    type="button"
                    key={key}
                    aria-pressed={key === series}
                    onClick={() => setSeries(key)}
                  >
                    {t("tokenUsage." + key + "Series")}
                  </button>
                ))}
              </div>
            )}

            {chartView === "activity"
              ? !loading &&
                !error && (
                  <UsageActivity
                    key={activityYear}
                    records={records}
                    startDate={dayjs().year(activityYear).startOf("year")}
                    endDate={dayjs().year(activityYear).endOf("year")}
                  />
                )
              : canChoose && (
                  <>
                    {trendError &&
                      !showCalls &&
                      (trendLoading ? (
                        <div role="status">{t("common.loading")}</div>
                      ) : (
                        <div
                          role="alert"
                          key="callsWarning"
                          ref={trackRetry}
                          data-calls-error=""
                          className={styles.callWarning}
                        >
                          {t("tokenUsage.callsUnavailable")}
                          <button
                            type="button"
                            onClick={() => void fetchTrend()}
                          >
                            {t("common.retry")}
                          </button>
                        </div>
                      ))}

                    {!loading && series !== "call" && (
                      <div
                        ref={trackCharts}
                        className={
                          series === "compare" ? styles.trendRow : undefined
                        }
                      >
                        {series !== "type" && (
                          <ModelTrendChart
                            direct
                            chartConfig={modelTrendConfig}
                          />
                        )}
                        {series !== "model" && (
                          <TokenTypeChart chartConfig={tokenTypeConfig} />
                        )}
                      </div>
                    )}
                  </>
                )}
            {showCalls && !(loading && trendLoading) && (
              <Card
                className={styles.chartCard}
                title={
                  <Tooltip title={t("tokenUsage.llmAndToolTrendTooltip")}>
                    <span
                      ref={trackCallTitle}
                      tabIndex={0}
                      className={styles.chartTitle}
                    >
                      {t("tokenUsage.llmAndToolTrend")}
                    </span>
                  </Tooltip>
                }
              >
                {trendLoading ? (
                  <div role="status">
                    <LoadingState message={t("common.loading", "Loading...")} />
                  </div>
                ) : trendError ? (
                  <div
                    key="callsError"
                    ref={trackRetry}
                    data-calls-error=""
                    role="alert"
                  >
                    <LoadingState
                      message={t("tokenUsage.llmAndToolTrendLoadFailed")}
                      error
                      retryLabel={t("common.retry")}
                      onRetry={fetchTrend}
                    />
                  </div>
                ) : trendEmpty ? (
                  <EmptyState message={t("tokenUsage.callsEmpty")} />
                ) : (
                  <Line {...llmToolConfig} height={224} />
                )}
              </Card>
            )}

            {!loading &&
              !error &&
              (tablesEmpty ? (
                chartView === "trends" && (
                  <EmptyState message={t("tokenUsage.noData")} />
                )
              ) : (
                <DataTables
                  byModelData={byModelData}
                  byDateData={byDateData}
                  byAgentData={byAgentData}
                />
              ))}
          </div>
        </div>
      </div>
    </PageShell>
  );
}

export default TokenUsagePage;
