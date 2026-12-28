import dayjs from "dayjs";
import type { ReactNode } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentStatsSummary } from "../../../api/types/agentStats";
import AgentStatsPage from "./index";

const mocks = vi.hoisted(() => ({
  i18n: { language: "en" },
  getAgentStats: vi.fn(),
  messageError: vi.fn(),
  storeState: {
    selectedAgent: "agent-a",
    agents: [
      {
        id: "agent-a",
        name: "Agent A",
        description: "",
        workspace_dir: "/workspace/agent-a",
        enabled: true,
        backend: "qwenpaw",
      },
      {
        id: "agent-b",
        name: "Agent B",
        description: "",
        workspace_dir: "/workspace/agent-b",
        enabled: true,
        backend: "qwenpaw",
      },
    ],
  },
}));

vi.mock("../../../api", () => ({
  default: { getAgentStats: mocks.getAgentStats },
}));

vi.mock("../../../hooks/useAppMessage", () => {
  const message = { error: mocks.messageError };
  return { useAppMessage: () => ({ message }) };
});

vi.mock("../../../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: () => mocks.storeState,
}));

vi.mock("react-i18next", () => {
  const t = (key: string) =>
    ({
      "nav.settings": "Settings",
      "agentStats.title": "Agent Statistics",
      "agentStats.totalSessions": "Total Sessions",
      "agentStats.totalMessages": "Total Messages",
      "agentStats.promptTokens": "Prompt Tokens",
      "agentStats.completionTokens": "Completion Tokens",
      "agentStats.currentAgentLlmCalls": "Recorded Turns",
      "agentStats.toolCalls": "Tool Calls",
    })[key] ?? key;
  return { useTranslation: () => ({ t, i18n: mocks.i18n }) };
});

vi.mock("@/components/PageHeader", () => ({
  PageHeader: () => null,
}));

vi.mock("@agentscope-ai/design", () => ({
  Button: ({
    children,
    onClick,
  }: {
    children?: ReactNode;
    onClick?: () => void;
  }) => (
    <button type="button" onClick={onClick}>
      {children}
    </button>
  ),
  Card: ({ children, title }: { children?: ReactNode; title?: ReactNode }) => (
    <section>
      {title}
      {children}
    </section>
  ),
  Empty: () => <div>No data</div>,
}));

vi.mock("antd", () => ({
  DatePicker: { RangePicker: () => <div data-testid="date-range" /> },
  Spin: () => <div data-testid="spinner" />,
  Tooltip: ({ children }: { children?: ReactNode }) => <>{children}</>,
}));

vi.mock("@ant-design/plots", () => ({
  Column: () => <div data-testid="column-chart" />,
  Pie: () => <div data-testid="pie-chart" />,
}));

function summary(
  agentPromptTokens: number,
  agentCompletionTokens: number,
  recordedTurns: number,
): AgentStatsSummary {
  return {
    total_active_sessions: 1,
    total_messages: 4,
    total_user_messages: 2,
    total_assistant_messages: 2,
    total_prompt_tokens: 900_000,
    total_completion_tokens: 90_000,
    total_llm_calls: 90,
    total_tool_calls: 0,
    agent_prompt_tokens: agentPromptTokens,
    agent_completion_tokens: agentCompletionTokens,
    agent_llm_calls: recordedTurns,
    agent_cache_read_tokens: 0,
    agent_cache_eligible_input_tokens: 0,
    agent_cache_hit_rate: null,
    by_date: [
      {
        date: "2026-08-13",
        chats: 1,
        active_sessions: 1,
        user_messages: 2,
        assistant_messages: 2,
        total_messages: 4,
        prompt_tokens: 900_000,
        completion_tokens: 90_000,
        llm_calls: 90,
        tool_calls: 0,
        agent_prompt_tokens: agentPromptTokens,
        agent_completion_tokens: agentCompletionTokens,
        agent_llm_calls: recordedTurns,
        agent_cache_read_tokens: 0,
      },
    ],
    channel_stats: [],
    start_date: "2026-08-06",
    end_date: "2026-08-13",
  };
}

function expectCard(label: string, value: string): void {
  const labelNode = screen.getByText(label);
  const card = labelNode.closest("section");
  expect(card).not.toBeNull();
  expect(within(card as HTMLElement).getByText(value)).toBeInTheDocument();
}

