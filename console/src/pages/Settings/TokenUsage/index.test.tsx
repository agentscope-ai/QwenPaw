/**
 * TokenUsagePage — settings page composing the token usage dashboard.
 * Covers the loading/error/empty states, details fetch failures with
 * retry, summary card totals, the model/date/agent table row building
 * (including unattributed and named agents), the llm/tool trend card
 * (loading, error with retry, all-zero empty, data) and date range
 * changes re-fetching both endpoints.
 *
 * The presentational children are stubbed with prop capture; the charts
 * and date picker are minimal drivers.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import dayjs, { type Dayjs } from "dayjs";
import { act } from "react";
type TableProps = React.ComponentProps<
  typeof import("./components").DataTables
>;
type DateChange = (dates: [Dayjs | null, Dayjs | null] | null) => void;

const apiMocks = vi.hoisted(() => ({
  getTokenUsageDetails: vi.fn(),
  getGlobalLlmToolTrend: vi.fn(),
}));

vi.mock("../../../api", () => ({ default: apiMocks }));

const stableT = vi.hoisted(
  () => (key: string, fallback?: string) =>
    typeof fallback === "string" && !fallback.includes("{") ? fallback : key,
);
const stableMessage = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: stableMessage }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: stableT,
    i18n: { resolvedLanguage: "en", changeLanguage: vi.fn(), language: "en" },
  }),
}));

vi.mock("../../../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));

const agentStore = vi.hoisted(() => ({
  agents: [{ id: "agent-a", name: "Agent A" }],
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: (selector: (s: typeof agentStore) => unknown) =>
    selector(agentStore),
}));

vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({
    current,
    extra,
  }: {
    current: string;
    extra: React.ReactNode;
  }) =>
    React.createElement(
      "div",
      { "data-testid": "page-header" },
      current,
      extra,
    ),
}));

const capturedProps = vi.hoisted(() => ({
  summary: null as Record<string, unknown> | null,
  tables: null as TableProps | null,
  modelTrend: null as Record<string, unknown> | null,
  tokenType: null as Record<string, unknown> | null,
  line: null as Record<string, unknown> | null,
}));

vi.mock("./components", () => ({
  LoadingState: ({
    message,
    error,
    onRetry,
  }: {
    message: string;
    error?: boolean;
    onRetry?: () => void;
  }) =>
    React.createElement(
      "div",
      { "data-testid": "loading-state", "data-error": String(!!error) },
      message,
      error &&
        React.createElement(
          "button",
          { onClick: onRetry, "data-testid": "retry" },
          "retry",
        ),
    ),
  EmptyState: ({ message }: { message: string }) =>
    React.createElement("div", { "data-testid": "empty-state" }, message),
  SummaryCards: (props: Record<string, unknown>) => {
    capturedProps.summary = props;
    return React.createElement("div", { "data-testid": "summary-cards" });
  },
  ModelTrendChart: (props: Record<string, unknown>) => {
    capturedProps.modelTrend = props;
    return React.createElement("div", { "data-testid": "model-trend-chart" });
  },
  TokenTypeChart: (props: Record<string, unknown>) => {
    capturedProps.tokenType = props;
    return React.createElement("div", { "data-testid": "token-type-chart" });
  },
  DataTables: (props: TableProps) => {
    capturedProps.tables = props;
    return React.createElement("div", { "data-testid": "data-tables" });
  },
}));

vi.mock("@ant-design/plots", () => ({
  Line: (props: Record<string, unknown>) => {
    capturedProps.line = props;
    return React.createElement("div", { "data-testid": "llm-tool-line" });
  },
}));

vi.mock("@agentscope-ai/design", () => ({
  Card: ({
    children,
    title,
  }: {
    children?: React.ReactNode;
    title?: React.ReactNode;
  }) => React.createElement("div", null, title, children),
}));

const datePickerMock = vi.hoisted(() => ({
  onChange: null as DateChange | null,
  yearChange: null as ((value: Dayjs) => void) | null,
  rangeProps: null as Record<string, unknown> | null,
}));

vi.mock("antd", () => {
  const Tooltip = ({ children }: { children?: React.ReactNode }) =>
    React.createElement("span", null, children);
  const RangePicker = (props: Record<string, unknown>) => {
    const { onChange } = props as { onChange: DateChange };
    datePickerMock.onChange = onChange;
    datePickerMock.rangeProps = props;
    return React.createElement("input", {
      "data-testid": "range-picker",
      readOnly: true,
    });
  };
  const DatePicker = Object.assign(
    ({ onChange }: { onChange: (value: Dayjs) => void }) => {
      datePickerMock.yearChange = onChange;
      return <input aria-label="Year" readOnly />;
    },
    { RangePicker },
  );
  const Segmented = ({
    value,
    onChange,
    options,
  }: {
    value: string;
    onChange: (value: string) => void;
    options: { value: string; label: string }[];
  }) => (
    <div>
      {options.map((option) => (
        <button
          key={option.value}
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
  return { DatePicker, Tooltip, Segmented };
});

import TokenUsagePage from "./index";

function makeRecord(overrides: Record<string, unknown> = {}) {
  return {
    date: "2026-09-01",
    provider_id: "openai",
    model: "gpt-4o",
    prompt_tokens: 100,
    completion_tokens: 50,
    cache_read_tokens: 10,
    cache_write_tokens: 2,
    cache_eligible_input_tokens: 20,
    cache_observed_calls: 1,
    call_count: 3,
    agent_id: "agent-a",
    ...overrides,
  };
}

function setupDefaultMocks() {
  apiMocks.getTokenUsageDetails.mockResolvedValue([makeRecord()]);
  apiMocks.getGlobalLlmToolTrend.mockResolvedValue([
    { date: "2026-09-01", agent_llm_calls: 4, tool_calls: 2 },
  ]);
}

describe("TokenUsagePage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    capturedProps.summary = null;
    capturedProps.tables = null;
    capturedProps.modelTrend = null;
    capturedProps.tokenType = null;
    capturedProps.line = null;
    datePickerMock.rangeProps = null;
    setupDefaultMocks();
  });

  it("requests the last seven calendar days including today for both series", async () => {
    const today = dayjs();
    render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");
    const range = {
      start_date: today.subtract(6, "day").format("YYYY-MM-DD"),
      end_date: today.format("YYYY-MM-DD"),
    };
    expect(apiMocks.getTokenUsageDetails).toHaveBeenCalledWith(range, {
      signal: expect.any(AbortSignal),
    });
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledWith(
      range,
      expect.anything(),
    );
    const presets = datePickerMock.rangeProps?.presets as {
      value: [Dayjs, Dayjs];
    }[];
    expect(
      presets.map(({ value: [from, to] }) => to.diff(from, "day") + 1),
    ).toEqual([7, 30, 90, 365]);
  });

  it("scopes the responsive calendar layout to this range picker", async () => {
    render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");

    const classNames = datePickerMock.rangeProps?.classNames as {
      popup?: { root?: string };
    };
    expect(classNames.popup?.root).toContain("mobileRangePopup");
  });

  it("loads a complete year when switching to activity and expands model ranking", async () => {
    render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");
    await userEvent.click(screen.getByRole("button", { name: "Activity" }));
    expect(screen.queryByTestId("model-trend-chart")).not.toBeInTheDocument();
    expect(
      await screen.findByRole("region", { name: "Activity" }),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: /Model ranking/ }),
    );
    expect(
      screen.getByRole("button", { name: /Model ranking/ }),
    ).toHaveAttribute("aria-expanded", "true");
    expect(apiMocks.getTokenUsageDetails).toHaveBeenLastCalledWith(
      {
        start_date: dayjs().startOf("year").format("YYYY-MM-DD"),
        end_date: dayjs().format("YYYY-MM-DD"),
      },
      { signal: expect.any(AbortSignal) },
    );
    await userEvent.click(screen.getByRole("button", { name: "Trends" }));
    expect(await screen.findByTestId("model-trend-chart")).toBeInTheDocument();
  });

  it("selects an empty leap year and still renders every date", async () => {
    render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");
    await userEvent.click(screen.getByRole("button", { name: "Activity" }));
    await screen.findByRole("region", { name: "Activity" });
    apiMocks.getTokenUsageDetails.mockResolvedValue([]);
    act(() => datePickerMock.yearChange?.(dayjs("2024-01-01")));
    await waitFor(() =>
      expect(apiMocks.getTokenUsageDetails).toHaveBeenLastCalledWith(
        {
          start_date: "2024-01-01",
          end_date: "2024-12-31",
        },
        { signal: expect.any(AbortSignal) },
      ),
    );
    expect(
      await screen.findByRole("button", { name: "2024-02-29 · 0 tokens" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: /2024-\d{2}-\d{2} · 0 tokens/ }),
    ).toHaveLength(366);
  });

  it("shows the loading state before the details arrive", () => {
    apiMocks.getTokenUsageDetails.mockReturnValue(new Promise(() => {}));
    render(<TokenUsagePage />);
    expect(screen.getByTestId("loading-state")).toBeInTheDocument();
  });

  it("keeps the current breakdown and focus while the details are pending", async () => {
    let done!: (rows: ReturnType<typeof makeRecord>[]) => void;
    apiMocks.getTokenUsageDetails.mockReturnValueOnce(
      new Promise((r) => {
        done = r;
      }),
    );
    const { container } = render(<TokenUsagePage />);
    expect(container.querySelector('[aria-busy="true"]')).toBeTruthy();
    expect(screen.queryByTestId("summary-cards")).not.toBeInTheDocument();
    expect(
      container.querySelector("canvas,number-flow-react,[data-day]"),
    ).toBeNull();
    expect(screen.queryByTestId("model-trend-chart")).not.toBeInTheDocument();
    const compare = screen.getByRole("button", {
      name: "tokenUsage.compareSeries",
    });
    // The summary precedes the same live control during and after loading.
    expect(screen.getByTestId("loading-state")).toAppearBefore(compare);
    await userEvent.click(compare);
    expect(container.querySelector('[aria-busy="true"]')).toBeTruthy();
    expect(screen.queryByTestId("model-trend-chart")).not.toBeInTheDocument();
    expect(screen.queryByTestId("token-type-chart")).not.toBeInTheDocument();
    expect(await screen.findByTestId("llm-tool-line")).toBeInTheDocument();
    await act(async () => done([makeRecord()]));
    expect(compare).toHaveFocus();
    expect(screen.getByTestId("summary-cards")).toAppearBefore(compare);
    expect(compare).toAppearBefore(screen.getByTestId("model-trend-chart"));
    expect(
      screen.getByRole("button", { name: "tokenUsage.compareSeries" }),
    ).toBe(compare);
    expect(compare).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("token-type-chart")).toBeInTheDocument();
    expect(screen.getByTestId("model-trend-chart")).toBeInTheDocument();
    expect(container.querySelector('[aria-busy="true"]')).toBeNull();
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(1);
  });

  it("never paints invented activity cells while the year is loading", async () => {
    apiMocks.getTokenUsageDetails.mockReturnValue(new Promise(() => {}));
    const { container } = render(<TokenUsagePage />);
    await userEvent.click(screen.getByRole("button", { name: "Activity" }));
    expect(container.querySelector('[aria-busy="true"]')).toBeTruthy();
    expect(
      container.querySelector("[data-day], canvas, number-flow-react"),
    ).toBeNull();
    expect(screen.queryByTestId("empty-state")).not.toBeInTheDocument();
  });

  it("ignores late responses from an intermediate range after returning to the original dates", async () => {
    const { container } = render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");
    await userEvent.click(
      screen.getByRole("button", { name: "tokenUsage.callSeries" }),
    );
    let stale!: (rows: ReturnType<typeof makeRecord>[]) => void;
    let staleTrend!: (rows: unknown[]) => void;
    apiMocks.getTokenUsageDetails.mockReturnValueOnce(
      new Promise((r) => {
        stale = r;
      }),
    );
    apiMocks.getGlobalLlmToolTrend.mockReturnValueOnce(
      new Promise((r) => {
        staleTrend = r;
      }),
    );
    act(() => datePickerMock.onChange!([dayjs().subtract(12, "day"), dayjs()]));
    expect(container.querySelector('[aria-busy="true"]')).toBeTruthy();
    expect(screen.queryByTestId("summary-cards")).not.toBeInTheDocument();
    expect(screen.queryByTestId("llm-tool-line")).not.toBeInTheDocument();
    await act(async () =>
      datePickerMock.onChange!([dayjs().subtract(6, "day"), dayjs()]),
    );
    await screen.findByTestId("llm-tool-line");
    for (const fetch of [
      apiMocks.getTokenUsageDetails,
      apiMocks.getGlobalLlmToolTrend,
    ]) {
      expect(fetch.mock.calls[1][1].signal.aborted).toBe(true);
      expect(fetch.mock.calls[2][1].signal.aborted).toBe(false);
    }
    await act(async () => {
      stale([makeRecord({ call_count: 700 })]);
      staleTrend([]);
    });
    expect(capturedProps.summary?.totalCalls).toBe(3);
    expect(screen.getByTestId("llm-tool-line")).toBeInTheDocument();
    expect(screen.queryByTestId("empty-state")).not.toBeInTheDocument();
  });

  it.each(["retry", "empty", "populated"])(
    "keeps confirmed empty details while calls are pending after %s",
    async (previous) => {
      let finish!: () => void;
      apiMocks.getTokenUsageDetails.mockResolvedValue([]);
      const trend = apiMocks.getGlobalLlmToolTrend;
      if (previous === "retry")
        trend.mockRejectedValueOnce(new Error("offline"));
      else
        trend.mockResolvedValueOnce(
          previous === "empty"
            ? []
            : [{ date: "2026-09-01", agent_llm_calls: 1, tool_calls: 1 }],
        );
      trend.mockReturnValueOnce(
        new Promise((resolve) => {
          finish = () => resolve([]);
        }),
      );
      render(<TokenUsagePage />);
      await screen.findByText("tokenUsage.noData");
      if (previous === "retry")
        await userEvent.click(screen.getByTestId("retry"));
      else
        await act(async () => {
          datePickerMock.onChange!([dayjs().subtract(14, "day"), dayjs()]);
        });
      expect(trend).toHaveBeenCalledTimes(2);
      expect(apiMocks.getTokenUsageDetails).toHaveBeenCalledTimes(
        previous === "retry" ? 1 : 2,
      );
      expect(screen.getByTestId("loading-state")).toBeInTheDocument();
      expect(screen.getByText("tokenUsage.noData")).toBeInTheDocument();
      await act(async () => finish());
      expect(screen.queryByTestId("loading-state")).not.toBeInTheDocument();
      expect(screen.getByText("tokenUsage.noData")).toBeInTheDocument();
    },
  );

  it.each(["model", "compare", "empty", "moved", "inverse"])(
    "tracks the calls retry action across details recovery (%s)",
    async (mode) => {
      let finish!: () => void;
      apiMocks.getGlobalLlmToolTrend.mockRejectedValueOnce(
        new Error("offline"),
      );
      const details = apiMocks.getTokenUsageDetails;
      let fail!: () => void;
      if (mode !== "inverse")
        details.mockReturnValueOnce(
          new Promise((_, reject) => {
            fail = () => reject(new Error("offline"));
          }),
        );
      details.mockReturnValueOnce(
        new Promise((resolve, reject) => {
          finish = () =>
            mode === "inverse"
              ? reject(new Error("offline"))
              : resolve(mode === "empty" ? [] : [makeRecord()]);
        }),
      );
      const user = userEvent.setup();
      render(<TokenUsagePage />);
      if (mode === "compare")
        await user.click(
          screen.getByRole("button", { name: "tokenUsage.compareSeries" }),
        );
      if (mode !== "inverse") {
        await act(async () => fail());
        await screen.findByText("tokenUsage.loadFailed");
        await user.click(screen.getAllByTestId("retry")[0]);
      }
      const retry =
        mode === "inverse"
          ? await screen.findByText("common.retry")
          : await screen.findByTestId("retry");
      retry.focus();
      const picker = screen.getByTestId("range-picker");
      if (mode === "moved") picker.focus();
      await act(async () => finish());
      const target =
        mode === "moved"
          ? picker
          : mode === "model"
          ? screen.getByText("common.retry")
          : mode === "inverse"
          ? screen.getAllByTestId("retry")[1]
          : retry;
      expect(target).toHaveFocus();
      expect(details).toHaveBeenCalledTimes(mode === "inverse" ? 1 : 2);
      expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(1);
    },
  );

  it("cancels both in-flight requests on unmount", () => {
    apiMocks.getTokenUsageDetails.mockReturnValueOnce(new Promise(() => {}));
    apiMocks.getGlobalLlmToolTrend.mockReturnValueOnce(new Promise(() => {}));
    const { unmount } = render(<TokenUsagePage />);
    unmount();
    expect(apiMocks.getTokenUsageDetails.mock.calls[0][1].signal.aborted).toBe(
      true,
    );
    expect(apiMocks.getGlobalLlmToolTrend.mock.calls[0][1].signal.aborted).toBe(
      true,
    );
  });

  it("retains the calls chart during an independent details retry", async () => {
    let resolve!: (rows: []) => void;
    apiMocks.getTokenUsageDetails
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(
        new Promise((r) => {
          resolve = r;
        }),
      );
    render(<TokenUsagePage />);
    const chart = await screen.findByTestId("llm-tool-line");
    await userEvent.click(screen.getByTestId("retry"));
    expect(screen.getByTestId("range-picker")).toHaveFocus();
    expect(screen.getByTestId("loading-state")).toBeInTheDocument();
    expect(screen.queryByTestId("llm-tool-line") === chart).toBe(true);
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(1);
    await act(async () => resolve([]));
    expect(screen.getByTestId("llm-tool-line") === chart).toBe(true);
    expect(screen.getByText("tokenUsage.noData")).toBeInTheDocument();
  });

  it.each(["empty", "failed", "moved"])(
    "handles a removed breakdown without stealing focus (%s)",
    async (mode) => {
      let finish!: () => void;
      apiMocks.getTokenUsageDetails.mockReturnValueOnce(
        new Promise((resolve, reject) => {
          finish = () =>
            mode === "failed" ? reject(new Error("offline")) : resolve([]);
        }),
      );
      render(<TokenUsagePage />);
      const picker = screen.getByRole("button", {
        name: "tokenUsage.compareSeries",
      });
      await userEvent.click(picker);
      const trends = screen.getByRole("button", { name: "Trends" });
      if (mode === "moved") trends.focus();
      await act(async () => finish());
      expect(picker).not.toBeInTheDocument();
      expect(
        mode === "moved" ? trends : screen.getByTestId("range-picker"),
      ).toHaveFocus();
    },
  );

  it.each(["empty", "failed", "moved", "retained"])(
    "preserves keyboard focus after reaching the calls title (%s)",
    async (mode) => {
      let finish!: () => void;
      apiMocks.getGlobalLlmToolTrend.mockResolvedValueOnce([]);
      apiMocks.getTokenUsageDetails.mockReturnValueOnce(
        new Promise((resolve, reject) => {
          finish = () =>
            mode === "failed"
              ? reject(new Error("offline"))
              : resolve(mode === "retained" ? [makeRecord()] : []);
        }),
      );
      render(<TokenUsagePage />);
      const user = userEvent.setup();
      await user.click(
        screen.getByRole("button", { name: "tokenUsage.compareSeries" }),
      );
      await user.tab();
      const title = screen.getByText("tokenUsage.llmAndToolTrend");
      expect(title).toHaveFocus();
      const trends = screen.getByRole("button", { name: "Trends" });
      if (mode === "moved") trends.focus();
      await act(async () => finish());
      const target =
        mode === "retained"
          ? title
          : mode === "moved"
          ? trends
          : screen.getByTestId("range-picker");
      expect(target).toHaveFocus();
    },
  );

  it("distinguishes empty calls from pending details in comparison mode", async () => {
    let done!: (rows: ReturnType<typeof makeRecord>[]) => void;
    apiMocks.getTokenUsageDetails.mockReturnValueOnce(
      new Promise((r) => {
        done = r;
      }),
    );
    apiMocks.getGlobalLlmToolTrend.mockResolvedValueOnce([]);
    const { container } = render(<TokenUsagePage />);
    await userEvent.click(
      screen.getByRole("button", { name: "tokenUsage.compareSeries" }),
    );
    expect(container.querySelector('[aria-busy="true"]')).toBeTruthy();
    expect(screen.queryByTestId("model-trend-chart")).not.toBeInTheDocument();
    expect(screen.queryByTestId("token-type-chart")).not.toBeInTheDocument();
    expect(screen.getByTestId("empty-state")).toBeInTheDocument();
    expect(screen.getByTestId("loading-state")).toBeInTheDocument();
    expect(capturedProps.line).toBeNull();
    expect(screen.getByText("tokenUsage.callsEmpty")).toBeInTheDocument();
    expect(screen.queryByText("tokenUsage.noData")).not.toBeInTheDocument();
    await act(async () => done([makeRecord()]));
    expect(screen.getByTestId("summary-cards")).toBeInTheDocument();
    expect(screen.getByText("tokenUsage.callsEmpty")).toBeInTheDocument();
    expect(screen.queryByText("tokenUsage.noData")).not.toBeInTheDocument();
  });

  it("renders the dashboard with aggregated data", async () => {
    render(<TokenUsagePage />);
    await waitFor(() =>
      expect(screen.getByTestId("summary-cards")).toBeInTheDocument(),
    );
    expect(capturedProps.summary).toMatchObject({
      totalCalls: 3,
      totalPromptTokens: 100,
      totalCompletionTokens: 50,
      totalCacheReadTokens: 10,
      totalCacheEligibleInputTokens: 20,
    });
    expect(screen.getByTestId("data-tables")).toBeInTheDocument();
    expect(screen.getByTestId("model-trend-chart")).toBeInTheDocument();
    expect(screen.queryByTestId("token-type-chart")).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "tokenUsage.typeSeries" }),
    );
    expect(screen.getByTestId("token-type-chart")).toBeInTheDocument();
    expect(screen.queryByTestId("model-trend-chart")).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "tokenUsage.compareSeries" }),
    );
    expect(screen.getByTestId("token-type-chart")).toBeInTheDocument();
    expect(screen.getByTestId("model-trend-chart")).toBeInTheDocument();
    expect(screen.getByTestId("llm-tool-line")).toBeInTheDocument();
    expect(apiMocks.getTokenUsageDetails).toHaveBeenCalledTimes(1);
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(1);
  });

  it("builds model and agent table rows from the records", async () => {
    apiMocks.getTokenUsageDetails.mockResolvedValue([
      makeRecord(),
      makeRecord({ provider_id: "anthropic", model: "claude", agent_id: null }),
    ]);
    render(<TokenUsagePage />);
    await waitFor(() => expect(capturedProps.tables).toBeTruthy());
    // Model rows are keyed provider:model.
    expect(
      capturedProps.tables!.byModelData.map((r) => r.model).sort(),
    ).toEqual(["anthropic:claude", "openai:gpt-4o"]);
    // The named agent resolves through the store; the null agent id is
    // labelled unattributed; rows sort by total tokens descending.
    expect(capturedProps.tables!.byAgentData).toEqual([
      expect.objectContaining({ agent: "Agent A" }),
      expect.objectContaining({ agent: "tokenUsage.unattributed" }),
    ]);
  });

  it("falls back to the agent id when the store has no profile", async () => {
    apiMocks.getTokenUsageDetails.mockResolvedValue([
      makeRecord({ agent_id: "unknown-agent" }),
    ]);
    render(<TokenUsagePage />);
    await waitFor(() => expect(capturedProps.tables).toBeTruthy());
    expect(capturedProps.tables!.byAgentData[0].agent).toBe("unknown-agent");
  });

  it("shows the error state with a retry that refetches", async () => {
    apiMocks.getTokenUsageDetails.mockRejectedValueOnce(new Error("down"));
    const user = userEvent.setup();
    render(<TokenUsagePage />);
    await waitFor(() => {
      const state = screen.getByTestId("loading-state");
      expect(state).toHaveAttribute("data-error", "true");
    });
    expect(screen.getByText("tokenUsage.loadFailed")).toBeInTheDocument();
    expect(stableMessage.error).not.toHaveBeenCalled();
    expect(screen.getAllByTestId("loading-state")).toHaveLength(1);
    expect(capturedProps.tables).toBeNull();

    apiMocks.getTokenUsageDetails.mockResolvedValueOnce([makeRecord()]);
    await user.click(screen.getByTestId("retry"));
    await waitFor(() =>
      expect(screen.getByTestId("summary-cards")).toBeInTheDocument(),
    );
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(1);
  });

  it("shows one empty state when both sources have no data", async () => {
    apiMocks.getTokenUsageDetails.mockResolvedValue([]);
    apiMocks.getGlobalLlmToolTrend.mockResolvedValue([]);
    render(<TokenUsagePage />);
    await screen.findByText("tokenUsage.noData");
    expect(screen.getAllByTestId("empty-state")).toHaveLength(1);
    expect(screen.queryByTestId("model-trend-chart")).not.toBeInTheDocument();
  });

  it("retains the range and ignores late details when switching views", async () => {
    let resolve!: (items: ReturnType<typeof makeRecord>[]) => void;
    apiMocks.getTokenUsageDetails.mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    render(<TokenUsagePage />);
    const [range] = apiMocks.getTokenUsageDetails.mock.calls[0];
    await userEvent.click(screen.getByRole("button", { name: "Activity" }));
    await screen.findByRole("region", { name: "Activity" });
    await act(async () => resolve([makeRecord({ call_count: 900 })]));
    expect(capturedProps.summary?.totalCalls).toBe(3);
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Trends" }));
    await screen.findByTestId("model-trend-chart");
    expect(apiMocks.getTokenUsageDetails).toHaveBeenLastCalledWith(range, {
      signal: expect.any(AbortSignal),
    });
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(2);
  });

  it("moves through a leap year with one tab stop and selects a date", async () => {
    render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");
    await userEvent.click(screen.getByRole("button", { name: "Activity" }));
    await screen.findByRole("region", { name: "Activity" });
    act(() => datePickerMock.yearChange?.(dayjs("2024-01-01")));
    const first = await screen.findByRole("button", { name: /2024-01-01/ });
    first.focus();
    await userEvent.keyboard("{ArrowRight}{ArrowDown}{Enter}");
    expect(document.activeElement).toHaveAccessibleName(/2024-01-09/);
    expect(document.activeElement).toHaveAttribute("aria-pressed", "true");
    await userEvent.keyboard("{End}");
    expect(document.activeElement).toHaveAccessibleName(/2024-12-31/);
    await userEvent.tab();
    expect(document.activeElement).toHaveAttribute("aria-expanded", "false");
  });

  it("shows the empty state when there are no records", async () => {
    apiMocks.getTokenUsageDetails.mockResolvedValue([]);
    render(<TokenUsagePage />);
    await waitFor(() =>
      expect(screen.getByTestId("empty-state")).toBeInTheDocument(),
    );
    expect(capturedProps.tables).toBeNull();
    expect(capturedProps.summary).toBeNull();
  });

  it("shows the trend loading state until the trend arrives", async () => {
    apiMocks.getGlobalLlmToolTrend.mockReturnValue(new Promise(() => {}));
    render(<TokenUsagePage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "tokenUsage.callSeries" }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("summary-cards")).toBeInTheDocument(),
    );
    // The trend card keeps showing a loading state.
    expect(screen.getAllByTestId("loading-state").length).toBeGreaterThan(0);
    expect(capturedProps.line).toBeNull();
  });

  it("recovers keyboard focus after retrying the calls warning", async () => {
    apiMocks.getGlobalLlmToolTrend.mockRejectedValueOnce(new Error("offline"));
    render(<TokenUsagePage />);
    const retry = await screen.findByText("common.retry");
    retry.focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByTestId("range-picker")).toHaveFocus();
    expect(apiMocks.getGlobalLlmToolTrend).toHaveBeenCalledTimes(2);
    expect(apiMocks.getTokenUsageDetails).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("model-trend-chart")).toBeInTheDocument();
  });

  it("shows the trend error state with a working retry", async () => {
    apiMocks.getGlobalLlmToolTrend.mockRejectedValueOnce(new Error("down"));
    const user = userEvent.setup();
    render(<TokenUsagePage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "tokenUsage.callSeries" }),
    );
    await waitFor(() =>
      expect(
        screen.getByText("tokenUsage.llmAndToolTrendLoadFailed"),
      ).toBeInTheDocument(),
    );

    apiMocks.getGlobalLlmToolTrend.mockResolvedValueOnce([
      { date: "2026-09-01", agent_llm_calls: 1, tool_calls: 1 },
    ]);
    await user.click(screen.getByTestId("retry"));
    expect(screen.getByTestId("range-picker")).toHaveFocus();
    expect(apiMocks.getTokenUsageDetails).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.getByTestId("llm-tool-line")).toBeInTheDocument(),
    );
  });

  it("keeps a real zero-valued row distinct from missing details", async () => {
    apiMocks.getTokenUsageDetails.mockResolvedValueOnce([
      makeRecord({
        prompt_tokens: 0,
        completion_tokens: 0,
        cache_read_tokens: 0,
        call_count: 0,
      }),
    ]);
    render(<TokenUsagePage />);
    await screen.findByTestId("summary-cards");
    expect(capturedProps.summary?.totalCalls).toBe(0);
    expect(capturedProps.tables?.byDateData).toHaveLength(1);
    expect(screen.queryByText("tokenUsage.noData")).not.toBeInTheDocument();
  });

  it("shows the trend empty state when every day is zero", async () => {
    apiMocks.getGlobalLlmToolTrend.mockResolvedValue([
      { date: "2026-09-01", agent_llm_calls: 0, tool_calls: 0 },
      { date: "2026-09-02", agent_llm_calls: 0, tool_calls: 0 },
    ]);
    render(<TokenUsagePage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "tokenUsage.callSeries" }),
    );
    await waitFor(() =>
      expect(screen.getByText("tokenUsage.callsEmpty")).toBeInTheDocument(),
    );
    expect(capturedProps.line).toBeNull();
  });

  it("feeds the llm/tool line chart with labelled series", async () => {
    render(<TokenUsagePage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "tokenUsage.callSeries" }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("llm-tool-line")).toBeInTheDocument(),
    );
    expect(capturedProps.line!.data).toEqual([
      {
        date: "2026-09-01",
        type: "tokenUsage.recordedTurnsAllAgents",
        value: 4,
      },
      { date: "2026-09-01", type: "tokenUsage.toolCalls", value: 2 },
    ]);
  });

  it("refetches both endpoints when the date range changes", async () => {
    render(<TokenUsagePage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "tokenUsage.callSeries" }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("llm-tool-line")).toBeInTheDocument(),
    );
    const callsBefore = apiMocks.getTokenUsageDetails.mock.calls.length;

    const dayjs = (await import("dayjs")).default;
    datePickerMock.onChange!([dayjs().subtract(7, "day"), dayjs()]);

    await waitFor(() =>
      expect(apiMocks.getTokenUsageDetails.mock.calls.length).toBe(
        callsBefore + 1,
      ),
    );
    const [range] =
      apiMocks.getTokenUsageDetails.mock.calls[
        apiMocks.getTokenUsageDetails.mock.calls.length - 1
      ];
    expect(range.start_date).toBe(
      dayjs().subtract(7, "day").format("YYYY-MM-DD"),
    );
  });

  it("ignores null date selections", async () => {
    render(<TokenUsagePage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "tokenUsage.callSeries" }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("llm-tool-line")).toBeInTheDocument(),
    );
    const callsBefore = apiMocks.getTokenUsageDetails.mock.calls.length;
    datePickerMock.onChange!(null);
    datePickerMock.onChange!([null, null]);
    await new Promise((r) => setTimeout(r, 30));
    expect(apiMocks.getTokenUsageDetails.mock.calls.length).toBe(callsBefore);
  });
});
