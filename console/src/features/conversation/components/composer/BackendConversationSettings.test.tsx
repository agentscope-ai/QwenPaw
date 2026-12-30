import { ConfigProvider } from "antd";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import { useEffect } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import { BackendConversationSettings } from "./BackendConversationSettings";
import { agentsApi } from "../../../../api/modules/agents";
import { harnessApi } from "../../../../api/modules/harness";
import { useAgentStore } from "../../../../stores/agentStore";
import type { AgentSummary } from "../../../../api/types/agents";
import { conversationActivity } from "../../../conversation-host/activityGate";
vi.mock("../../../../api/modules/agents", () => ({
  agentsApi: { updateBackendSettings: vi.fn(), getAgent: vi.fn() },
}));
vi.mock("../../../../api/modules/harness", () => ({
  harnessApi: { listModels: vi.fn() },
}));
vi.mock("../../../../pages/Chat/components/BackendApprovalToggle", () => ({
  default: function MockApprovalToggle({
    onChange,
  }: {
    onChange(value: Record<string, unknown>): void;
  }) {
    useEffect(() => onChange({ policy: "ask" }), [onChange]);
    return null;
  },
}));
const models = [
  {
    id: "one",
    name: "One",
    description: "",
    is_default: true,
    reasoning_efforts: ["low"],
    default_reasoning_effort: "low",
  },
  {
    id: "two",
    name: "Two",
    description: "",
    is_default: false,
    reasoning_efforts: ["high"],
    default_reasoning_effort: "high",
  },
];
const props = {
  agentId: "B",
  backendId: "codex",
  settingsId: "draft",
  preparing: false,
  capabilities: { model_selection: true, reasoning_effort: true },
  onBusy: vi.fn(),
  onControls: vi.fn(),
};
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(agentsApi.updateBackendSettings).mockReset();
  vi.mocked(agentsApi.getAgent).mockReset();
  useAgentStore.setState({
    selectedAgent: "A",
    agents: [
      { id: "A", backend: "codex", backend_model: "one" },
      { id: "B", backend: "codex", backend_model: "one" },
    ] as AgentSummary[],
  });
  vi.mocked(harnessApi.listModels).mockResolvedValue({ models });
});
async function openModels() {
  const trigger = await screen.findByRole("button", { name: "One" });
  await waitFor(() => expect(trigger).toBeEnabled());
  expect(screen.queryByRole("combobox")).toBeNull();
  fireEvent.click(trigger);
  expect(screen.getByRole("dialog")).toHaveTextContent(
    i18n.t("chat.backendAgentSettingsHint"),
  );
}

it("distinguishes backend models with the same display name without changing their IDs", async () => {
  vi.mocked(harnessApi.listModels).mockResolvedValueOnce({
    models: models.map((item) => ({ ...item, name: "Model" })),
  });
  vi.mocked(agentsApi.updateBackendSettings).mockResolvedValueOnce({
    id: "B",
    name: "B",
    backend: "codex",
    backend_settings: { model: "two", reasoning_effort: "high" },
  });
  render(<BackendConversationSettings {...props} />);
  fireEvent.click(await screen.findByRole("button", { name: "Model · one" }));
  const model = screen.getAllByRole("combobox")[0];
  expect(model).toHaveDisplayValue("Model · one");
  fireEvent.change(model, { target: { value: "two" } });
  await waitFor(() => expect(model).toHaveDisplayValue("Model · two"));
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledExactlyOnceWith("B", {
    model: "two",
    reasoning_effort: "high",
  });
  expect(screen.getByRole("button", { name: "Model · two" })).toBeVisible();
});

it("does not start a backend write after synchronous departure", async () => {
  const view = render(<BackendConversationSettings {...props} />);
  await openModels();
  const field = screen.getAllByRole("combobox")[0];
  const unsubscribe = conversationActivity.subscribe(() => {
    unsubscribe();
    view.unmount();
  });
  try {
    fireEvent.change(field, { target: { value: "two" } });
    await act(async () => {});
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    expect(conversationActivity.getAgentOperations("B")).toEqual([]);
  } finally {
    unsubscribe();
    view.unmount();
  }
});

