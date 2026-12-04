import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { request } from "@/api/request";
import { ToolExecutionLevelCard } from "./ToolExecutionLevelCard";

vi.mock("@/api/request", () => ({ request: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const connected = "agentConfig.toolExecutionLevel.decisionModelConnected";
const notConnected = "agentConfig.toolExecutionLevel.jevRequiresDecision";

function card(agentId: string) {
  return (
    <MemoryRouter>
      <ToolExecutionLevelCard
        agentId={agentId}
        value="JEV"
        onChange={vi.fn()}
      />
    </MemoryRouter>
  );
}

afterEach(() => vi.resetAllMocks());

describe("ToolExecutionLevelCard", () => {
  it.each([
    { configured: true, shown: connected, hidden: notConnected },
    { configured: false, shown: notConnected, hidden: connected },
  ])(
    "uses the current agent's decision model status ($configured)",
    async ({ configured, shown, hidden }) => {
      vi.mocked(request).mockResolvedValue({
        decision_model_configured: configured,
      });
      render(card("current-agent"));

      expect(await screen.findByText(shown)).toBeInTheDocument();
      expect(screen.queryByText(hidden)).not.toBeInTheDocument();
      expect(request).toHaveBeenCalledWith("/chats/thinking-default", {
        headers: { "X-Agent-Id": "current-agent" },
        signal: expect.any(AbortSignal),
      });
    },
  );

  it("clears the previous agent's status without treating errors as unconfigured", async () => {
    vi.mocked(request)
      .mockResolvedValueOnce({ decision_model_configured: true })
      .mockRejectedValueOnce(new Error("Unavailable"));
    const { rerender } = render(card("first-agent"));
    expect(await screen.findByText(connected)).toBeInTheDocument();

    await act(async () => rerender(card("other-agent")));
    expect(request).toHaveBeenLastCalledWith("/chats/thinking-default", {
      headers: { "X-Agent-Id": "other-agent" },
      signal: expect.any(AbortSignal),
    });
    expect(screen.queryByText(connected)).not.toBeInTheDocument();
    expect(screen.queryByText(notConnected)).not.toBeInTheDocument();
  });
});
