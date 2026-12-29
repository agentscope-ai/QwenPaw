import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { agentsApi } from "@/api/modules/agents";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useAgentStore } from "@/stores/agentStore";
import { useImportJob } from "./useImportJob";
import ImportPage from ".";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: { agent?: string; count?: number }) =>
      values?.agent
        ? `${key}:${values.agent}`
        : values?.count
        ? `${key}:${values.count}`
        : key,
  }),
}));
vi.mock("./useImportJob", () => ({ useImportJob: vi.fn() }));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ current }: { current: string }) => <h1>{current}</h1>,
}));

const actions = {
  detect: vi.fn(),
  scan: vi.fn(),
  start: vi.fn(),
  retry: vi.fn(),
  cancel: vi.fn(),
  reset: vi.fn(),
};

function state(overrides = {}) {
  return {
    sources: [
      {
        source: "codex",
        name: "Codex",
        detected: true,
        plugin_id: "qwenpaw-harness-codex",
        plugin_state: "available",
      },
      {
        source: "qoder",
        name: "Qoder",
        detected: true,
        plugin_id: "qwenpaw-harness-qoder",
        plugin_state: "available",
      },
    ],
    job: null,
    selectedAgent: "agent",
    loading: false,
    error: "",
    detectError: "",
    ...actions,
    ...overrides,
  };
}

function jobSnapshot(jobState: string) {
  return {
    job_id: "job",
    agent_id: "agent",
    state: jobState,
    seq: 2,
    logs: [],
    providers: [],
  };
}

function renderPage() {
  function Location() {
    const location = useLocation();
    return (
      <output data-testid="location">
        {location.pathname + location.search}
      </output>
    );
  }
  return render(
    <MemoryRouter>
      <ImportPage />
      <Location />
    </MemoryRouter>,
  );
}

