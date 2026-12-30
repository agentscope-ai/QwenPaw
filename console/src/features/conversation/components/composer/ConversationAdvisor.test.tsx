import { ConfigProvider } from "antd";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import { ConversationAdvisor } from "./ConversationAdvisor";
import { providerApi } from "../../../../api/modules/provider";
import { request } from "../../../../api/request";
import { conversationActivity } from "../../../conversation-host/activityGate";
vi.mock("../../../../api/request", () => ({ request: vi.fn() }));
vi.mock("../../../../api/modules/provider", () => ({
  providerApi: { listProviders: vi.fn() },
}));
const catalog = [
  {
    id: "p",
    name: "Provider",
    require_api_key: false,
    models: [{ id: "new", name: "New" }],
  },
] as Awaited<ReturnType<typeof providerApi.listProviders>>;
const state = (name: string) => ({
  agent_id: name,
  advisor_model: { provider_id: "p", model: name },
  worker_model: null,
  main_model: { provider_id: "p", model: name },
  subagent_model: null,
  advisor_model_override: null,
  worker_model_override: null,
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(request).mockReset();
  vi.mocked(providerApi.listProviders).mockResolvedValue(catalog);
});

async function openAdvisor() {
  const launcher = await screen.findByRole("button", { name: "p / A → p / A" });
  expect(screen.queryByRole("combobox")).toBeNull();
  fireEvent.click(launcher);
  expect(screen.getByRole("dialog")).toHaveTextContent(
    i18n.t("chat.advisorAgentScope"),
  );
  return screen.findAllByRole("combobox");
}

it("distinguishes Advisor models with the same display name and saves the exact slot", async () => {
  vi.mocked(providerApi.listProviders).mockResolvedValueOnce([
    {
      ...catalog[0],
      models: [
        { id: "local:8b", name: "Local" },
        { id: "local:32b", name: "Local" },
      ],
      extra_models: [{ id: "local:8b", name: "Local" }],
    } as (typeof catalog)[number],
  ]);
  const slot = { provider_id: "p", model: "local:32b" };
  vi.mocked(request)
    .mockResolvedValueOnce(state("A"))
    .mockResolvedValueOnce({
      ...state("A"),
      worker_model: slot,
      worker_model_override: slot,
    });
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  try {
    const [, worker] = await openAdvisor();
    expect(
      screen.getAllByRole("option", { name: "Provider / Local · p:local:8b" }),
    ).toHaveLength(2);
    fireEvent.change(worker, { target: { value: "p:local:32b" } });
    await waitFor(() =>
      expect(worker).toHaveDisplayValue("Provider / Local · p:local:32b"),
    );
    expect(request).toHaveBeenLastCalledWith(
      "/advisor-mode",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ worker_model: slot }),
      }),
    );
    expect(
      screen.getByRole("button", {
        name: "p / A → Provider / Local · p:local:32b",
      }),
    ).toHaveTextContent("p / A → p:local:32b");
  } finally {
    view.unmount();
  }
});

it("does not start an Advisor write after synchronous departure", async () => {
  vi.mocked(request).mockResolvedValue(state("A"));
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  const field = (await openAdvisor())[0];
  const unsubscribe = conversationActivity.subscribe(() => {
    unsubscribe();
    view.unmount();
  });
  try {
    fireEvent.change(field, { target: { value: "p:new" } });
    await act(async () => {});
    expect(request).toHaveBeenCalledOnce();
    expect(conversationActivity.getAgentOperations("A")).toEqual([]);
  } finally {
    unsubscribe();
    view.unmount();
  }
});

it("writes the explicit agent slot and holds agent-wide admission until the response settles", async () => {
  const save = deferred<unknown>();
  vi.mocked(request)
    .mockResolvedValueOnce(state("A"))
    .mockReturnValueOnce(save.promise);
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  try {
    const picks = await openAdvisor();
    fireEvent.change(picks[0], { target: { value: "p:new" } });
    expect(request).toHaveBeenLastCalledWith("/advisor-mode", {
      method: "POST",
      headers: { "X-Agent-Id": "A" },
      body: JSON.stringify({
        advisor_model: { provider_id: "p", model: "new" },
      }),
    });
    expect(
      conversationActivity.tryFreeze({ agentId: "A", chatId: "another" }),
    ).toBeNull();
    expect(
      conversationActivity.begin({ agentId: "A", chatId: "another" }, "submit"),
    ).toBeNull();
    fireEvent.change(picks[1], { target: { value: "p:new" } });
    expect(request).toHaveBeenCalledTimes(2);
    await act(async () =>
      save.resolve({
        ...state("A"),
        advisor_model_override: { provider_id: "p", model: "new" },
      }),
    );
    expect(picks[0]).toHaveValue("p:new");
    expect(conversationActivity.getAgentOperations("A")).toEqual([]);
  } finally {
    view.unmount();
  }
});

