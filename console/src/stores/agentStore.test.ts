import { describe, it, expect, beforeEach, vi } from "vitest";
import {
  applyRemoteServiceError,
  remoteAgentSummaries,
  useAgentStore,
} from "./agentStore";
import type { AgentSummary } from "@/api/types/agents";

const mocks = vi.hoisted(() => ({
  listAgents: vi.fn(),
}));

vi.mock("../api/modules/agents", () => ({
  agentsApi: {
    listAgents: mocks.listAgents,
  },
}));

const mockAgent = (id: string): AgentSummary =>
  ({ id, name: `Agent ${id}` }) as AgentSummary;

describe("agentStore", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Reset to initial state before each test
    useAgentStore.setState({
      selectedAgent: "default",
      agents: [],
      lastChatIdByAgent: {},
    });
  });

  // ---------------------------------------------------------------------------
  // Initial state
  // ---------------------------------------------------------------------------

  it('initial selectedAgent is "default"', () => {
    expect(useAgentStore.getState().selectedAgent).toBe("default");
  });

  it("initial agents is an empty array", () => {
    expect(useAgentStore.getState().agents).toEqual([]);
  });

  // ---------------------------------------------------------------------------
  // setSelectedAgent
  // ---------------------------------------------------------------------------

  it("setSelectedAgent updates selectedAgent", () => {
    useAgentStore.getState().setSelectedAgent("agent-123");
    expect(useAgentStore.getState().selectedAgent).toBe("agent-123");
  });

  // ---------------------------------------------------------------------------
  // setAgents
  // ---------------------------------------------------------------------------

  it("setAgents replaces the entire agents list", () => {
    const agents = [mockAgent("1"), mockAgent("2")];
    useAgentStore.getState().setAgents(agents);
    expect(useAgentStore.getState().agents).toEqual(agents);
  });

  it("setAgents with empty array clears the list", () => {
    useAgentStore.getState().setAgents([mockAgent("1")]);
    useAgentStore.getState().setAgents([]);
    expect(useAgentStore.getState().agents).toEqual([]);
  });

  it("deduplicates concurrent agent refresh requests", async () => {
    let resolveRequest!: (value: { agents: AgentSummary[] }) => void;
    mocks.listAgents.mockReturnValue(
      new Promise((resolve) => {
        resolveRequest = resolve;
      }),
    );

    const firstRefresh = useAgentStore.getState().refreshAgents();
    const secondRefresh = useAgentStore.getState().refreshAgents();

    expect(mocks.listAgents).toHaveBeenCalledOnce();
    resolveRequest({ agents: [mockAgent("1")] });
    await Promise.all([firstRefresh, secondRefresh]);

    expect(useAgentStore.getState().agents).toEqual([mockAgent("1")]);
  });

  it("allows a new refresh after the previous request settles", async () => {
    mocks.listAgents.mockResolvedValue({ agents: [] });

    await useAgentStore.getState().refreshAgents();
    await useAgentStore.getState().refreshAgents();

    expect(mocks.listAgents).toHaveBeenCalledTimes(2);
  });

  it("allows a new refresh after the previous request fails", async () => {
    mocks.listAgents
      .mockRejectedValueOnce(new Error("request failed"))
      .mockResolvedValueOnce({ agents: [mockAgent("1")] });

    await expect(useAgentStore.getState().refreshAgents()).rejects.toThrow(
      "request failed",
    );
    await useAgentStore.getState().refreshAgents();

    expect(mocks.listAgents).toHaveBeenCalledTimes(2);
    expect(useAgentStore.getState().agents).toEqual([mockAgent("1")]);
  });

  // ---------------------------------------------------------------------------
  // addAgent
  // ---------------------------------------------------------------------------

  it("addAgent appends to the end of the list", () => {
    useAgentStore.getState().setAgents([mockAgent("1")]);
    useAgentStore.getState().addAgent(mockAgent("2"));
    expect(useAgentStore.getState().agents).toHaveLength(2);
    expect(useAgentStore.getState().agents[1].id).toBe("2");
  });

  it("addAgent on empty list results in length 1", () => {
    useAgentStore.getState().addAgent(mockAgent("1"));
    expect(useAgentStore.getState().agents).toHaveLength(1);
  });

  // ---------------------------------------------------------------------------
  // removeAgent
  // ---------------------------------------------------------------------------

  it("removeAgent removes the agent with matching id", () => {
    useAgentStore
      .getState()
      .setAgents([mockAgent("1"), mockAgent("2"), mockAgent("3")]);
    useAgentStore.getState().removeAgent("2");
    const ids = useAgentStore.getState().agents.map((a) => a.id);
    expect(ids).toEqual(["1", "3"]);
  });

  it("removeAgent with non-existent id does not throw and list is unchanged", () => {
    useAgentStore.getState().setAgents([mockAgent("1")]);
    useAgentStore.getState().removeAgent("999");
    expect(useAgentStore.getState().agents).toHaveLength(1);
  });

  // ---------------------------------------------------------------------------
  // updateAgent
  // ---------------------------------------------------------------------------

  it("updateAgent modifies fields of the matching agent", () => {
    useAgentStore.getState().setAgents([mockAgent("1"), mockAgent("2")]);
    useAgentStore.getState().updateAgent("1", { name: "Updated Name" });
    const agent = useAgentStore.getState().agents.find((a) => a.id === "1");
    expect(agent?.name).toBe("Updated Name");
  });

  it("updateAgent only modifies the target, leaving others unchanged", () => {
    useAgentStore.getState().setAgents([mockAgent("1"), mockAgent("2")]);
    useAgentStore.getState().updateAgent("1", { name: "New Name" });
    const agent2 = useAgentStore.getState().agents.find((a) => a.id === "2");
    expect(agent2?.name).toBe("Agent 2");
  });

  it("updateAgent with non-existent id does not throw and list is unchanged", () => {
    useAgentStore.getState().setAgents([mockAgent("1")]);
    expect(() =>
      useAgentStore.getState().updateAgent("999", { name: "Ghost" }),
    ).not.toThrow();
    expect(useAgentStore.getState().agents).toHaveLength(1);
  });

  // ---------------------------------------------------------------------------
  // lastChatIdByAgent
  // ---------------------------------------------------------------------------

  it("setLastChatId stores chat id per agent", () => {
    useAgentStore.getState().setLastChatId("agent-1", "chat-1");
    expect(useAgentStore.getState().getLastChatId("agent-1")).toBe("chat-1");
  });

  it("removeLastChatId removes the stored chat id for an agent", () => {
    useAgentStore.getState().setLastChatId("agent-1", "chat-1");
    useAgentStore.getState().setLastChatId("agent-2", "chat-2");
    useAgentStore.getState().removeLastChatId("agent-1");
    expect(useAgentStore.getState().getLastChatId("agent-1")).toBeUndefined();
    expect(useAgentStore.getState().getLastChatId("agent-2")).toBe("chat-2");
  });

  it("removeLastChatId with non-existent id does not throw and leaves others", () => {
    useAgentStore.getState().setLastChatId("agent-1", "chat-1");
    expect(() =>
      useAgentStore.getState().removeLastChatId("agent-999"),
    ).not.toThrow();
    expect(useAgentStore.getState().getLastChatId("agent-1")).toBe("chat-1");
  });

  it("setLastChatId does not persist temporary local timestamp ids", () => {
    useAgentStore.getState().setLastChatId("agent-1", "1785114733908-0l0jmai");
    expect(useAgentStore.getState().getLastChatId("agent-1")).toBeUndefined();
  });

  it("setLastChatId removes existing entry when given a temporary local id", () => {
    useAgentStore.getState().setLastChatId("agent-1", "chat-1");
    useAgentStore.getState().setLastChatId("agent-1", "1785114733908-0l0jmai");
    expect(useAgentStore.getState().getLastChatId("agent-1")).toBeUndefined();
    expect(useAgentStore.getState().getLastChatId("agent-2")).toBeUndefined();
  });
});