it("saves to the explicit owner, holds cross-chat admission and releases a failed save", async () => {
  let reject!: (reason: Error) => void;
  vi.mocked(agentsApi.updateBackendSettings).mockImplementation(
    () =>
      new Promise((_resolve, rejectSave) => {
        reject = rejectSave;
      }),
  );
  render(<BackendConversationSettings {...props} />);
  await openModels();
  await screen.findByRole("option", { name: "Two" });
  screen.getAllByRole("combobox")[0].focus();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledWith("B", {
    model: "two",
    reasoning_effort: "high",
  });
  expect(
    conversationActivity.begin({ agentId: "B", chatId: "another" }, "submit"),
  ).toBeNull();
  await act(async () => reject(new Error("offline")));
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
  expect(
    screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
  ).toHaveFocus();
  expect(conversationActivity.getAgentOperations("B")).toEqual([]);
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "B")?.backend_model,
  ).toBe("one");
  expect(props.onBusy).toHaveBeenLastCalledWith(false);
});
it("checks the agent after a lost write response, without replaying the write or reloading the catalog", async () => {
  vi.mocked(agentsApi.updateBackendSettings).mockRejectedValueOnce(
    new Error('lost response - {"detail":{"message":"lost response"}}'),
  );
  vi.mocked(agentsApi.getAgent)
    .mockRejectedValueOnce(new Error("network down"))
    .mockResolvedValueOnce({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "two", reasoning_effort: "high" },
    });
  render(<BackendConversationSettings {...props} />);
  await openModels();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  await screen.findByText("lost response");
  // Changing effort also writes the model. The old selection may be stale.
  const [model, effort] = screen.getAllByRole("combobox");
  fireEvent.change(effort, { target: { value: "low" } });
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
  expect(model).toBeDisabled();
  expect(effort).toBeDisabled();
  const retry = () =>
    screen.getByRole("button", { name: i18n.t("chat.reloadSettings") });
  retry().focus();
  fireEvent.click(retry());
  await screen.findByText("network down");
  expect(retry()).toHaveFocus();
  expect(model).toBeDisabled();
  expect(effort).toBeDisabled();
  expect(agentsApi.getAgent).toHaveBeenCalledWith("B", expect.any(AbortSignal));
  fireEvent.click(retry());
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(model).toBeEnabled();
  expect(model).toHaveFocus();
  expect(effort).toBeEnabled();
  expect(model).toHaveValue("two");
  expect(effort).toHaveValue("high");
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "B"),
  ).toMatchObject({ backend_model: "two", backend_reasoning_effort: "high" });
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
  expect(harnessApi.listModels).toHaveBeenCalledOnce();
});