describe("ImportPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAgentStore.setState({
      selectedAgent: "agent",
      agents: ["qwenpaw", "codex", "qoder"].map((backend) => ({
        id: backend === "qwenpaw" ? "agent" : backend,
        name: backend,
        description: "",
        workspace_dir: "",
        enabled: true,
        backend,
      })),
    });
    vi.mocked(actions.detect).mockResolvedValue([]);
  });

  it("keeps Continue idle during source detection and busy during scan", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({ loading: true, sources: [] }) as never,
    );
    const view = renderPage();
    const button = () =>
      screen.getByRole("button", { name: /portabilityImport.continue/ });
    expect(button()).toBeDisabled();
    expect(button()).toHaveAttribute("aria-busy", "false");

    for (const loading of [false, true, false]) {
      vi.mocked(useImportJob).mockReturnValue(state({ loading }) as never);
      view.rerender(
        <MemoryRouter>
          <ImportPage />
        </MemoryRouter>,
      );
      expect(button()).toHaveAttribute("aria-busy", String(loading));
      if (loading) fireEvent.click(button());
    }
    expect(actions.scan).not.toHaveBeenCalled();
    expect(button()).toBeEnabled();
  });

  describe("direct entry without an agent selector", () => {
    afterEach(() => {
      vi.restoreAllMocks();
    });

    it("shares a pending refresh and waits for the selected backend", async () => {
      const { agents, refreshAgents } = useAgentStore.getState();
      const list = vi
        .spyOn(agentsApi, "listAgents")
        .mockResolvedValue({ agents });
      useAgentStore.setState({ agents: [], selectedAgent: "codex" });
      const pending = refreshAgents();
      renderPage();
      expect(useImportJob).not.toHaveBeenCalled();
      await act(async () => pending);
      expect(list).toHaveBeenCalledTimes(1);
      expect(screen.getByText("portabilityImport.qwenpawOnly")).toBeVisible();
      expect(useImportJob).not.toHaveBeenCalled();
    });

    it.each(["error", "empty", "missing"])(
      "keeps the target on %s and retries without falling back",
      async (scenario) => {
        const { agents } = useAgentStore.getState();
        const other = { ...agents[0], id: "default" };
        const list = vi.spyOn(agentsApi, "listAgents");
        if (scenario === "error")
          list.mockRejectedValueOnce(new Error("offline"));
        else
          list.mockResolvedValueOnce({
            agents: scenario === "empty" ? [] : [other],
          });
        list.mockResolvedValueOnce({ agents: [other, ...agents] });
        useAgentStore.setState({ agents: [] });
        vi.mocked(useImportJob).mockReturnValue(state() as never);
        renderPage();
        const alert = await screen.findByRole("alert");
        expect(alert).toHaveTextContent(
          scenario === "error" ? "agent.loadFailed" : "agent.directory.empty",
        );
        expect(alert).toHaveTextContent(
          scenario === "empty"
            ? "agent.directory.list (0)"
            : "portabilityImport.targetAgent:agent",
        );
        expect(list).toHaveBeenCalledTimes(1);
        expect(useImportJob).not.toHaveBeenCalled();
        expect(useAgentStore.getState().selectedAgent).toBe("agent");
        fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
        await waitFor(() => expect(actions.detect).toHaveBeenCalledOnce());
        expect(list).toHaveBeenCalledTimes(2);
        expect(useAgentStore.getState().selectedAgent).toBe("agent");
      },
    );
  });

  it.each(["codex", "qoder"])(
    "blocks direct access and unmounts the workflow when switching to %s",
    (backend) => {
      vi.mocked(useImportJob).mockReturnValue(state() as never);
      useAgentStore.setState({ selectedAgent: backend });
      renderPage();
      expect(useImportJob).not.toHaveBeenCalled();
      expect(screen.getByText("portabilityImport.qwenpawOnly")).toBeVisible();

      act(() => useAgentStore.setState({ selectedAgent: "agent" }));
      expect(actions.detect).toHaveBeenCalled();
      const calls = vi.mocked(useImportJob).mock.calls.length;

      act(() => useAgentStore.setState({ selectedAgent: backend }));
      expect(useImportJob).toHaveBeenCalledTimes(calls);
      expect(screen.getByText("portabilityImport.qwenpawOnly")).toBeVisible();
      expect(screen.queryByRole("button")).toBeNull();
    },
  );

  it("detects applications and supports multi-source selection", () => {
    vi.mocked(useImportJob).mockReturnValue(state() as never);
    renderPage();

    expect(actions.detect).toHaveBeenCalled();
    expect(screen.getByRole("checkbox", { name: "Codex" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Qoder" })).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "portabilityImport.continue" }),
    );
    expect(actions.scan).toHaveBeenCalledWith(["codex", "qoder"]);
  });

  it.each([
    ["missing", "source", "pluginManager.installBtn", "official"],
    ["disabled", "source", "common.enable", "installed"],
    ["failed", "error", "pluginManager.repair", "installed"],
  ])(
    "guides a %s Harness requirement to plugin management",
    (pluginState, origin, action, view) => {
      const plugin_id = "qwenpaw-harness-codex";
      vi.mocked(useImportJob).mockReturnValue(
        state(
          origin === "source"
            ? {
                sources: [
                  {
                    source: "codex",
                    name: "Codex",
                    detected: true,
                    plugin_id,
                    plugin_state: pluginState,
                  },
                ],
              }
            : {
                sources: [],
                error: "Harness plugin required",
                requirement: {
                  code: "harness_plugin_required",
                  source: "codex",
                  plugin_id,
                  state: pluginState,
                },
              },
        ) as never,
      );
      renderPage();
      if (origin === "source")
        expect(screen.getByRole("checkbox", { name: "Codex" })).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: action }));
      expect(screen.getByTestId("location")).toHaveTextContent(
        `/market?tab=plugins&view=${view}&plugin=${plugin_id}`,
      );
      expect(actions.scan).not.toHaveBeenCalled();
    },
  );

  it("isolates stale Agent A sources while Agent B retries detection", async () => {
    vi.mocked(actions.detect)
      .mockReset()
      .mockRejectedValueOnce(new Error("Sources unavailable"))
      .mockResolvedValueOnce([
        {
          source: "qoder",
          name: "Qoder",
          detected: true,
          plugin_id: "qwenpaw-harness-qoder",
          plugin_state: "available",
        },
      ]);
    vi.mocked(useImportJob).mockReturnValue(
      state({
        selectedAgent: "agent-b",
        sources: [
          {
            source: "codex",
            name: "Agent A Codex",
            detected: true,
            plugin_id: "qwenpaw-harness-codex",
            plugin_state: "available",
          },
        ],
        error: "Sources unavailable",
        detectError: "Sources unavailable",
      }) as never,
    );
    const view = renderPage();

    const retry = screen.getByRole("button", { name: "common.retry" });
    expect(screen.getByRole("alert")).toHaveTextContent("Sources unavailable");
    expect(screen.queryByText("Agent A Codex")).toBeNull();
    expect(screen.queryByText("portabilityImport.noSources")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "portabilityImport.continue" }),
    ).toBeNull();

    fireEvent.click(retry);
    await waitFor(() => expect(actions.detect).toHaveBeenCalledTimes(2));
    expect(actions.scan).not.toHaveBeenCalled();
    expect(actions.start).not.toHaveBeenCalled();
    expect(actions.retry).not.toHaveBeenCalled();

    vi.mocked(useImportJob).mockReturnValue(
      state({
        selectedAgent: "agent-b",
        sources: [
          {
            source: "qoder",
            name: "Qoder",
            detected: true,
            plugin_id: "qwenpaw-harness-qoder",
            plugin_state: "available",
          },
        ],
      }) as never,
    );
    view.rerender(
      <MemoryRouter>
        <ImportPage />
      </MemoryRouter>,
    );

    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Agent A Codex")).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Qoder" })).toBeChecked();
    expect(
      screen.getByRole("button", { name: "portabilityImport.continue" }),
    ).toBeEnabled();
    expect(actions.scan).not.toHaveBeenCalled();
    expect(actions.start).not.toHaveBeenCalled();
    expect(actions.retry).not.toHaveBeenCalled();
  });

  it.each(["missing", "failed", "disabled"])(
    "does not claim detection ran when the plugin is %s",
    (plugin_state) => {
      vi.mocked(useImportJob).mockReturnValue(
        state({
          sources: [
            {
              source: "codex",
              name: "Codex",
              plugin_state,
              plugin_id: "qwenpaw-harness-codex",
              detected: false,
            },
          ],
        }) as never,
      );
      renderPage();
      expect(
        screen.getByText("portabilityImport.dependency." + plugin_state),
      ).toBeVisible();
      expect(screen.queryByText("portabilityImport.notDetected")).toBeNull();
      expect(screen.queryByText("portabilityImport.noSources")).toBeNull();
      expect(
        screen.getByRole("button", { name: "portabilityImport.continue" }),
      ).toBeDisabled();
    },
  );
  it("explains missing detectors once and preserves both install actions", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({
        sources: state().sources.map((source) => ({
          ...source,
          detected: false,
          plugin_state: "missing",
        })),
      }) as never,
    );
    renderPage();
    expect(
      screen.getByText(/portabilityImport.detectionRequired/),
    ).toHaveTextContent("portabilityImport.description");
    expect(
      screen.getAllByRole("button", { name: "pluginManager.installBtn" }),
    ).toHaveLength(2);
    expect(screen.getByText("portabilityImport.chooseSources")).toBeVisible();
    expect(screen.queryByText("portabilityImport.notDetected")).toBeNull();
    expect(
      screen.getByRole("button", { name: "portabilityImport.continue" }),
    ).toBeDisabled();
  });

  it("reports negative detection only for checked sources and keeps eligible sources selectable", async () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({
        sources: [
          {
            name: "Codex",
            source: "codex",
            plugin_state: "missing",
            detected: false,
          },
          {
            name: "Qoder",
            source: "qoder",
            plugin_state: "available",
            detected: true,
          },
          {
            name: "Other",
            source: "other",
            plugin_state: "available",
            detected: false,
          },
        ],
      }) as never,
    );
    renderPage();
    expect(screen.getAllByText("portabilityImport.notDetected")).toHaveLength(
      1,
    );
    expect(screen.getByRole("checkbox", { name: "Qoder" })).toBeChecked();
    expect(
      screen.getByRole("button", { name: "portabilityImport.continue" }),
    ).toBeEnabled();
  });
  it("keeps a successful empty detection distinct from failure", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({ sources: [], error: "" }) as never,
    );
    renderPage();

    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "common.retry" })).toBeNull();
    expect(screen.getByText("portabilityImport.noSources")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "portabilityImport.continue" }),
    ).toBeDisabled();
  });

  it("previews source changes and the destination without starting an import", async () => {
    vi.mocked(useImportJob).mockReturnValue(state() as never);
    renderPage();
    const route = within(
      screen.getByRole("region", { name: "portabilityImport.title" }),
    );
    await waitFor(() => expect(route.getByText("Codex")).toBeVisible());
    expect(
      route.getByText("portabilityImport.targetAgent:qwenpaw"),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("checkbox", { name: "Codex" }));
    await waitFor(() => expect(route.queryByText("Codex")).toBeNull());
    expect(route.getByText("Qoder")).toBeVisible();
    expect(actions.scan).not.toHaveBeenCalled();
    expect(actions.start).not.toHaveBeenCalled();
  });

  it("keeps scanning in the inventory stage without import progress", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({ job: jobSnapshot("scanning") }) as never,
    );
    renderPage();

    expect(screen.getByText("portabilityImport.scanning")).toBeVisible();
    expect(screen.queryByText("portabilityImport.importing")).toBeNull();
    expect(screen.queryByText("portabilityImport.keepOpen")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(
      screen
        .getByText("portabilityImport.steps.inventory")
        .closest(".ant-steps-item"),
    ).toHaveClass("ant-steps-item-process");
  });

  it.each([
    ["running", "portabilityImport.importing", "portabilityImport.keepOpen"],
    [
      "cancelling",
      "portabilityImport.cancelling",
      "portabilityImport.cancellingHint",
    ],
    ["completed", "portabilityImport.finished", ""],
    ["failed", "portabilityImport.states.failed", ""],
    ["interrupted", "tool.interruptedTitle", ""],
    ["completed_with_issues", "portabilityImport.withIssues", ""],
  ])("shows %s progress with its matching copy", (jobState, title, hint) => {
    vi.mocked(useImportJob).mockReturnValue(
      state({ job: jobSnapshot(jobState) }) as never,
    );
    renderPage();

    expect(screen.queryByText("portabilityImport.scanning")).toBeNull();
    expect(screen.getByRole("heading", { name: title })).toBeVisible();
    if (hint) expect(screen.getByText(hint)).toBeVisible();
    else expect(screen.queryByText("portabilityImport.keepOpen")).toBeNull();
    expect(screen.getByRole("progressbar")).toBeVisible();
  });

  it("keeps a failed scan cancellable when no provider is ready", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({
        job: {
          ...jobSnapshot("awaiting_selection"),
          providers: [
            {
              source: "codex",
              state: "failed",
              selection: {},
              assets: [],
              error: "Offline",
            },
          ],
        },
      }) as never,
    );
    renderPage();
    expect(screen.getByText("Offline")).toBeVisible();
    expect(screen.getByRole("button", { name: "common.cancel" })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "portabilityImport.start" }),
    ).toBeDisabled();
  });

  it("shows default-selected conversations and grouped assets", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({
        selectedAgent: "other-agent",
        job: {
          job_id: "job",
          agent_id: "agent",
          state: "awaiting_selection",
          seq: 2,
          logs: [],
          providers: [
            {
              source: "codex",
              state: "ready",
              plan_id: "plan",
              sessions_total: 4,
              sessions_processed: 0,
              sessions_imported: 0,
              selection: {
                sessions: true,
                cron: ["heartbeat-1"],
                skills: ["skill-1"],
              },
              assets: [
                {
                  asset_type: "cron",
                  source_id: "heartbeat-1",
                  name: "Heartbeat",
                  state: "pending",
                  enabled: null,
                  message: "",
                  requires_sessions: true,
                },
                {
                  asset_type: "skill",
                  source_id: "skill-1",
                  name: "Review Skill",
                  state: "pending",
                  enabled: null,
                  message: "",
                  requires_sessions: false,
                },
              ],
              error: "",
            },
          ],
        },
      }) as never,
    );
    renderPage();

    expect(screen.queryByText("portabilityImport.scanning")).toBeNull();
    expect(screen.queryByText("portabilityImport.importing")).toBeNull();
    expect(screen.queryByText("portabilityImport.keepOpen")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(
      screen.getByText("portabilityImport.conversations"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("portabilityImport.toolsSetup"),
    ).toBeInTheDocument();
    expect(screen.getByText("Review Skill")).toBeInTheDocument();
    expect(
      screen.getByText("portabilityImport.targetAgent:agent"),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "portabilityImport.start" }),
    );
    expect(actions.start).toHaveBeenCalledWith({
      codex: expect.objectContaining({ sessions: true, skills: ["skill-1"] }),
    });
    fireEvent.click(
      screen.getByRole("checkbox", {
        name: "portabilityImport.conversations",
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "portabilityImport.start" }),
    );
    expect(actions.start).toHaveBeenLastCalledWith({
      codex: expect.objectContaining({
        sessions: false,
        cron: ["heartbeat-1"],
      }),
    });
    fireEvent.click(screen.getByRole("checkbox", { name: "Heartbeat" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Review Skill" }));
    expect(
      screen.getByRole("button", { name: "portabilityImport.start" }),
    ).toBeDisabled();
  });

  it("requires an explicit confirmation before importing a plugin", () => {
    vi.mocked(useImportJob).mockReturnValue(
      state({
        job: {
          job_id: "job",
          agent_id: "agent",
          state: "awaiting_selection",
          seq: 2,
          logs: [],
          providers: [
            {
              source: "codex",
              state: "ready",
              plan_id: "plan",
              sessions_total: 0,
              sessions_processed: 0,
              sessions_imported: 0,
              selection: { plugins: [] },
              assets: [
                {
                  asset_type: "plugin",
                  source_id: "plugin-1",
                  name: "Plugin One",
                  state: "pending",
                  enabled: null,
                  message: "",
                },
              ],
              error: "",
            },
          ],
        },
      }) as never,
    );
    renderPage();

    const plugin = screen.getByRole("checkbox", { name: "Plugin One" });
    expect(plugin).not.toBeChecked();
    fireEvent.click(plugin);
    fireEvent.click(
      screen.getByRole("button", { name: "portabilityImport.start" }),
    );
    expect(actions.start).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("checkbox", {
        name: "portabilityImport.pluginWarningConfirm",
      }),
    );
    fireEvent.click(
      screen.getByRole("button", {
        name: "portabilityImport.pluginWarningAction",
      }),
    );
    expect(actions.start).toHaveBeenCalledWith(
      { codex: { plugins: ["plugin-1"] } },
      true,
    );
  });

  it.each(["toolsSetup", "groups.skill"])(
    "excludes blocked assets from %s selection without blocking conversations",
    (toggle) => {
      vi.mocked(useImportJob).mockReturnValue(
        state({
          job: {
            job_id: "job",
            agent_id: "agent",
            state: "awaiting_selection",
            seq: 2,
            logs: [],
            providers: [
              {
                source: "codex",
                state: "ready",
                plan_id: "plan",
                sessions_total: 1,
                sessions_processed: 0,
                sessions_imported: 0,
                selection: { sessions: true, skills: [], plugins: [] },
                assets: [
                  {
                    asset_type: "skill",
                    source_id: "good",
                    name: "Good Skill",
                    state: "pending",
                  },
                  {
                    asset_type: "skill",
                    source_id: "bad",
                    name: "Bad Skill",
                    state: "pending",
                    blocked_reason: "Skill exceeds size limit",
                  },
                  {
                    asset_type: "plugin",
                    source_id: "bad-plugin",
                    name: "Bad Plugin",
                    state: "pending",
                    blocked_reason: "Cannot read plugin",
                  },
                ],
                error: "",
              },
            ],
          },
        }) as never,
      );
      renderPage();
      expect(screen.getByText("Skill exceeds size limit")).toBeVisible();
      expect(
        screen.getByRole("checkbox", { name: "Bad Skill" }),
      ).toBeDisabled();
      expect(
        screen.getByRole("checkbox", { name: "Bad Plugin" }),
      ).toBeDisabled();
      expect(
        screen.getByRole("checkbox", {
          name: /portabilityImport.groups.plugin/,
        }),
      ).toBeDisabled();
      fireEvent.click(
        screen.getByRole("checkbox", {
          name: new RegExp(`portabilityImport.${toggle}`),
        }),
      );
      expect(
        screen.getByRole("checkbox", { name: "Good Skill" }),
      ).toBeChecked();
      expect(
        screen.getByRole("checkbox", { name: "Bad Skill" }),
      ).not.toBeChecked();
      fireEvent.click(
        screen.getByRole("button", { name: "portabilityImport.start" }),
      );
      expect(actions.start).toHaveBeenCalledWith({
        codex: expect.objectContaining({
          sessions: true,
          skills: ["good"],
          plugins: [],
        }),
      });
    },
  );

  it("keeps a cancelling import visible", async () => {
    vi.mocked(actions.cancel).mockResolvedValue({ state: "cancelling" });
    vi.mocked(useImportJob).mockReturnValue(
      state({
        job: {
          job_id: "job",
          agent_id: "agent",
          state: "running",
          seq: 2,
          logs: [],
          providers: [],
        },
      }) as never,
    );
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: "common.cancel" }));

    await waitFor(() => expect(actions.cancel).toHaveBeenCalled());
    expect(actions.reset).not.toHaveBeenCalled();
  });
});