it("does not let a completed write to a departed agent replace the new view", async () => {
  const save = deferred<unknown>();
  vi.mocked(request)
    .mockResolvedValueOnce(state("A"))
    .mockReturnValueOnce(save.promise)
    .mockResolvedValueOnce(state("B"));
  const view = render(
    <ConversationAdvisor
      key="A"
      agentId="A"
      disabled={false}
      onBusy={vi.fn()}
    />,
  );
  try {
    fireEvent.change((await openAdvisor())[0], {
      target: { value: "p:new" },
    });
    view.rerender(
      <ConversationAdvisor
        key="B"
        agentId="B"
        disabled={false}
        onBusy={vi.fn()}
      />,
    );
    await screen.findByRole("button", { name: "p / B → p / B" });
    await act(async () => save.resolve(state("A changed")));
    expect(
      screen.getByRole("button", { name: "p / B → p / B" }),
    ).toBeInTheDocument();
    expect(conversationActivity.getAgentOperations("A")).toEqual([]);
  } finally {
    view.unmount();
  }
});

it("rejects writes during a version freeze and preserves unavailable current model labels", async () => {
  vi.mocked(request).mockResolvedValue({
    ...state("A"),
    advisor_model_override: { provider_id: "removed", model: "old" },
  });
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  try {
    const picks = await openAdvisor();
    expect(
      screen.getByRole("option", { name: "removed / old" }),
    ).toBeDisabled();
    const permit = conversationActivity.tryFreeze({
      agentId: "A",
      chatId: "chat",
    })!;
    try {
      fireEvent.change(picks[0], { target: { value: "p:new" } });
      expect(request).toHaveBeenCalledTimes(1);
    } finally {
      permit.release();
    }
  } finally {
    view.unmount();
  }
});

it("reports a failed write and retries by reading, without automatically repeating the mutation", async () => {
  const verification = deferred<unknown>();
  vi.mocked(request)
    .mockResolvedValueOnce(state("A"))
    .mockRejectedValueOnce(new Error('offline - {"detail":"offline"}'))
    .mockReturnValueOnce(verification.promise);
  const view = render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />
    </ConfigProvider>,
  );
  try {
    fireEvent.change((await openAdvisor())[0], {
      target: { value: "p:new" },
    });
    expect(await screen.findByRole("alert")).not.toHaveTextContent("detail");
    await waitFor(() => expect(screen.getByText("offline")).toBeVisible());
    await waitFor(() =>
      expect(conversationActivity.getAgentOperations("A")).toEqual([]),
    );
    const retry = screen.getByRole("button", { name: /retry|重试/i });
    retry.focus();
    fireEvent.click(retry);
    expect(retry).toBeDisabled();
    const close = screen.getByRole("button", { name: /close|关闭/i });
    close.focus();
    fireEvent.click(retry);
    for (const field of screen.getAllByRole("combobox")) {
      expect(field).toBeDisabled();
      fireEvent.change(field, { target: { value: "p:new" } });
    }
    expect(request).toHaveBeenCalledTimes(3);
    await act(async () =>
      verification.resolve({ ...state("verified"), agent_id: "A" }),
    );
    expect(screen.getAllByRole("combobox")[0]).toBeEnabled();
    expect(close).toHaveFocus();
    await screen.findByRole("button", { name: "p / verified → p / verified" });
    expect(
      vi
        .mocked(request)
        .mock.calls.filter(([, options]) => options?.method === "POST"),
    ).toHaveLength(1);
  } finally {
    view.unmount();
  }
});