it("does not overwrite a newer agent model with an older verification", async () => {
  let finish!: (agent: Awaited<ReturnType<typeof agentsApi.getAgent>>) => void;
  vi.mocked(agentsApi.updateBackendSettings).mockRejectedValueOnce(
    new Error("lost"),
  );
  vi.mocked(agentsApi.getAgent).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <BackendConversationSettings {...props} />
    </ConfigProvider>,
  );
  await openModels();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: i18n.t("chat.reloadSettings") }),
  );
  await waitFor(() => expect(agentsApi.getAgent).toHaveBeenCalledOnce());
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape", keyCode: 27 });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  act(() =>
    useAgentStore.getState().updateAgent("B", { backend_model: "newer" }),
  );
  await act(async () =>
    finish({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "two" },
    }),
  );
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "B")?.backend_model,
  ).toBe("newer");
  expect(screen.getByRole("alert")).toBeVisible();
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
});
it("ignores a late verification after the backend settings owner unmounts", async () => {
  let finish!: (agent: Awaited<ReturnType<typeof agentsApi.getAgent>>) => void;
  vi.mocked(agentsApi.updateBackendSettings).mockRejectedValueOnce(
    new Error("timeout"),
  );
  vi.mocked(agentsApi.getAgent).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const view = render(<BackendConversationSettings {...props} />);
  await openModels();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: i18n.t("chat.reloadSettings") }),
  );
  await waitFor(() => expect(agentsApi.getAgent).toHaveBeenCalledOnce());
  const signal = vi.mocked(agentsApi.getAgent).mock.calls[0][1];
  view.unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () =>
    finish({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "two" },
    }),
  );
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "B")?.backend_model,
  ).toBe("one");
});
it("resets explicit nullable fields and does not auto-select again", async () => {
  vi.mocked(agentsApi.updateBackendSettings).mockResolvedValue({
    id: "B",
    name: "B",
    backend: "codex",
    backend_settings: {},
  });
  const view = render(<BackendConversationSettings {...props} key="first" />);
  await openModels();
  await screen.findByRole("option", { name: "Two" });
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "" },
  });
  await waitFor(() => expect(props.onBusy).toHaveBeenLastCalledWith(false));
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="second" />),
  );
  expect(harnessApi.listModels).toHaveBeenCalledTimes(2);
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledExactlyOnceWith("B", {
    model: null,
    reasoning_effort: null,
  });
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "A")?.backend_model,
  ).toBe("one");
});
it("keeps a late clear in the next chat and still accepts an explicit model choice", async () => {
  let finish!: (
    profile: Awaited<ReturnType<typeof agentsApi.updateBackendSettings>>,
  ) => void;
  vi.mocked(agentsApi.updateBackendSettings)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "two", reasoning_effort: "high" },
    });
  const view = render(<BackendConversationSettings {...props} key="first" />);
  await openModels();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "" },
  });
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="second" />),
  );
  expect(screen.getByRole("button", { name: "One" })).toBeDisabled();
  await act(async () =>
    finish({ id: "B", name: "B", backend: "codex", backend_settings: {} }),
  );
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="third" />),
  );
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("agent.backend.modelDefault") }),
  );
  const model = screen.getAllByRole("combobox")[0];
  expect(model).toHaveValue("");
  fireEvent.change(model, { target: { value: "two" } });
  await waitFor(() => expect(model).toHaveValue("two"));
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledTimes(2);
  expect(agentsApi.updateBackendSettings).toHaveBeenLastCalledWith("B", {
    model: "two",
    reasoning_effort: "high",
  });
});
it("keeps a late save owned by its agent after unmount and hides unsupported controls", async () => {
  let resolve!: (
    value: Awaited<ReturnType<typeof agentsApi.updateBackendSettings>>,
  ) => void;
  vi.mocked(agentsApi.updateBackendSettings).mockImplementation(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  const view = render(<BackendConversationSettings {...props} />);
  await openModels();
  await screen.findByRole("option", { name: "Two" });
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  view.unmount();
  render(
    <BackendConversationSettings
      {...props}
      agentId="A"
      capabilities={{ model_selection: false }}
    />,
  );
  expect(screen.queryByRole("combobox")).toBeNull();
  await act(async () =>
    resolve({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "two", reasoning_effort: "high" },
    }),
  );
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "B")?.backend_model,
  ).toBe("two");
  expect(
    useAgentStore.getState().agents.find((a) => a.id === "A")?.backend_model,
  ).toBe("one");
  expect(conversationActivity.getAgentOperations("B")).toEqual([]);
});

it.each(["preparing", "submit", "freeze"])(
  "defers unsent catalog initialization while blocked by %s",
  async (reason) => {
    useAgentStore.getState().updateAgent("B", { backend_model: null });
    vi.mocked(agentsApi.updateBackendSettings).mockResolvedValue({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "one", reasoning_effort: "low" },
    });
    const scope = { agentId: "B", chatId: "another" };
    const hold =
      reason === "submit"
        ? conversationActivity.begin(scope, "submit")
        : reason === "freeze"
        ? conversationActivity.tryFreeze(scope)
        : null;
    const view = render(
      <BackendConversationSettings
        {...props}
        preparing={reason === "preparing"}
      />,
    );
    try {
      await act(async () => {});
      expect(harnessApi.listModels).toHaveBeenCalledOnce();
      expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
      act(() => hold?.release());
      view.rerender(<BackendConversationSettings {...props} />);
      await act(async () => {});
      expect(agentsApi.updateBackendSettings).toHaveBeenCalledExactlyOnceWith(
        "B",
        { model: "one", reasoning_effort: "low" },
      );
      expect(conversationActivity.getAgentOperations("B")).toEqual([]);
    } finally {
      view.unmount();
      hold?.release();
    }
  },
);

it.each(["unmount", "configured"])(
  "drops deferred initialization after %s",
  async (reason) => {
    useAgentStore.getState().updateAgent("B", { backend_model: null });
    const hold = conversationActivity.begin(
      { agentId: "B", chatId: "another" },
      "submit",
    )!;
    const view = render(<BackendConversationSettings {...props} />);
    try {
      await act(async () => {});
      expect(harnessApi.listModels).toHaveBeenCalledOnce();
      if (reason === "unmount") view.unmount();
      else
        act(() => {
          useAgentStore.getState().updateAgent("B", { backend_model: "two" });
        });
      await act(async () => hold.release());
      expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      hold.release();
    }
  },
);