describe("TC-AGT-06: AgentStatsPage current-agent statistics", () => {
  beforeEach(() => {
    mocks.i18n.language = "en";
    mocks.storeState.selectedAgent = "agent-a";
    mocks.getAgentStats.mockImplementation(() =>
      Promise.resolve(
        mocks.storeState.selectedAgent === "agent-a"
          ? summary(52_500, 343, 5)
          : summary(12_900, 72, 2),
      ),
    );
  });

  afterEach(() => vi.clearAllMocks());

  it("uses the selected language for counts and preserves percentages and zeros", async () => {
    mocks.i18n.language = "zh";
    mocks.getAgentStats.mockResolvedValueOnce({
      ...summary(472_600, 0, 0),
      agent_cache_hit_rate: 33.3,
    });
    const { rerender } = render(<AgentStatsPage />);
    await screen.findByText("47.3万");
    expectCard("Completion Tokens", "0");
    expectCard("tokenUsage.cacheHitRate", "33%");
    mocks.i18n.language = "en";
    rerender(<AgentStatsPage />);
    expectCard("Prompt Tokens", "472.6K");
    expectCard("Recorded Turns", "0");
    expectCard("tokenUsage.cacheHitRate", "33%");
  });

  it("exposes daily values on the keyboard and dismisses them without moving focus", async () => {
    const data = summary(52500, 343, 5);
    data.by_date.unshift({
      ...data.by_date[0],
      date: "2026-08-12",
      user_messages: 12,
    });
    mocks.getAgentStats.mockResolvedValueOnce(data);
    const { container } = render(<AgentStatsPage />);
    await waitFor(() =>
      expect(container.querySelector("[aria-keyshortcuts]")).toBeTruthy(),
    );
    const chart = container.querySelector<HTMLElement>(
      '[aria-keyshortcuts*="Escape"]',
    )!;
    act(() => chart.focus());
    fireEvent.keyDown(chart, { key: "Home" });
    expect(chart.querySelector("output")).toHaveTextContent("2026-08-12");
    fireEvent.keyDown(chart, { key: "ArrowRight" });
    expect(chart.querySelector("output")).toHaveTextContent("2026-08-13");
    fireEvent.keyDown(chart, { key: "Escape" });
    expect(chart.querySelector("output")).toBeNull();
    expect(chart).toHaveFocus();
  });

  it("renders agent usage and refreshes it when the current agent changes", async () => {
    const view = render(<AgentStatsPage />);

    expect(await screen.findByText("Agent A")).toBeInTheDocument();
    const { start_date, end_date } = mocks.getAgentStats.mock.calls[0][0];
    expect(dayjs(end_date).diff(dayjs(start_date), "day")).toBe(6);
    expectCard("Prompt Tokens", "52.5K");
    expectCard("Completion Tokens", "343");
    expectCard("Recorded Turns", "5");
    expect(screen.queryByText("900K")).not.toBeInTheDocument();
    expect(screen.queryByText("All Agents")).not.toBeInTheDocument();

    mocks.storeState.selectedAgent = "agent-b";
    view.rerender(<AgentStatsPage />);

    await waitFor(() => expect(mocks.getAgentStats).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("Agent B")).toBeInTheDocument();
    expectCard("Prompt Tokens", "12.9K");
    expectCard("Completion Tokens", "72");
    expectCard("Recorded Turns", "2");
    expect(screen.queryByText("52.5K")).not.toBeInTheDocument();
  });

  it.each(["resolve", "reject"])(
    "ignores a late %s from the previous agent",
    async (outcome) => {
      let finish!: () => void;
      mocks.getAgentStats.mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            finish = () =>
              outcome === "resolve"
                ? resolve(summary(52500, 343, 5))
                : reject(new Error("stale"));
          }),
      );
      const view = render(<AgentStatsPage />);
      mocks.storeState.selectedAgent = "agent-b";
      view.rerender(<AgentStatsPage />);
      await screen.findByText("12.9K");
      await act(async () => finish());
      expectCard("Prompt Tokens", "12.9K");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(mocks.messageError).not.toHaveBeenCalled();
    },
  );

  it("retries the same range in place and distinguishes unavailable cache rate from zero", async () => {
    mocks.getAgentStats.mockRejectedValueOnce(new Error("offline"));
    render(<AgentStatsPage />);
    const alert = await screen.findByRole("alert");
    expect(mocks.messageError).not.toHaveBeenCalled();
    fireEvent.click(within(alert).getByRole("button"));
    await screen.findByText("52.5K");
    expect(mocks.getAgentStats.mock.calls[1]).toEqual(
      mocks.getAgentStats.mock.calls[0],
    );
    expectCard("tokenUsage.cacheHitRate", "—");
    expectCard("Tool Calls", "0");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the scope and date picker when a different agent has no activity", async () => {
    const view = render(<AgentStatsPage />);
    await screen.findByText("52.5K");
    mocks.getAgentStats.mockResolvedValueOnce({
      ...summary(0, 0, 0),
      total_active_sessions: 0,
      total_messages: 0,
      by_date: [],
    });
    mocks.storeState.selectedAgent = "agent-b";
    view.rerender(<AgentStatsPage />);
    expect(await screen.findByText("No data")).toBeInTheDocument();
    expect(screen.getByText("Agent B")).toBeInTheDocument();
    expect(screen.getByTestId("date-range")).toBeInTheDocument();
    expect(screen.queryByText("52.5K")).not.toBeInTheDocument();
    expect(screen.queryByTestId("column-chart")).not.toBeInTheDocument();
  });
});