it.each([false, true])(
  "preserves Worker focus after saving unless the user moved to Close (%s)",
  async (move) => {
    const save = deferred<unknown>();
    vi.mocked(request)
      .mockResolvedValueOnce(state("A"))
      .mockReturnValueOnce(save.promise);
    const view = render(
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
    );
    try {
      const [, worker] = await openAdvisor();
      worker.focus();
      fireEvent.change(worker, { target: { value: "p:new" } });
      expect(worker).toBeDisabled();
      expect(worker).not.toHaveFocus();
      expect(screen.getByRole("dialog")).toContainElement(
        document.activeElement as HTMLElement,
      );
      const close = screen.getByRole("button", { name: /close|关闭/i });
      if (move) close.focus();
      const slot = { provider_id: "p", model: "new" };
      await act(async () =>
        save.resolve({
          ...state("A"),
          worker_model: slot,
          worker_model_override: slot,
        }),
      );
      expect(worker).toBeEnabled();
      expect(worker).toHaveValue("p:new");
      expect(move ? close : worker).toHaveFocus();
      expect(request).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
      save.resolve(undefined);
    }
  },
);

it("keeps a pending Worker change owned when the dialog closes and exposes a failed save", async () => {
  let reject!: (reason: Error) => void;
  const save = new Promise<never>((_, fail) => {
    reject = fail;
  });
  vi.mocked(request)
    .mockResolvedValueOnce(state("A"))
    .mockReturnValueOnce(save)
    .mockResolvedValueOnce(state("A"));
  const host = render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />
    </ConfigProvider>,
  );
  try {
    const fields = await openAdvisor();
    fireEvent.change(fields[1], { target: { value: "p:new" } });
    expect(request).toHaveBeenLastCalledWith(
      "/advisor-mode",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          worker_model: { provider_id: "p", model: "new" },
        }),
      }),
    );
    fireEvent.keyDown(screen.getByRole("dialog"), {
      key: "Escape",
      keyCode: 27,
    });
    await waitFor(() =>
      expect(screen.queryAllByRole("combobox")).toHaveLength(0),
    );
    expect(conversationActivity.getAgentOperations("A")).toContain(
      "agent-settings",
    );
    await act(async () => reject(new Error("worker offline")));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "worker offline",
    );
    expect(conversationActivity.getAgentOperations("A")).toEqual([]);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(request).toHaveBeenCalledTimes(3);
    expect(vi.mocked(request).mock.calls[2][1]?.method).not.toBe("POST");
  } finally {
    host.unmount();
  }
});

it("aborts a departed agent's read and ignores its late response", async () => {
  const old = deferred<unknown>();
  vi.mocked(request)
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(state("B"));
  const view = render(
    <ConversationAdvisor
      key="A"
      agentId="A"
      disabled={false}
      onBusy={vi.fn()}
    />,
  );
  const signal = vi.mocked(request).mock.calls[0][1]?.signal;
  try {
    view.rerender(
      <ConversationAdvisor
        key="B"
        agentId="B"
        disabled={false}
        onBusy={vi.fn()}
      />,
    );
    await screen.findByRole("button", { name: "p / B → p / B" });
    expect(signal?.aborted).toBe(true);
    await act(async () => old.resolve(state("A")));
    expect(
      screen.getByRole("button", { name: "p / B → p / B" }),
    ).toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

it("keeps Advisor configuration loaded when the model launcher is replaced", async () => {
  vi.mocked(request).mockResolvedValue(state("A"));
  const registration = chatExtensions.renderComposerControl(
    "advisor-control",
    "model",
    ({ activate, label }) => (
      <button onClick={() => void activate()}>Custom {label}</button>
    ),
  );
  const rendered = render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />
    </ConfigProvider>,
  );
  try {
    const launcher = await screen.findByRole("button", { name: /Custom.*A/ });
    expect(screen.queryByRole("combobox")).toBeNull();
    launcher.focus();
    await act(async () => fireEvent.click(launcher));
    expect(screen.getAllByRole("combobox")).toHaveLength(2);
    expect(request).toHaveBeenCalledOnce();
    act(() => registration.dispose());
    expect(screen.getAllByRole("combobox")).toHaveLength(2);
    expect(request).toHaveBeenCalledOnce();
    const close = screen.getByRole("button", { name: /close|关闭/i });
    close.focus();
    fireEvent.click(close);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "p / A → p / A" }),
      ).toHaveFocus(),
    );
    expect(request).toHaveBeenCalledOnce();
  } finally {
    rendered.unmount();
    registration.dispose();
  }
});