it.each([
  ["blank ID", { id: " " }],
  ["invalid label", { name: {} }],
  ["ambiguous default", { is_default: "false" }],
  ["invalid efforts", { reasoning_efforts: "high" }],
  ["invalid effort entry", { reasoning_efforts: [null] }],
  ["invalid default effort", { default_reasoning_effort: {} }],
] as const)(
  "rejects a malformed backend catalog (%s) before initialization and recovers on retry",
  async (_, invalid) => {
    useAgentStore.getState().updateAgent("B", { backend_model: null });
    vi.mocked(harnessApi.listModels).mockResolvedValueOnce({
      models: [
        models[0],
        { ...models[1], ...invalid } as unknown as (typeof models)[number],
      ],
    });
    vi.mocked(agentsApi.updateBackendSettings).mockResolvedValueOnce({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "one", reasoning_effort: "low" },
    });
    render(<BackendConversationSettings {...props} />);
    await act(async () => {});
    expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      i18n.t("modelSelector.partialLoadFailed"),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    await openModels();
    expect(harnessApi.listModels).toHaveBeenCalledTimes(2);
    expect(agentsApi.updateBackendSettings).toHaveBeenCalledExactlyOnceWith(
      "B",
      {
        model: "one",
        reasoning_effort: "low",
      },
    );
    expect(screen.queryByRole("alert")).toBeNull();
  },
);

it("initializes the catalog default once and omits unsupported reasoning settings", async () => {
  useAgentStore.getState().updateAgent("B", { backend_model: null });
  vi.mocked(agentsApi.updateBackendSettings).mockResolvedValue({
    id: "B",
    name: "B",
    backend: "codex",
    backend_settings: { model: "one" },
  });
  render(
    <BackendConversationSettings
      {...props}
      capabilities={{ model_selection: true, reasoning_effort: false }}
    />,
  );
  await waitFor(() =>
    expect(agentsApi.updateBackendSettings).toHaveBeenCalledExactlyOnceWith(
      "B",
      { model: "one" },
    ),
  );
  await openModels();
  expect(screen.getAllByRole("combobox")).toHaveLength(1);
  expect(props.onControls).toHaveBeenLastCalledWith({
    backend_controls: { policy: "ask" },
  });
});

it.each([{ models: null }, { models, message: {} }])(
  "keeps retry available for a hidden launcher with an invalid catalog envelope %#",
  async (invalid) => {
    vi.mocked(harnessApi.listModels).mockResolvedValueOnce(
      invalid as unknown as Awaited<ReturnType<typeof harnessApi.listModels>>,
    );
    const hidden = chatExtensions.renderComposerControl(
      "hidden-invalid-catalog",
      "model",
      null,
    );
    const rendered = render(<BackendConversationSettings {...props} />);
    try {
      const retry = await screen.findByRole("button", {
        name: i18n.t("chat.reloadSettings"),
      });
      expect(screen.getAllByRole("button")).toEqual([retry]);
      fireEvent.click(retry);
      await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
      expect(screen.queryByRole("button")).toBeNull();
      act(() => hidden.dispose());
      await openModels();
      expect(screen.getAllByRole("combobox")[0]).toHaveValue("one");
      expect(harnessApi.listModels).toHaveBeenCalledTimes(2);
      expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
    } finally {
      rendered.unmount();
      hidden.dispose();
    }
  },
);

