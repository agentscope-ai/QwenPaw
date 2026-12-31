import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { renderWithProviders } from "@/test/common_setup";
import { useAgentStore } from "@/stores/agentStore";
import {
  DISABLED_ADVISOR_MODE,
  useAdvisorModeStore,
} from "@/stores/advisorModeStore";
import { useLoopStore } from "@/stores/loopStore";
import { advisorModeApi } from "@/api/modules/advisorMode";
import { providerApi } from "@/api/modules/provider";
import { useIsAdvisorConversation } from "./AdvisorModelsPill";

import { SessionModelPicker } from "./SessionModelPicker";

vi.mock("@/api/modules/advisorMode", async () => ({
  ...(await vi.importActual<object>("@/api/modules/advisorMode")),
  advisorModeApi: { get: vi.fn(), update: vi.fn() },
}));
vi.mock("@/api/modules/provider", () => ({
  providerApi: { listProviders: vi.fn() },
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));

const ADVISOR = {
  id: "advisor",
  name: "Advisor",
  slash_command: "advisor",
  description: "",
  source: "plugin" as const,
};

beforeEach(() => {
  vi.clearAllMocks();
  useAgentStore.setState({ selectedAgent: "a1", agents: [] });
  const state = {
    ...DISABLED_ADVISOR_MODE,
    enabled: true,
    advisor_model: { provider_id: "dash", model: "qwen3-max" },
    worker_model: { provider_id: "dash", model: "qwen-plus" },
    main_model: { provider_id: "dash", model: "qwen3-max" },
    subagent_model: { provider_id: "dash", model: "qwen-plus" },
    advisor_model_override: null,
    worker_model_override: null,
  };
  vi.mocked(advisorModeApi.get).mockResolvedValue(state);
  useAdvisorModeStore.setState({
    advisorModeByAgent: { a1: state },
    advisorModeRevisionByAgent: {},
  });
  useLoopStore.getState().resetSessionMode();
  vi.mocked(providerApi.listProviders).mockResolvedValue([
    {
      id: "dash",
      name: "DashScope",
      api_key: "sk",
      base_url: "https://x",
      require_api_key: true,
      is_custom: false,
      is_local: false,
      models: [
        { id: "qwen3-max", name: "Qwen3 Max" },
        { id: "qwen-plus", name: "Qwen Plus" },
      ],
      extra_models: [],
    },
  ] as unknown as Awaited<ReturnType<typeof providerApi.listProviders>>);
});

describe("AdvisorModelsPill", () => {
  it("shows advisor \u2192 worker by display name and opens the panel", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <SessionModelPicker advisor agentId="a1" sessionId="draft" />,
    );
    const pill = screen.getByTestId("advisor-models-pill");
    await waitFor(() =>
      expect(pill).toHaveTextContent("Qwen3 Max \u2192 Qwen Plus"),
    );
    expect(pill).toHaveAttribute(
      "title",
      "loop.advisorSetup.pairTooltip: Qwen3 Max \u2192 Qwen Plus",
    );
    await user.click(pill);
    expect(await screen.findByTestId("advisor-setup")).toBeInTheDocument();
  });

  it("useIsAdvisorConversation follows the loop store", () => {
    const { result, rerender } = renderHook(() => useIsAdvisorConversation());
    expect(result.current).toBe(false);
    useLoopStore.getState().setAvailableModes([ADVISOR]);
    useLoopStore.getState().setSelectedMode("advisor");
    rerender();
    expect(result.current).toBe(true);
    useLoopStore.getState().resetSessionMode();
    useLoopStore.getState().setSessionMode(ADVISOR, "running");
    rerender();
    expect(result.current).toBe(true);
  });
});
