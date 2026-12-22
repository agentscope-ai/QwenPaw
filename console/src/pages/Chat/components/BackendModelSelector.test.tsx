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
import type { BackendModelSettings } from "./BackendModelSelector";
import { SessionModelPicker } from "../ModelSelector/SessionModelPicker";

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
      selected={null}
      agentDefault="qwenpaw"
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

  it("allows a legacy Harness on a draft but not as a switch or a reset target", () => {
    const props = {
      catalog: [harness("old", {})],
      agentDefault: "old",
      selected: "qwenpaw",
      onSelect: vi.fn(),
    };
    const { rerender } = renderWithProviders(
      <Choices {...props} existingChat />,
    );
    const legacy = screen.getByRole("button", { name: /old/ });
    expect(legacy).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(legacy);
    fireEvent.click(screen.getByText("harnessSettings.restore"));
    expect(props.onSelect).not.toHaveBeenCalled();
    rerender(<Choices {...props} />);
    fireEvent.click(legacy);
    expect(props.onSelect).toHaveBeenCalledWith("old");
  });

  it("opens on demand after setup and offers to reconnect an unsigned-in Harness", async () => {
    vi.mocked(harnessApi.status).mockResolvedValue({
      installed: true,
      authenticated: false,
    });
    const choose = vi.fn();
    const configure = vi.fn();
    renderWithProviders(
      <Picker
        backendChoices={
          <Choices
            catalog={[
              harness("codex", { session_handoff: true, authentication: true }),
            ]}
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
    await waitFor(() =>
      expect(ui.getByText("harnessSettings.switchScope")).toBeVisible(),
    );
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

  it("opens legacy model settings without modifying the agent", async () => {
    setupAgent("codex-mini");
    renderWithProviders(<Picker />);
    const { ui } = await openPicker();
    expect(
      ui.getByRole("link", { name: "agent.backend.manageAgentModel" }),
    ).toHaveAttribute("href", "/agents");
    expect(ui.queryByRole("combobox")).toBeNull();
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    expect(mockUpdateAgent).not.toHaveBeenCalled();
  });

  it.each([
    ["low", { model: "codex-mini" }],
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

  it("saves effort alone and otherwise follows the CLI, not the catalog recommendation", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    renderWithProviders(<Picker sessionControl={{ values: {}, save }} />);
    const { trigger, ui } = await openPicker();
    expect(
      await ui.findByRole("button", { name: "GPT Codex" }),
    ).toHaveAttribute("aria-pressed", "true");
    const effort = (name: string) => ui.getByRole("button", { name });
    const follow = "harnessSettings.followEffort";
    expect(effort(follow)).toHaveAttribute("aria-pressed", "true");
    expect(effort("medium")).toHaveAttribute("aria-pressed", "false");
    expect(harnessApi.listModels).toHaveBeenCalledOnce();
    expect(trigger).not.toHaveTextContent(/medium/i);
    expect(save).not.toHaveBeenCalled();
    for (const [name, reasoning_effort] of [
      ["high", "high"],
      ["medium", "medium"],
      [follow, null],
    ] as const) {
      await waitFor(() =>
        expect(effort(name)).toHaveAttribute("aria-disabled", "false"),
      );
      fireEvent.click(effort(name));
      expect(save).toHaveBeenLastCalledWith({ reasoning_effort });
    }
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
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
      expect(trigger).toHaveTextContent(/^Codex · 6\.2 Astra Extra High$/),
    );
    const full = "Codex · GPT-6.2-Astra · Extra High";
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
      const [selected, setSelected] = useState<string | null>(null);
      const backend = selected ?? names[0];
      return (
        <Picker
          backendLabel={backend}
          backendId={backend}
          sessionControl={{ values: {}, save: vi.fn() }}
          {...(backend === "qwenpaw" && { externalBackend: undefined })}
          backendChoices={
            <Choices
              catalog={catalog}
              selected={selected}
              handoffNotice={
                backend === "codex" ? "Pending handoff to Codex" : undefined
              }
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
    const { trigger, dialog, ui } = await openPicker();
    await waitFor(() => expect(trigger).toHaveTextContent("qwenpaw · Qwen"));
    await waitFor(() => expect(dialog).toBeVisible());
    const rail = within(ui.getByRole("group", { name: "Harness" }));
    const item = (id: string) => rail.getByRole("button", { name: id });
    expect(
      rail.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(names);
    item("qwenpaw").focus();
    fireEvent.keyDown(item("qwenpaw"), { key: "ArrowDown" });
    expect(item("codex")).toHaveFocus();
    expect(item("qwenpaw")).toHaveAttribute("aria-pressed", "true");
    const restore = { name: "harnessSettings.restore" };
    expect(ui.queryByRole("button", restore)).toBeNull();
    for (const id of ["codex", "claude-agent", "qwenpaw"]) {
      const button = item(id);
      button.focus();
      fireEvent.click(button);
      for (const control of [trigger, button]) {
        const icon = control.querySelector(`[data-harness-icon="${id}"]`);
        expect(icon).toBeInTheDocument();
      }
      expect(trigger).toHaveTextContent(id);
      expect(trigger).toHaveAttribute("aria-expanded", "true");
      expect(screen.getByRole("dialog")).toBe(dialog);
      expect(item(id)).toBe(button);
      expect(button).toHaveFocus();
      expect(button).toHaveAttribute("aria-pressed", "true");
      expect(ui.queryAllByText("Pending handoff to Codex")).toHaveLength(
        id === "codex" ? 1 : 0,
      );
      if (id === "claude-agent") {
        await waitFor(() => expect(trigger).toHaveTextContent("Claude model"));
        // A slow answer for the previous Harness must not replace it.
        await act(async () => finishCodex({ models }));
        expect(trigger).toHaveTextContent("Claude model");
      }
    }
    fireEvent.click(item("claude-agent"));
    fireEvent.click(ui.getByRole("button", restore));
    expect(item("qwenpaw")).toHaveAttribute("aria-pressed", "true");
    fireEvent.keyDown(item("qwenpaw"), { key: "Escape" });
    await waitFor(() =>
      expect(trigger).toHaveAttribute("aria-expanded", "false"),
    );
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    fireEvent.click(await screen.findByRole("button", { name: "common.done" }));
    expect(screen.getByRole("textbox", { name: "composer" })).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });
});