describe("remote agents", () => {
  const state = {
    services: [
      {
        id: "devbox-8088",
        host: "devbox",
        port: 8088,
        state: "ready" as const,
      },
    ],
    agents: [
      {
        service_id: "devbox-8088",
        agent_id: "coder",
        name: "Coder",
        enabled: false,
        backend: "codex",
        backend_capabilities: { attachments: true, workspace_ui: true },
        backend_model: "gpt-x",
      },
      { service_id: "devbox-8088", agent_id: "default", name: "Default" },
    ],
  };

  it("keeps the backend the remote reported", () => {
    const [coder, plain] = remoteAgentSummaries(state);
    expect(coder.id).toBe("remote:devbox-8088:coder");
    expect(coder.backend).toBe("codex");
    expect(coder.enabled).toBe(false);
    expect(plain.enabled).toBe(true);
    expect(coder.backend_model).toBe("gpt-x");
    expect(coder.backend_capabilities?.attachments).toBe(true);
    // Files, terminal and native tool pages read this service: hidden.
    expect(coder.backend_capabilities?.workspace_ui).toBe(false);
    expect(coder.remote?.agent_id).toBe("coder");
    // Older entries without metadata are QwenPaw agents.
    expect(plain.backend).toBe("qwenpaw");
  });

  it("remembers the last local agent for links without an owner", () => {
    useAgentStore.getState().setSelectedAgent("qa");
    useAgentStore.getState().setSelectedAgent("remote:devbox-8088:coder");
    expect(useAgentStore.getState().lastLocalAgent).toBe("qa");
  });

  it("marks only the failing service blocked", () => {
    const agents = [
      ...remoteAgentSummaries(state),
      { id: "default", name: "Local" } as AgentSummary,
    ];
    const next = applyRemoteServiceError(agents, {
      serviceId: "devbox-8088",
      code: "remote_login_required",
    });
    expect(next[0].remote?.state).toBe("login_required");
    expect(next[0].startup_status).toBe("failed");
    expect(next[2]).toBe(agents[2]);
    // Unsupported operations do not mean the service is down.
    expect(
      applyRemoteServiceError(agents, {
        serviceId: "devbox-8088",
        code: "remote_operation_not_supported",
      }),
    ).toBe(agents);
  });
});
