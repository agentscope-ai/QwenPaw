import { describe, expect, it, vi, beforeEach } from "vitest";
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { useState } from "react";
import { sessionThinkingApi } from "@/features/thinking/sessionThinkingApi";
import { SessionBackendChoices } from "./SessionBackendChoices";
import { agentsApi } from "@/api/modules/agents";
import { harnessApi } from "@/api/modules/harness";
import { renderWithProviders } from "@/test/common_setup";
import type { BackendModelSettings } from "./BackendModelSelector";
import type { HarnessPreferences } from "@/features/session-settings/sessionBackend";
import { SessionModelPicker } from "../ModelSelector/SessionModelPicker";

function BackendModelSelector(settings: BackendModelSettings) {
  return (
    <SessionModelPicker
      agentId="codex-agent"
      sessionId="s"
      externalBackend={{
        ...settings,
        capabilities: { model_selection: true, ...settings.capabilities },
      }}
    />
  );
}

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

describe("BackendModelSelector", () => {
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

  it("opens on demand after setup and offers to reconnect an unsigned-in Harness", async () => {
    vi.mocked(harnessApi.status).mockResolvedValue({
      installed: true,
      authenticated: false,
      requires_authentication: true,
    });
    const choose = vi.fn();
    const configure = vi.fn();
    renderWithProviders(
      <SessionModelPicker
        agentId="codex-agent"
        sessionId="s"
        externalBackend={{
          backendId: "codex",
          capabilities: { model_selection: true },
        }}
        backendChoices={
          <SessionBackendChoices
            catalog={[
              {
                id: "codex",
                label: "Codex",
                plugin_id: "codex-plugin",
                config_fields: [],
                status: "available",
                capabilities: { session_handoff: true },
              },
            ]}
            selected="codex"
            agentDefault="qwenpaw"
            disabled={false}
            saving={false}
            setupHarness="codex"
            onSelect={choose}
            onConfigure={configure}
          />
        }
      />,
    );
    const trigger = screen.getByRole("button", {
      name: "harnessSettings.chooseForChat",
    });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(trigger);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName("harnessSettings.chooseHarnessAndModel");
    await waitFor(() =>
      expect(within(dialog).getByText("harnessSettings.switchScope")).toBeVisible(),
    );
    const reconnect = await within(dialog).findByRole("button", {
      name: "harnessSettings.continueSetup",
    });
    const choice = within(dialog).getByRole("button", { name: "Codex" });
    expect(choice).toHaveAttribute("aria-disabled", "true");
    expect(choice).not.toHaveFocus();
    fireEvent.click(choice);
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(reconnect);
    expect(configure).toHaveBeenCalledWith("codex");
  });

  it.each([null, "codex-mini"])(
    "opens legacy model settings without modifying the agent (%s)",
    async (saved) => {
      setupAgent(saved);
      renderWithProviders(
        <BackendModelSelector
          backendId="codex"
          capabilities={{ reasoning_effort: true }}
        />,
      );
      const trigger = await screen.findByRole("button", { expanded: false });
      expect(harnessApi.listModels).not.toHaveBeenCalled();
      fireEvent.click(trigger);
      const dialog = await screen.findByRole("dialog");
      expect(
        within(dialog).getByRole("link", {
          name: "agent.backend.manageAgentModel",
        }),
      ).toHaveAttribute("href", "/agents");
      expect(within(dialog).queryByRole("combobox")).toBeNull();
      expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
      expect(mockUpdateAgent).not.toHaveBeenCalled();
    },
  );
  it.each(["low", "high"])(
    "keeps %s on a model switch only when supported",
    async (level) => {
      const save = vi.fn().mockResolvedValue(undefined);
      renderWithProviders(
        <BackendModelSelector
          backendId="codex"
          capabilities={{ reasoning_effort: true }}
          sessionControl={{
            values: { model: "gpt-codex", reasoning_effort: level },
            save,
          }}
        />,
      );
      fireEvent.click(await screen.findByRole("button", { expanded: false }));
      const dialog = await screen.findByRole("dialog");
      fireEvent.click(
        await within(dialog).findByRole("button", { name: "Codex Mini" }),
      );
      expect(save).toHaveBeenCalledWith(
        level === "low"
          ? { model: "codex-mini" }
          : { model: "codex-mini", reasoning_effort: null },
      );
    },
  );

  it("saves effort alone while using the backend's default model", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    renderWithProviders(
      <BackendModelSelector
        backendId="codex"
        capabilities={{ reasoning_effort: true }}
        sessionControl={{ values: {}, save }}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { expanded: false }));
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByRole("button", { name: "GPT Codex" }),
    ).toHaveAttribute("aria-pressed", "true");
    const options = within(dialog).getByRole("group", {
      name: "agent.backend.reasoningEffort",
    });
    const defaultLevel = within(options).getByRole("button", {
      name: "medium",
    });
    const follow = within(options).getByRole("button", {
      name: "harnessSettings.followEffort",
    });
    expect(follow).toHaveAttribute("aria-pressed", "true");
    expect(defaultLevel).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(within(options).getByRole("button", { name: "high" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith({ reasoning_effort: "high" }),
    );
    await waitFor(() =>
      expect(defaultLevel).toHaveAttribute("aria-disabled", "false"),
    );
    fireEvent.click(defaultLevel);
    expect(save).toHaveBeenLastCalledWith({ reasoning_effort: "medium" });
    await waitFor(() =>
      expect(follow).toHaveAttribute("aria-disabled", "false"),
    );
    fireEvent.click(follow);
    expect(save).toHaveBeenLastCalledWith({ reasoning_effort: null });
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
  });
  it("keeps CLI effort inherited when the model catalog has no recommendation", async () => {
    const rows = models.map((item) => ({
      ...item,
      default_reasoning_effort: null,
    }));
    vi.mocked(harnessApi.listModels).mockImplementation(async (_, __, id) => ({
      models: id === "codex-mini" ? models : rows,
    }));
    const save = vi.fn().mockResolvedValue(undefined);
    renderWithProviders(
      <BackendModelSelector
        backendId="codex"
        capabilities={{ reasoning_effort: true }}
        sessionControl={{ values: { model: "codex-mini" }, save }}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { expanded: false }));
    const effort = within(await screen.findByRole("dialog")).getByRole(
      "group",
      { name: "agent.backend.reasoningEffort" },
    );
    const low = within(effort).getByRole("button", { name: "low" });
    expect(low).toHaveAttribute("aria-pressed", "false");
    expect(harnessApi.listModels).toHaveBeenCalledTimes(1);
    expect(save).not.toHaveBeenCalled();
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
          <BackendModelSelector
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
      fireEvent.click(await screen.findByRole("button", { expanded: false }));
      const dialog = within(await screen.findByRole("dialog"));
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
      capabilities: { reasoning_effort: true },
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
    const first = renderWithProviders(<BackendModelSelector {...settings} />);
    const button = screen.getByRole("button", { expanded: false });
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveTextContent("Opus 5.5 High"));
    first.unmount();
    sessionStorage.clear(); // A second tab has a separate session store.
    renderWithProviders(<BackendModelSelector {...settings} />);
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
      default_reasoning_effort: "xhigh",
    };
    vi.mocked(harnessApi.listModels).mockResolvedValue({ models: [model] });
    renderWithProviders(
      <SessionModelPicker
        agentId="codex-agent"
        sessionId="draft"
        backendLabel="Codex"
        backendChoices={<span>Codex</span>}
        externalBackend={{
          backendId: "codex",
          capabilities: { model_selection: true, reasoning_effort: true },
          sessionControl: {
            values: { reasoning_effort: "xhigh" },
            save: vi.fn(),
          },
        }}
      />,
    );
    const trigger = screen.getByRole("button", {
      name: "harnessSettings.chooseForChat",
    });
    expect(harnessApi.listModels).not.toHaveBeenCalled();
    fireEvent.click(trigger);
    await waitFor(() =>
      expect(trigger).toHaveTextContent(/^Codex · 6\.2 Astra Extra High$/),
    );
    expect(trigger).toHaveAccessibleDescription(
      "Codex · GPT-6.2-Astra · Extra High",
    );
    expect(trigger).toHaveAttribute(
      "title",
      "Codex · GPT-6.2-Astra · Extra High",
    );
    const dialog = await screen.findByRole("dialog");
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: model.name }),
      ).toBeVisible(),
    );
  });
  it("keeps the same open dialog, trigger and focused backend choice during a round trip", async () => {
    const native = vi.spyOn(sessionThinkingApi, "get").mockResolvedValue({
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
    const catalog = names.map((id) => ({
      id,
      label: id,
      plugin_id: null,
      config_fields: [],
      status: "available" as const,
      capabilities: { session_handoff: true },
    }));
    function ComposerPicker() {
      const [selected, setSelected] = useState<string | null>(null);
      const backend = selected ?? names[0];
      return (
        <SessionModelPicker
          agentId="codex-agent"
          sessionId="draft"
          backendChoices={
            <SessionBackendChoices
              catalog={catalog}
              selected={selected}
              agentDefault="qwenpaw"
              disabled={false}
              saving={false}
              handoffNotice={backend === "codex" ? "Pending handoff to Codex" : undefined}
              onSelect={setSelected}
            />
          }
          backendLabel={backend}
          externalBackend={
            backend === "qwenpaw"
              ? undefined
              : {
                  backendId: backend,
                  capabilities: { model_selection: true },
                  sessionControl: { values: {}, save: vi.fn() },
                }
          }
        />
      );
    }
    try {
      renderWithProviders(
        <>
          <div className="sender">
            <textarea aria-label="composer" />
          </div>
          <ComposerPicker />
        </>,
      );
      const trigger = screen.getByRole("button", {
        name: "harnessSettings.chooseForChat",
      });
      await waitFor(() => expect(trigger).toHaveTextContent("qwenpaw · Qwen"));
      fireEvent.click(trigger);
      const dialog = await screen.findByRole("dialog");
      await waitFor(() => expect(dialog).toBeVisible());
      const rail = within(dialog).getByRole("group", { name: "Harness" });
      const item = (id: string) =>
        within(rail).getByRole("button", { name: id });
      expect(
        within(rail)
          .getAllByRole("button")
          .map((button) => button.textContent),
      ).toEqual(names);
      expect(item("qwenpaw")).toHaveAttribute("aria-pressed", "true");
      expect(
        within(dialog).queryByText(/followAgent|followingAgent/),
      ).toBeNull();
      item("qwenpaw").focus();
      fireEvent.keyDown(item("qwenpaw"), { key: "ArrowDown" });
      expect(item("codex")).toHaveFocus();
      expect(item("qwenpaw")).toHaveAttribute("aria-pressed", "true");
      expect(
        within(dialog).queryByRole("button", {
          name: "harnessSettings.restore",
        }),
      ).toBeNull();
      for (const id of ["codex", "claude-agent", "qwenpaw"]) {
        const button = item(id);
        button.focus();
        fireEvent.click(button);
        for (const control of [trigger, button]) {
          const icon = control.querySelector(`[data-harness-icon="${id}"]`);
          expect(icon).toBeInTheDocument();
          if (id === "claude-agent") {
            expect(icon).toHaveAttribute("data-icon", "claude");
          }
        }
        if (id !== "qwenpaw") expect(trigger).toHaveTextContent(id);
        expect(screen.getByRole("dialog")).toBe(dialog);
        expect(item(id)).toBe(button);
        const handoff = within(dialog).queryByText("Pending handoff to Codex");
        if (id === "codex") expect(handoff).toBeVisible();
        else expect(handoff).toBeNull();
        expect(item(id)).toHaveFocus();
        expect(button).toHaveAttribute("aria-pressed", "true");
        expect(trigger).toHaveAttribute("aria-expanded", "true");
        if (id === "claude-agent") {
          await waitFor(() =>
            expect(trigger).toHaveTextContent("Claude model"),
          );
          await act(async () => finishCodex({ models }));
          expect(trigger).toHaveTextContent("Claude model");
        }
      }
      await waitFor(() => expect(trigger).toHaveTextContent("Qwen"));
      fireEvent.click(item("claude-agent"));
      fireEvent.click(
        within(dialog).getByRole("button", { name: "harnessSettings.restore" }),
      );
      expect(item("qwenpaw")).toHaveAttribute("aria-pressed", "true");
      fireEvent.keyDown(item("qwenpaw"), { key: "Escape" });
      await waitFor(() =>
        expect(trigger).toHaveAttribute("aria-expanded", "false"),
      );
      expect(trigger).toHaveFocus();
      fireEvent.click(trigger);
      fireEvent.click(
        await screen.findByRole("button", { name: "common.done" }),
      );
      expect(screen.getByRole("textbox", { name: "composer" })).toHaveFocus();
      expect(trigger).toHaveAttribute("aria-expanded", "false");
      expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    } finally {
      native.mockRestore();
    }
  });
});
