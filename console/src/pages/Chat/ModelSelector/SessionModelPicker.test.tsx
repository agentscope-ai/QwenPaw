import { describe, expect, it, vi, beforeEach } from "vitest";
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { useState, type ComponentProps } from "react";
import { sessionThinkingApi } from "@/features/thinking/sessionThinkingApi";
import { SessionBackendChoices } from "./SessionBackendChoices";
import { agentsApi } from "@/api/modules/agents";
import { harnessApi } from "@/api/modules/harness";
import { renderWithProviders } from "@/test/common_setup";
import type { BackendModelSettings } from "./useBackendModelSettings";
import { SessionModelPicker } from "./SessionModelPicker";
import type { HarnessPreferences } from "@/features/session-settings/sessionBackend";

const { mockUpdateAgent, mockUseAgentStore } = vi.hoisted(() => ({
  mockUpdateAgent: vi.fn(),
  mockUseAgentStore: vi.fn(),
}));

vi.mock("@/api/modules/agents", () => ({
  agentsApi: {
    updateBackendSettings: vi.fn(),
  },
}));

vi.mock("@/api/modules/harness", () => ({
  harnessApi: {
    listModels: vi.fn(),
    status: vi.fn(),
  },
}));

vi.mock("@/stores/agentStore", () => ({
  useAgentStore: mockUseAgentStore,
}));

const models = [
  {
    id: "codex-mini",
    name: "Codex Mini",
    description: "",
    is_default: false,
    reasoning_efforts: ["low"],
    default_reasoning_effort: "low",
  },
  {
    id: "gpt-codex",
    name: "GPT Codex",
    description: "",
    is_default: true,
    reasoning_efforts: ["medium", "high"],
    default_reasoning_effort: "medium",
  },
];

function setupAgent(backendModel: string | null) {
  mockUseAgentStore.mockReturnValue({
    selectedAgent: "codex-agent",
    agents: [
      {
        id: "codex-agent",
        backend: "codex",
        backend_model: backendModel,
      },
    ],
    updateAgent: mockUpdateAgent,
  });
}

const harness = (
  id: string,
  capabilities: Record<string, unknown> = { session_handoff: true },
) => ({
  id,
  label: id,
  plugin_id: id,
  config_fields: [],
  status: "available" as const,
  capabilities,
});

function Choices(props: Partial<ComponentProps<typeof SessionBackendChoices>>) {
  return (
    <SessionBackendChoices
      catalog={[]}
      selected="qwenpaw"
      disabled={false}
      saving={false}
      onSelect={vi.fn()}
      {...props}
    />
  );
}

function Picker({
  backendId = "codex",
  sessionControl,
  ...props
}: Partial<BackendModelSettings> &
  Partial<ComponentProps<typeof SessionModelPicker>>) {
  return (
    <SessionModelPicker
      agentId="codex-agent"
      sessionId="s"
      externalBackend={{
        backendId,
        capabilities: { model_selection: true, reasoning_effort: true },
        sessionControl,
      }}
      {...props}
    />
  );
}

async function openPicker() {
  const trigger = screen.getByRole("button", { expanded: false });
  expect(harnessApi.listModels).not.toHaveBeenCalled();
  fireEvent.click(trigger);
  const dialog = await screen.findByRole("dialog");
  return { trigger, dialog, ui: within(dialog) };
}