it("keeps settings loaded but no fields visible for a hidden Advisor launcher", async () => {
  vi.mocked(request).mockResolvedValue(state("A"));
  const hidden = chatExtensions.renderComposerControl(
    "advisor-hidden",
    "model",
    null,
  );
  const host = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  try {
    await act(async () => {});
    expect(request).toHaveBeenCalledOnce();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    act(() => hidden.dispose());
    await openAdvisor();
    expect(request).toHaveBeenCalledOnce();
  } finally {
    host.unmount();
    hidden.dispose();
  }
});

it("waits for the previous chat's save before reading the same agent", async () => {
  const save = deferred<unknown>();
  const confirmed = { ...state("new"), agent_id: "A" };
  vi.mocked(request)
    .mockResolvedValueOnce(state("A"))
    .mockReturnValueOnce(save.promise)
    .mockResolvedValueOnce(confirmed);
  const page = (key: string) => (
    <ConversationAdvisor
      key={key}
      agentId="A"
      disabled={false}
      onBusy={vi.fn()}
    />
  );
  const view = render(page("first"));
  try {
    fireEvent.change((await openAdvisor())[0], { target: { value: "p:new" } });
    view.rerender(page("second"));
    expect(request).toHaveBeenCalledTimes(2);
    await act(async () => save.resolve(confirmed));
    await screen.findByRole("button", {
      name: "Provider / New → Provider / New",
    });
    expect(request).toHaveBeenCalledTimes(3);
    expect(vi.mocked(request).mock.calls[2][1]?.method).not.toBe("POST");
  } finally {
    view.unmount();
    await act(async () => save.resolve(confirmed));
  }
});

it.each(["read", "write"])(
  "rejects another agent's %s response",
  async (phase) => {
    if (phase === "write") vi.mocked(request).mockResolvedValueOnce(state("A"));
    vi.mocked(request).mockResolvedValueOnce(state("B"));
    const view = render(
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
    );
    try {
      if (phase === "write")
        fireEvent.change((await openAdvisor())[0], {
          target: { value: "p:new" },
        });
      expect(await screen.findByRole("alert")).toHaveTextContent(
        i18n.t("chat.modelUnconfirmed"),
      );
      expect(screen.queryByText(/p \/ B/)).toBeNull();
      expect(conversationActivity.getAgentOperations("A")).toEqual([]);
    } finally {
      view.unmount();
    }
  },
);

it("cancels the deferred read when the waiting chat leaves", async () => {
  const lease = conversationActivity.begin(
    { agentId: "A", chatId: "first" },
    "agent-settings",
  )!;
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  view.unmount();
  await act(async () => lease.release());
  expect(request).not.toHaveBeenCalled();
});

it.each([
  { models: {} },
  { extra_models: [null] },
  { models: [{ id: " ", name: "Ghost" }] },
])(
  "recovers an invalid Advisor catalog without losing the saved overrides %#",
  async (invalid) => {
    vi.mocked(providerApi.listProviders).mockResolvedValueOnce([
      { ...catalog[0], ...invalid } as unknown as (typeof catalog)[number],
    ]);
    vi.mocked(request).mockResolvedValue({
      ...state("A"),
      advisor_model_override: { provider_id: "p", model: "new" },
      worker_model_override: { provider_id: "p", model: "prior" },
    });
    render(
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
    );
    const fields = await openAdvisor();
    expect(fields[0]).toBeDisabled();
    expect(fields[1]).toHaveValue("p:prior");
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    await waitFor(() => expect(fields[0]).toBeEnabled());
    expect(fields[0]).toHaveDisplayValue("Provider / New");
    expect(fields[1]).toHaveValue("p:prior");
    expect(providerApi.listProviders).toHaveBeenCalledTimes(2);
    expect(request).toHaveBeenCalledOnce();
  },
);