it("initializes backend settings while model presentation is hidden", async () => {
  useAgentStore.getState().updateAgent("B", { backend_model: null });
  vi.mocked(agentsApi.updateBackendSettings).mockImplementation(
    async (id, settings) => ({
      id,
      name: id,
      backend: "codex",
      backend_settings: {
        model: settings.model ?? undefined,
        reasoning_effort: settings.reasoning_effort ?? undefined,
      },
    }),
  );
  const hidden = chatExtensions.renderComposerControl(
    "backend-model-test",
    "model",
    null,
  );
  const rendered = render(<BackendConversationSettings {...props} />);
  try {
    await waitFor(() =>
      expect(agentsApi.updateBackendSettings).toHaveBeenCalledWith("B", {
        model: "one",
        reasoning_effort: "low",
      }),
    );
    expect(props.onControls).toHaveBeenCalledWith({
      backend_controls: { policy: "ask" },
    });
    expect(screen.queryByRole("combobox")).toBeNull();
    act(() => hidden.dispose());
    expect(screen.getByRole("button", { name: "One" })).toBeEnabled();
    expect(harnessApi.listModels).toHaveBeenCalledOnce();
    act(() => {
      chatExtensions.renderComposerControl(
        "backend-model-test",
        "model",
        ({ activate }) => (
          <button onClick={() => void activate()}>Backend model</button>
        ),
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "Backend model" }));
    expect(screen.getByRole("dialog")).toHaveAttribute("aria-modal", "true");
    fireEvent.change(screen.getByRole("combobox", { name: /模型|model/i }), {
      target: { value: "two" },
    });
    await waitFor(() =>
      expect(agentsApi.updateBackendSettings).toHaveBeenLastCalledWith("B", {
        model: "two",
        reasoning_effort: "high",
      }),
    );
  } finally {
    rendered.unmount();
    chatExtensions.disposeAll("backend-model-test");
  }
});

it("retains an unavailable effort and updates only after a user choice", async () => {
  useAgentStore
    .getState()
    .updateAgent("B", { backend_reasoning_effort: "legacy" });
  vi.mocked(agentsApi.updateBackendSettings).mockImplementation(
    async (id, settings) => ({
      id,
      name: id,
      backend: "codex",
      backend_settings: {
        model: settings.model ?? undefined,
        reasoning_effort: settings.reasoning_effort ?? undefined,
      },
    }),
  );
  render(<BackendConversationSettings {...props} />);
  await openModels();
  const field = screen.getByRole("combobox", {
    name: i18n.t("agent.backend.reasoningEffort"),
  });
  expect(field).toHaveValue("legacy");
  expect(screen.getByRole("option", { name: "legacy" })).toBeDisabled();
  expect(agentsApi.updateBackendSettings).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "low" } });
  await waitFor(() => expect(field).toHaveValue("low"));
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledExactlyOnceWith("B", {
    model: "one",
    reasoning_effort: "low",
  });
});

it("keeps long catalog notices inside the dialog when the launcher returns", async () => {
  const message = "catalog-".repeat(50);
  vi.mocked(harnessApi.listModels).mockResolvedValueOnce({ models, message });
  const hidden = chatExtensions.renderComposerControl(
    "backend-notice",
    "model",
    null,
  );
  const view = render(<BackendConversationSettings {...props} />);
  try {
    await act(async () => {
      await vi.mocked(harnessApi.listModels).mock.results[0].value;
    });
    expect(screen.queryByText(message)).toBeNull();
    act(() => hidden.dispose());
    expect(screen.queryByText(message)).toBeNull();
    await openModels();
    expect(screen.getByRole("dialog")).toHaveTextContent(message);
    expect(harnessApi.listModels).toHaveBeenCalledTimes(1);
  } finally {
    hidden.dispose();
    view.unmount();
  }
});

it.each([
  ["agent", { id: "A", backend: "codex", backend_settings: { model: "two" } }],
  [
    "backend",
    { id: "B", backend: "other", backend_settings: { model: "two" } },
  ],
  [
    "ignored model",
    { id: "B", backend: "codex", backend_settings: { model: "one" } },
  ],
] as const)(
  "does not confirm a mismatched %s after PATCH",
  async (_, profile) => {
    vi.mocked(agentsApi.updateBackendSettings).mockResolvedValueOnce({
      ...profile,
      name: "Agent",
    });
    vi.mocked(agentsApi.getAgent).mockResolvedValueOnce({
      id: "B",
      name: "B",
      backend: "codex",
      backend_settings: { model: "one" },
    });
    render(<BackendConversationSettings {...props} />);
    await openModels();
    fireEvent.change(screen.getAllByRole("combobox")[0], {
      target: { value: "two" },
    });
    await waitFor(() => expect(props.onBusy).toHaveBeenLastCalledWith(false));
    expect(screen.getAllByRole("combobox")[0]).toHaveValue("one");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      i18n.t("chat.modelUnconfirmed"),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(agentsApi.getAgent).toHaveBeenCalledOnce();
    expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
  },
);