describe("SessionModelPicker", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    localStorage.clear();
    setupAgent(null);
    vi.mocked(harnessApi.listModels).mockResolvedValue({ models });
    vi.mocked(agentsApi.updateBackendSettings).mockResolvedValue({
      id: "codex-agent",
      name: "Codex Agent",
    });
  });

  it("allows a legacy Harness only on a draft", () => {
    const props = {
      catalog: [harness("old", {})],
      selected: "qwenpaw",
      onSelect: vi.fn(),
    };
    const { rerender } = renderWithProviders(
      <Choices {...props} existingChat />,
    );
    const legacy = screen.getByRole("button", { name: /old/ });
    expect(legacy).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(legacy);
    expect(props.onSelect).not.toHaveBeenCalled();
    rerender(<Choices {...props} />);
    fireEvent.click(legacy);
    expect(props.onSelect).toHaveBeenCalledWith("old");
  });

  it("opens on demand after setup and offers to reconnect an unsigned-in Harness", async () => {
    setupAgent("gpt-codex");
    vi.mocked(harnessApi.status).mockResolvedValue({
      installed: true,
      authenticated: false,
      requires_authentication: true,
    });
    const choose = vi.fn();
    const configure = vi.fn();
    renderWithProviders(
      <Picker
        backendChoices={
          <Choices
            catalog={[harness("codex")]}
            selected="codex"
            setupHarness="codex"
            onSelect={choose}
            onConfigure={configure}
          />
        }
      />,
    );
    const { trigger, dialog, ui } = await openPicker();
    expect(trigger).toHaveAccessibleName("harnessSettings.chooseForChat");
    expect(dialog).toHaveAccessibleName(
      "harnessSettings.chooseHarnessAndModel",
    );
    expect(ui.queryByText("harnessSettings.switchScope")).toBeNull();
    expect(ui.queryByText("harnessSettings.loopNativeOnly")).toBeNull();
    const reconnect = await ui.findByRole("button", {
      name: "harnessSettings.continueSetup",
    });
    const choice = ui.getByRole("button", { name: "codex" });
    expect(choice).toHaveAttribute("aria-disabled", "true");
    expect(choice).not.toHaveFocus();
    fireEvent.click(choice);
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(reconnect);
    expect(configure).toHaveBeenCalledWith("codex");
  });

  it("saves the recommended model for an Agent without one before the panel opens", async () => {
    renderWithProviders(<Picker />);
    await waitFor(() =>
      expect(mockUpdateAgent).toHaveBeenCalledWith("codex-agent", {
        backend_model: "gpt-codex",
        backend_reasoning_effort: "medium",
      }),
    );
    expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
    expect(agentsApi.updateBackendSettings).toHaveBeenCalledWith(
      "codex-agent",
      { model: "gpt-codex", reasoning_effort: "medium" },
    );
    expect(harnessApi.listModels).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { expanded: false })).toBeVisible();
  });

  it("edits the Agent's model in a chat that keeps no settings of its own", async () => {
    // Codex Mini also offers the level saved before, without taking it over.
    vi.mocked(harnessApi.listModels).mockResolvedValue({
      models: [{ ...models[0], reasoning_efforts: ["low", "high"] }, models[1]],
    });
    mockUseAgentStore.mockReturnValue({
      selectedAgent: "codex-agent",
      agents: [
        {
          id: "codex-agent",
          backend: "codex",
          backend_model: "gpt-codex",
          backend_reasoning_effort: "high",
        },
      ],
      updateAgent: mockUpdateAgent,
    });
    const { unmount } = renderWithProviders(<Picker />);
    let { trigger, ui } = await openPicker();
    const choice = (name: string) => ui.getByRole("button", { name });
    expect(
      await ui.findByRole("button", { name: "GPT Codex" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(trigger).toHaveTextContent("GPT Codex High");
    // The panel says that its choices are the Agent's, not this chat's alone.
    expect(ui.getByText("agent.backend.chatModelHint")).toBeInTheDocument();
    // A saved model is kept as it is, also when it is selected again.
    fireEvent.click(choice("GPT Codex"));
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    // Only the saved level is marked, and it can always be cleared.
    expect(choice("high")).toHaveAttribute("aria-pressed", "true");
    expect(choice("agent.backend.defaultBadge")).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    // The Agent saves a chosen level itself, and a model with its own default.
    // Each save names both: a cleared level keeps the model beside it.
    for (const [name, sent, kept] of [
      [
        "agent.backend.defaultBadge",
        { model: "gpt-codex", reasoning_effort: null },
        { backend_model: "gpt-codex", backend_reasoning_effort: null },
      ],
      [
        "medium",
        { model: "gpt-codex", reasoning_effort: "medium" },
        { backend_model: "gpt-codex", backend_reasoning_effort: "medium" },
      ],
      [
        "Codex Mini",
        { model: "codex-mini", reasoning_effort: "low" },
        { backend_model: "codex-mini", backend_reasoning_effort: "low" },
      ],
    ] as const) {
      await waitFor(() =>
        expect(choice(name)).toHaveAttribute("aria-disabled", "false"),
      );
      fireEvent.click(choice(name));
      await waitFor(() =>
        expect(mockUpdateAgent).toHaveBeenLastCalledWith("codex-agent", kept),
      );
      expect(agentsApi.updateBackendSettings).toHaveBeenLastCalledWith(
        "codex-agent",
        sent,
      );
    }
    // A reset still clears the model.
    const reset = ui.getByRole("button", { name: /resetModel/ });
    await waitFor(() => expect(reset).toBeEnabled());
    fireEvent.click(reset);
    await waitFor(() =>
      expect(mockUpdateAgent).toHaveBeenLastCalledWith("codex-agent", {
        backend_model: null,
        backend_reasoning_effort: null,
      }),
    );
    expect(agentsApi.updateBackendSettings).toHaveBeenLastCalledWith(
      "codex-agent",
      { model: null, reasoning_effort: null },
    );
    unmount();
    vi.mocked(harnessApi.listModels).mockClear();

    // The Agent keeps a model for its own Harness only.
    renderWithProviders(<Picker backendId="other" />);
    ({ trigger, ui } = await openPicker());
    expect(
      ui.getByRole("link", { name: "agent.backend.manageAgentModel" }),
    ).toHaveAttribute("href", "/agents");
    expect(agentsApi.updateBackendSettings).toHaveBeenCalledTimes(4);
  });

  it.each([
    ["low", { model: "codex-mini", reasoning_effort: "low" }],
    ["high", { model: "codex-mini", reasoning_effort: null }],
  ])(
    "keeps %s on a model switch only when supported",
    async (reasoning_effort, saved) => {
      const save = vi.fn().mockResolvedValue(undefined);
      const values = { model: "gpt-codex", reasoning_effort };
      renderWithProviders(<Picker sessionControl={{ values, save }} />);
      const { ui } = await openPicker();
      fireEvent.click(await ui.findByRole("button", { name: "Codex Mini" }));
      expect(save).toHaveBeenCalledWith(saved);
    },
  );

  it.each([
    [["low"], "low", { model: "codex-mini" }],
    [["low", "high"], "low", { model: "codex-mini", reasoning_effort: "high" }],
  ])(
    "inherits the Agent effort on a chat model with levels %j only when supported",
    async (reasoning_efforts, applied, saved) => {
      vi.mocked(harnessApi.listModels).mockResolvedValue({
        models: [{ ...models[0], reasoning_efforts }, models[1]],
      });
      mockUseAgentStore.mockReturnValue({
        selectedAgent: "agent",
        agents: [
          {
            id: "agent",
            backend: "codex",
            backend_model: "gpt-codex",
            backend_reasoning_effort: "high",
          },
        ],
      });
      const save = vi.fn().mockResolvedValue(undefined);
      const { unmount } = renderWithProviders(
        <Picker sessionControl={{ values: {}, save }} />,
      );
      let { trigger, ui } = await openPicker();
      fireEvent.click(await ui.findByRole("button", { name: "Codex Mini" }));
      expect(trigger).toHaveTextContent(/high/i);
      expect(save).toHaveBeenCalledWith(saved);
      unmount();
      vi.mocked(harnessApi.listModels).mockClear();

      // Without a level of its own, this chat no longer follows the Agent's.
      renderWithProviders(
        <Picker sessionControl={{ values: { model: "codex-mini" }, save }} />,
      );
      const closed = screen.getByRole("button", { expanded: false });
      expect(closed).not.toHaveTextContent(/high/i);
      ({ trigger, ui } = await openPicker());
      expect(await ui.findByRole("button", { name: applied })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(trigger).not.toHaveTextContent(/high/i);
      // Selecting the model it already has saves nothing, so a level that
      // was cleared is not filled with the Agent's again.
      save.mockClear();
      fireEvent.click(ui.getByRole("button", { name: "Codex Mini" }));
      expect(save).not.toHaveBeenCalled();
    },
  );

  it("marks the default on its own level and clears the chat override when selected", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const picker = <Picker sessionControl={{ values: {}, save }} />;
    const { unmount } = renderWithProviders(picker);
    const { trigger, ui } = await openPicker();
    expect(
      await ui.findByRole("button", { name: "GPT Codex" }),
    ).toHaveAttribute("aria-pressed", "true");
    const effort = (name: string) => ui.getByRole("button", { name });
    const levels = ui.getByRole("group", {
      name: "agent.backend.reasoningEffort",
    });
    expect(within(levels).getAllByRole("button")).toHaveLength(2);
    expect(effort("medium")).toHaveAttribute("aria-pressed", "true");
    expect(effort("medium")).toHaveTextContent("agent.backend.defaultBadge");
    expect(harnessApi.listModels).toHaveBeenCalledOnce();
    expect(trigger).toHaveTextContent("GPT Codex Medium");
    expect(ui.queryByText("agent.backend.chatModelHint")).toBeNull();
    expect(save).not.toHaveBeenCalled();
    for (const [name, reasoning_effort] of [
      ["high", "high"],
      ["medium", null],
    ] as const) {
      await waitFor(() =>
        expect(effort(name)).toHaveAttribute("aria-disabled", "false"),
      );
      fireEvent.click(effort(name));
      expect(save).toHaveBeenLastCalledWith({ reasoning_effort });
    }
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    unmount();
    renderWithProviders(picker);
    expect(screen.getByRole("button", { expanded: false })).toHaveTextContent(
      "GPT Codex Medium",
    );
    expect(harnessApi.listModels).toHaveBeenCalledOnce();
  });

  it("keeps the Agent default badge on high while the chat uses medium", async () => {
    mockUseAgentStore.mockReturnValue({
      selectedAgent: "agent",
      agents: [
        {
          id: "agent",
          backend: "qwenpaw",
          backend_model_defaults: { codex: { reasoning_effort: "high" } },
        },
      ],
    });
    const save = vi.fn().mockResolvedValue(undefined);
    renderWithProviders(
      <Picker
        sessionControl={{ values: { reasoning_effort: "medium" }, save }}
      />,
    );
    const { ui } = await openPicker();
    const high = await ui.findByRole("button", { name: "high" });
    expect(high).toHaveTextContent("agent.backend.defaultBadge");
    expect(high).toHaveAttribute("aria-pressed", "false");
    expect(ui.getByRole("button", { name: "medium" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    fireEvent.click(high);
    expect(save).toHaveBeenCalledWith({ reasoning_effort: null });
  });

  it.each([null, "sonnet"])(
    "lists the Claude recommendation once and restores the inherited choice (agent model %s)",
    async (agentModel) => {
      const recommended = {
        ...models[1],
        id: "default",
        name: "Default (recommended)",
        alias_for: "opus",
      };
      const opus = { ...models[0], id: "opus", name: "Opus 5.5" };
      const sonnet = { ...models[0], id: "sonnet", name: "Sonnet" };
      vi.mocked(harnessApi.listModels).mockResolvedValue({
        models: [recommended, opus, sonnet],
      });
      mockUseAgentStore.mockReturnValue({
        selectedAgent: "a",
        agents: [
          {
            id: "a",
            backend: "qwenpaw",
            backend_model_defaults: { "claude-agent": { model: agentModel } },
          },
        ],
      });
      const save = vi.fn();
      function Chat() {
        const [values, setValues] = useState<HarnessPreferences>({
          model: "default",
        });
        return (
          <Picker
            backendId="claude-agent"
            sessionControl={{
              values,
              save: async (change) => {
                save(change);
                setValues(change);
              },
            }}
          />
        );
      }
      renderWithProviders(<Chat />);
      const inheritedName = agentModel ? sonnet.name : opus.name;
      const { ui: dialog } = await openPicker();
      const list = within(dialog.getByRole("group", { name: "agent.model" }));
      const option = (name: string) => list.getByRole("button", { name });
      expect(list.getAllByRole("button")).toHaveLength(2);
      expect(list.queryByText(recommended.name)).not.toBeInTheDocument();
      expect(option(opus.name)).toHaveAccessibleDescription(
        "agent.backend.defaultBadge",
      );
      expect(option(opus.name)).toHaveAttribute("aria-pressed", "true");
      fireEvent.click(option(sonnet.name));
      await waitFor(() =>
        expect(option(opus.name)).toHaveAttribute("aria-disabled", "false"),
      );
      fireEvent.click(option(opus.name));
      expect(save).toHaveBeenLastCalledWith({ model: "opus" });
      await waitFor(() =>
        expect(option(opus.name)).toHaveAttribute("aria-pressed", "true"),
      );
      const reset = dialog.getByRole("button", {
        name: new RegExp(
          (agentModel
            ? "agent.backend.modelDefault"
            : "thinkingControl.resetModel") + " · ",
        ),
      });
      await waitFor(() => expect(reset).toBeEnabled());
      fireEvent.click(reset);
      expect(save).toHaveBeenLastCalledWith({ model: null });
      await waitFor(() =>
        expect(option(inheritedName)).toHaveAttribute("aria-pressed", "true"),
      );
      expect(reset).not.toBeInTheDocument();
    },
  );
  it("restores the Claude alias label and explicit effort without starting the CLI on reload", async () => {
    const settings = {
      backendId: "claude-agent",
      sessionControl: {
        values: { model: "opus", reasoning_effort: "high" },
        save: vi.fn(),
      },
    };
    vi.mocked(harnessApi.listModels).mockResolvedValue({
      models: [
        { ...models[1], id: "opus", alias_for: "opus-5-5" },
        { ...models[1], id: "opus-5-5", name: "Opus 5.5" },
      ],
    });
    const first = renderWithProviders(<Picker {...settings} />);
    const { trigger: button } = await openPicker();
    await waitFor(() => expect(button).toHaveTextContent("Opus 5.5 High"));
    first.unmount();
    sessionStorage.clear(); // A second tab has a separate session store.
    renderWithProviders(<Picker {...settings} />);
    expect(screen.getByRole("button", { expanded: false })).toHaveTextContent(
      "Opus 5.5 High",
    );
    expect(harnessApi.listModels).toHaveBeenCalledTimes(1);
  });

  it("shows the Codex mark and compact model and effort, keeping the catalog name in the picker", async () => {
    const model = {
      ...models[1],
      id: "gpt-6.2-astra",
      name: "GPT-6.2-Astra",
      reasoning_efforts: ["xhigh"],
    };
    vi.mocked(harnessApi.listModels).mockResolvedValue({ models: [model] });
    renderWithProviders(
      <Picker
        backendLabel="Codex"
        backendChoices={<span>Codex</span>}
        sessionControl={{
          values: { reasoning_effort: "xhigh" },
          save: vi.fn(),
        }}
      />,
    );
    const { trigger, ui } = await openPicker();
    await waitFor(() =>
      expect(trigger).toHaveTextContent(/^6\.2 Astra Extra High$/),
    );
    const full = "GPT-6.2-Astra · Extra High";
    expect(trigger).toHaveAccessibleDescription(full);
    expect(trigger).toHaveAttribute("title", full);
    await waitFor(() =>
      expect(ui.getByRole("button", { name: model.name })).toBeVisible(),
    );
  });

  it("keeps the same open dialog, trigger and focused backend choice during a round trip", async () => {
    vi.spyOn(sessionThinkingApi, "get").mockResolvedValue({
      model: "qwen",
      model_name: "Qwen",
      model_key: "host:qwen",
      control: { kind: "unsupported", efforts: [], supports_off: false },
      value: { level: "inherit" },
      effective: { level: "inherit" },
      source: "model",
      reason: null,
    });
    let finishCodex!: (value: { models: typeof models }) => void;
    vi.mocked(harnessApi.listModels).mockImplementation((id) =>
      id === "codex"
        ? new Promise((resolve) => {
            finishCodex = resolve;
          })
        : Promise.resolve({ models: [{ ...models[1], name: "Claude model" }] }),
    );
    const names = ["qwenpaw", "codex", "claude-agent"];
    const catalog = names.map((id) => harness(id));
    function ComposerPicker() {
      const [backend, setSelected] = useState(names[0]);
      return (
        <Picker
          backendLabel={backend}
          backendId={backend}
          sessionControl={{ values: {}, save: vi.fn() }}
          {...(backend === "qwenpaw" && { externalBackend: undefined })}
          backendChoices={
            <Choices
              catalog={catalog}
              selected={backend}
              onSelect={setSelected}
            />
          }
        />
      );
    }
    renderWithProviders(
      <>
        <div className="sender">
          <textarea aria-label="composer" />
        </div>
        <ComposerPicker />
      </>,
    );
    const anchor = screen.getByRole("button", { expanded: false })
      .parentElement!;
    const bounds = vi
      .spyOn(anchor, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(240, 700, 170, 32));
    const { trigger, dialog, ui } = await openPicker();
    await waitFor(() => expect(trigger).toHaveTextContent(/^Qwen$/));
    await waitFor(() => expect(dialog).toBeVisible());
    const overlay = dialog.closest(".ant-popover");
    expect(overlay).toHaveStyle({ left: "240px" });
    const rail = within(ui.getByRole("group", { name: "Harness" }));
    const item = (id: string) => rail.getByRole("button", { name: id });
    expect(
      rail.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(names);
    item("qwenpaw").focus();
    fireEvent.keyDown(item("qwenpaw"), { key: "ArrowDown" });
    expect(item("codex")).toHaveFocus();
    expect(item("qwenpaw")).toHaveAttribute("aria-pressed", "true");
    for (const id of ["codex", "claude-agent", "qwenpaw"]) {
      // The Loop control disappears to the left of the trigger on external Harnesses.
      bounds.mockReturnValue(
        new DOMRect(id === "qwenpaw" ? 240 : 144, 700, 114, 32),
      );
      const button = item(id);
      button.focus();
      fireEvent.click(button);
      for (const control of [trigger, button]) {
        const icon = control.querySelector(`[data-harness-icon="${id}"]`);
        expect(icon).toBeInTheDocument();
        if (id === "claude-agent")
          expect(icon).toHaveAttribute("data-icon", "claude");
      }
      expect(trigger).not.toHaveTextContent(id + " · ");
      expect(trigger).toHaveAttribute("aria-expanded", "true");
      expect(screen.getByRole("dialog")).toBe(dialog);
      expect(overlay).toHaveStyle({ left: "240px" });
      expect(item(id)).toBe(button);
      expect(button).toHaveFocus();
      expect(button).toHaveAttribute("aria-pressed", "true");
      expect(ui.queryByText("harnessSettings.nextTurn")).toBeNull();
      if (id === "claude-agent") {
        await waitFor(() => expect(trigger).toHaveTextContent("Claude model"));
        // A slow answer for the previous Harness must not replace it.
        await act(async () => finishCodex({ models }));
        expect(trigger).toHaveTextContent("Claude model");
      } else if (id === "qwenpaw") {
        expect(trigger).toHaveTextContent(/^Qwen$/);
        expect(ui.queryByRole("searchbox")).toBeNull();
      }
    }
    fireEvent.click(item("claude-agent"));
    expect(ui.getByRole("button", { name: "Claude model" })).toBeVisible();
    fireEvent.click(item("codex"));
    expect(await ui.findByRole("button", { name: "GPT Codex" })).toBeVisible();
    expect(harnessApi.listModels).toHaveBeenCalledTimes(2);
    fireEvent.click(item("qwenpaw"));
    bounds.mockReturnValue(new DOMRect(150, 700, 170, 32));
    fireEvent(window, new Event("resize"));
    expect(overlay).toHaveStyle({ left: "150px" });
    fireEvent.keyDown(item("qwenpaw"), { key: "Escape" });
    await waitFor(() =>
      expect(trigger).toHaveAttribute("aria-expanded", "false"),
    );
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    await waitFor(() => expect(screen.getByRole("dialog")).toBeVisible());
    vi.mocked(harnessApi.listModels).mockResolvedValueOnce({
      models: [{ ...models[1], name: "Updated catalog" }],
    });
    fireEvent.click(await screen.findByRole("button", { name: "codex" }));
    expect(screen.getByRole("button", { name: "GPT Codex" })).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Updated catalog" }),
    ).toBeVisible();
    fireEvent.click(await screen.findByRole("button", { name: "common.done" }));
    expect(screen.getByRole("textbox", { name: "composer" })).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });
});

it("offers each saved instance separately and keeps its manager out of chat selection", () => {
  const select = vi.fn();
  const configure = vi.fn();
  const row = {
    status: "available" as const,
    plugin_id: "acp-plugin",
    capabilities: { session_handoff: true },
    config_fields: [],
  };
  renderWithProviders(
    <SessionBackendChoices
      catalog={[
        { ...row, id: "acp", label: "ACP", settings_only: true },
        { ...row, id: "acp-a", label: "OpenCode", instance_of: "acp" },
        { ...row, id: "acp-b", label: "Gemini", instance_of: "acp" },
      ]}
      selected="acp-a"
      disabled={false}
      saving={false}
      onConfigure={configure}
      onSelect={select}
    />,
  );
  const choices = within(screen.getByRole("group", { name: "Harness" }));
  expect(choices.queryByRole("button", { name: "ACP" })).toBeNull();
  expect(choices.getByRole("button", { name: "OpenCode" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  fireEvent.click(choices.getByRole("button", { name: "Gemini" }));
  expect(select).toHaveBeenCalledWith("acp-b");
  fireEvent.click(screen.getByRole("button", { name: /manageInstances/ }));
  expect(configure).toHaveBeenCalledWith("acp");
});