it("keeps both overrides intact when the catalog fails and retries only the catalog", async () => {
  const retry = deferred<typeof catalog>();
  vi.mocked(providerApi.listProviders)
    .mockRejectedValueOnce(new Error("catalog offline"))
    .mockReturnValueOnce(retry.promise);
  vi.mocked(request).mockResolvedValue({
    ...state("A"),
    advisor_model_override: { provider_id: "p", model: "new" },
    worker_model_override: { provider_id: "removed", model: "prior" },
  });
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  try {
    const fields = await openAdvisor();
    expect(fields[0]).toHaveValue("p:new");
    expect(fields[1]).toHaveValue("removed:prior");
    for (const field of fields) {
      expect(field).toBeDisabled();
      fireEvent.change(field, { target: { value: "" } });
    }
    expect(await screen.findByRole("alert")).toHaveTextContent(
      i18n.t("modelSelector.partialLoadFailed"),
    );
    const button = screen.getByRole("button", {
      name: i18n.t("chat.reloadSettings"),
    });
    button.focus();
    fireEvent.click(button);
    fireEvent.click(button);
    expect(providerApi.listProviders).toHaveBeenCalledTimes(2);
    expect(request).toHaveBeenCalledOnce();
    expect(fields[0]).toBeDisabled();
    await act(async () => retry.resolve(catalog));
    await waitFor(() => expect(fields[0]).toBeEnabled());
    expect(fields[0]).toHaveFocus();
    expect(fields[0]).toHaveValue("p:new");
    expect(fields[1]).toHaveValue("removed:prior");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(request).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
  }
});

it("does not infer default models from an incomplete read", async () => {
  vi.mocked(request)
    .mockResolvedValueOnce({ ...state("A"), worker_model: { model: "x" } })
    .mockResolvedValueOnce(state("A"));
  const view = render(
    <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
  );
  try {
    await screen.findByRole("alert");
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    expect(await openAdvisor()).toHaveLength(2);
    expect(request).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
  }
});

it.each([undefined, null])(
  "requires confirmation of a saved Worker override (%s)",
  async (override) => {
    const slot = { provider_id: "p", model: "new" };
    vi.mocked(request)
      .mockResolvedValueOnce(state("A"))
      .mockResolvedValueOnce({ ...state("A"), worker_model_override: override })
      .mockResolvedValueOnce({
        ...state("A"),
        worker_model_override: slot,
        worker_model: slot,
      });
    const view = render(
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
    );
    try {
      const fields = await openAdvisor();
      fireEvent.change(fields[1], { target: { value: "p:new" } });
      expect(await screen.findByRole("alert")).toHaveTextContent(
        i18n.t("chat.modelUnconfirmed"),
      );
      expect(fields[1]).toBeDisabled();
      fireEvent.change(fields[0], { target: { value: "p:new" } });
      expect(request).toHaveBeenCalledTimes(2);
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
      );
      await waitFor(() => expect(fields[1]).toHaveValue("p:new"));
      expect(fields[1]).toBeEnabled();
      expect(
        vi.mocked(request).mock.calls.map(([, init]) => init?.method ?? "GET"),
      ).toEqual(["GET", "POST", "GET"]);
    } finally {
      view.unmount();
    }
  },
);

it.each([
  { primary: { provider_id: "p", model: "main" }, title: "p / main" },
  { primary: null, title: i18n.t("models.primaryModel") },
])(
  "returns the Worker to $title when clearing its override with a custom Advisor",
  async ({ primary, title }) => {
    const worker = { provider_id: "p", model: "new" };
    const agent = {
      ...state("A"),
      main_model: primary,
      advisor_model_override: { provider_id: "p", model: "A" },
    };
    vi.mocked(request)
      .mockResolvedValueOnce({
        ...agent,
        worker_model: worker,
        worker_model_override: worker,
      })
      .mockResolvedValueOnce(agent);
    const view = render(
      <ConversationAdvisor agentId="A" disabled={false} onBusy={vi.fn()} />,
    );
    try {
      fireEvent.click(
        await screen.findByRole("button", { name: "p / A → Provider / New" }),
      );
      const field = screen.getAllByRole("combobox")[1];
      fireEvent.change(field, { target: { value: "" } });
      await waitFor(() => expect(field).toHaveValue(""));
      expect(field).toHaveDisplayValue(
        primary
          ? i18n.t("loop.advisorSetup.primaryModelDefault", { model: title })
          : title,
      );
      expect(
        screen.getByRole("button", { name: `p / A → ${title}` }),
      ).toBeEnabled();
      expect(vi.mocked(request).mock.calls[1][1]?.body).toBe(
        JSON.stringify({ worker_model: null }),
      );
    } finally {
      view.unmount();
    }
  },
);