it("rejects malformed settings when clearing and verifying the model", async () => {
  const profile = { id: "B", name: "B", backend: "codex" };
  vi.mocked(agentsApi.updateBackendSettings).mockResolvedValueOnce({
    ...profile,
    backend_settings: JSON.parse("[]"),
  });
  const read = vi.mocked(agentsApi.getAgent);
  const malformed = ["[]", '{"model":42}', '{"reasoning_effort":false}'];
  for (const payload of malformed) {
    read.mockResolvedValueOnce({
      ...profile,
      backend_settings: JSON.parse(payload),
    });
  }
  read.mockResolvedValueOnce({ ...profile, backend_settings: {} });
  render(<BackendConversationSettings {...props} />);
  await openModels();
  const model = screen.getAllByRole("combobox")[0];
  fireEvent.change(model, { target: { value: "" } });
  await screen.findByRole("alert");
  for (let i = 0; i <= malformed.length; i++) {
    expect(model).toBeDisabled();
    expect(model).toHaveValue("one");
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
      );
    });
    expect(read).toHaveBeenCalledTimes(i + 1);
  }
  expect(model).toBeEnabled();
  expect(model).toHaveValue("");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
});

it("locks the new chat while saving and protects newer agent settings", async () => {
  let finish!: (
    profile: Awaited<ReturnType<typeof agentsApi.updateBackendSettings>>,
  ) => void;
  vi.mocked(agentsApi.updateBackendSettings).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const view = render(<BackendConversationSettings {...props} key="first" />);
  await openModels();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="second" />),
  );
  try {
    expect(screen.getByRole("button", { name: "One" })).toBeDisabled();
  } finally {
    act(() =>
      useAgentStore.getState().updateAgent("B", { backend_model: "newer" }),
    );
    await act(async () =>
      finish({
        id: "B",
        name: "B",
        backend: "codex",
        backend_settings: { model: "two", reasoning_effort: "high" },
      }),
    );
  }
  expect(screen.getByRole("button", { name: "newer" })).toBeEnabled();
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
});

it("offers read-only recovery in the next chat after a departed save fails", async () => {
  let reject!: (reason: Error) => void;
  vi.mocked(agentsApi.updateBackendSettings).mockReturnValueOnce(
    new Promise((_, fail) => {
      reject = fail;
    }),
  );
  vi.mocked(agentsApi.getAgent).mockResolvedValueOnce({
    id: "B",
    name: "B",
    backend: "codex",
    backend_settings: { model: "two", reasoning_effort: "high" },
  });
  const view = render(<BackendConversationSettings {...props} key="first" />);
  await openModels();
  fireEvent.change(screen.getAllByRole("combobox")[0], {
    target: { value: "two" },
  });
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="second" />),
  );
  act(() => useAgentStore.getState().updateAgent("B", { name: "renamed" }));
  await act(async () => reject(new Error("lost response")));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    i18n.t("chat.modelUnconfirmed"),
  );
  await openModels();
  for (const field of screen.getAllByRole("combobox"))
    expect(field).toBeDisabled();
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
  );
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(screen.getAllByRole("combobox")[0]).toHaveValue("two");
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape", keyCode: 27 });
  await screen.findByRole("button", { name: "Two" });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
  expect(agentsApi.getAgent).toHaveBeenCalledOnce();
});

it("does not replay an uncertain default on remount or after a verified empty model", async () => {
  useAgentStore.getState().updateAgent("B", { backend_model: null });
  vi.mocked(agentsApi.updateBackendSettings).mockRejectedValueOnce(
    new Error("offline"),
  );
  vi.mocked(agentsApi.getAgent).mockResolvedValueOnce({
    id: "B",
    name: "B",
    backend: "codex",
    backend_settings: {},
  });
  const view = render(<BackendConversationSettings {...props} key="first" />);
  await screen.findByRole("alert");
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="second" />),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: i18n.t("chat.reloadSettings") }),
  );
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  await act(async () =>
    view.rerender(<BackendConversationSettings {...props} key="third" />),
  );
  expect(harnessApi.listModels).toHaveBeenCalledTimes(3);
  expect(
    screen.getByRole("button", { name: i18n.t("agent.backend.modelDefault") }),
  ).toBeEnabled();
  expect(agentsApi.getAgent).toHaveBeenCalledOnce();
  expect(agentsApi.updateBackendSettings).toHaveBeenCalledOnce();
});
