import { ConversationAttachmentWarning } from "./ConversationAttachmentWarning";
import { ConversationRateLimit } from "../ConversationRateLimit";
import { providerApi } from "../../../../api/modules/provider";
import {
  act,
  render,
  screen,
  fireEvent,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import { ConversationSettings } from "./ConversationSettings";
import { request } from "../../../../api/request";
import type { ThinkingView } from "../../../thinking/types";
import { ConversationUsage } from "./ConversationUsage";
import { SettingsFeedbackTarget } from "./settingsFeedbackTarget";
import { conversationActivity } from "../../../conversation-host/activityGate";
const project = vi.hoisted(() => vi.fn());
const model = vi.hoisted(() => vi.fn());
const approval = vi.hoisted(() => vi.fn());
vi.mock("./ConversationModel", () => ({
  ConversationModel: (props: unknown) => {
    model(props);
    return <div>single model control</div>;
  },
}));
vi.mock("./ConversationAdvisor", () => ({
  ConversationAdvisor: ({ agentId }: { agentId: string }) => (
    <div>advisor models for {agentId}</div>
  ),
}));
vi.mock("../../../../api/request", () => ({ request: vi.fn() }));
vi.mock("../../../project-directory/SessionProjectDirectory", () => ({
  default: (props: unknown) => {
    project(props);
    return null;
  },
}));
vi.mock("../../../../pages/Chat/components/ApprovalLevelToggle", () => ({
  default: (props: { onChange(level: string): void }) => {
    approval(props);
    return (
      <button onClick={() => props.onChange("SMART")}>approval choice</button>
    );
  },
}));
beforeEach(() => vi.clearAllMocks());

describe("conversation settings scope", () => {
  it("moves usage out of compact settings without duplicating it", () => {
    vi.mocked(request).mockReturnValue(new Promise(() => {}));
    const slot = document.createElement("span");
    const settings = (usageTarget: HTMLElement | null) => (
      <SettingsFeedbackTarget.Provider
        value={{
          target: null,
          usageTarget,
          focusEditor: vi.fn(),
          focusTools: vi.fn(),
        }}
      >
        <ConversationSettings
          native
          agentId="A"
          settingsId="draft"
          preparing={false}
          onControls={vi.fn()}
          onBusy={vi.fn()}
          usage={<button>Usage</button>}
        />
      </SettingsFeedbackTarget.Provider>
    );
    const view = render(settings(slot));
    expect(slot.textContent).toBe("Usage");
    expect(view.queryByText("Usage")).toBeNull();
    view.rerender(settings(null));
    expect(slot.childElementCount).toBe(0);
    expect(view.getByText("Usage")).toBeVisible();
  });
  it("protects directory mutations from switching and sends, rejecting stale controls", () => {
    vi.mocked(request).mockReturnValue(new Promise(() => {}));
    const props = {
      agentId: "A",
      settingsId: "draft",
      chatId: "chat",
      native: true,
      preparing: false,
      onControls: vi.fn(),
      onBusy: vi.fn(),
    };
    const view = render(<ConversationSettings {...props} />);
    const begin = project.mock.lastCall?.[0].beginMutation as () =>
      | (() => void)
      | null;
    const scope = { agentId: "A", chatId: "chat" };
    const release = begin();
    expect(release).toBeTypeOf("function");
    try {
      expect(conversationActivity.tryFreeze(scope)).toBeNull();
      expect(conversationActivity.begin(scope, "prepare")).toBeNull();
      expect(begin()).toBeNull();
    } finally {
      release?.();
    }
    const permit = conversationActivity.tryFreeze(scope);
    expect(permit).not.toBeNull();
    try {
      expect(begin()).toBeNull();
    } finally {
      permit?.release();
    }
    view.rerender(<ConversationSettings {...props} preparing />);
    expect(begin()).toBeNull();
    view.rerender(<ConversationSettings {...props} agentId="B" />);
    expect(begin()).toBeNull();
    const latest = project.mock.lastCall?.[0].beginMutation;
    view.unmount();
    expect(latest()).toBeNull();
  });
  it("binds settings reads and project edits to the page scope and ignores late old reads", async () => {
    let resolveOld!: (value: unknown) => void;
    const old = new Promise((resolve) => {
      resolveOld = resolve;
    });
    vi.mocked(request).mockImplementation((_url, options) =>
      (options?.headers as Record<string, string>)["X-Agent-Id"] === "A"
        ? old
        : Promise.resolve({
            approval_level: "STRICT",
            decision_model_configured: true,
          }),
    );
    const onControls = vi.fn();
    const view = render(
      <ConversationSettings
        agentId="A"
        settingsId="draft-A"
        native
        preparing={false}
        onControls={onControls}
        onBusy={vi.fn()}
      />,
    );
    const oldAccept = model.mock.lastCall![0].onView;
    view.rerender(
      <ConversationSettings
        agentId="B"
        settingsId="draft-B"
        chatId="chat-B"
        native
        preparing={true}
        onControls={onControls}
        onBusy={vi.fn()}
      />,
    );
    await waitFor(() =>
      expect(onControls).toHaveBeenLastCalledWith({ approval_level: "STRICT" }),
    );
    expect(vi.mocked(request).mock.calls.map(([url]) => url)).toEqual([
      "/workspace/running-config",
      "/workspace/running-config",
    ]);
    expect(approval.mock.lastCall![0].decisionModelConfigured).toBeUndefined();
    act(() =>
      model.mock.lastCall![0].onView({ decision_model_configured: true }),
    );
    expect(approval.mock.lastCall![0].decisionModelConfigured).toBe(true);
    act(() => oldAccept({ decision_model_configured: false }));
    expect(approval.mock.lastCall![0].decisionModelConfigured).toBe(true);
    expect(project.mock.lastCall?.[0].scope).toEqual({
      kind: "session",
      agentId: "B",
      sessionId: "draft-B",
      chatId: "chat-B",
    });
    expect(project.mock.lastCall?.[0].beforeChange()).toBe(false);
    await act(async () => resolveOld({ approval_level: "OFF" }));
    expect(onControls).toHaveBeenLastCalledWith({ approval_level: "STRICT" });
    fireEvent.click(screen.getByText("approval choice"));
    await waitFor(() =>
      expect(onControls).toHaveBeenLastCalledWith({ approval_level: "SMART" }),
    );
  });

  it.each([
    ["missing", {}],
    ["unknown", { approval_level: "future" }],
    ["non-string", { approval_level: 42 }],
    ["null body", null],
    ["empty body", undefined],
  ])(
    "retries unconfirmed approval data (%s) without guessing AUTO",
    async (_kind, body) => {
      vi.mocked(request)
        .mockResolvedValueOnce(body)
        .mockResolvedValueOnce({ approval_level: "strict" });
      const onControls = vi.fn();
      const view = render(
        <ConversationSettings
          agentId="A"
          settingsId="draft"
          native
          preparing={false}
          onBusy={vi.fn()}
          onControls={onControls}
        />,
      );
      const retry = await screen.findByRole("button", {
        name: /重试加载配置|retry loading settings/i,
      });
      expect(approval).not.toHaveBeenCalled();
      expect(
        onControls.mock.calls.every(([controls]) => controls === undefined),
      ).toBe(true);
      fireEvent.click(retry);
      await waitFor(() =>
        expect(onControls).toHaveBeenLastCalledWith({
          approval_level: "STRICT",
        }),
      );
      expect(screen.queryByRole("alert")).toBeNull();
      expect(request).toHaveBeenCalledTimes(2);
      view.unmount();
    },
  );

  it("clears the former override when an Advisor retry returns unconfirmed approval data", async () => {
    vi.mocked(request)
      .mockResolvedValueOnce({ approval_level: "STRICT" })
      .mockRejectedValueOnce(new Error("thinking unavailable"))
      .mockResolvedValueOnce({})
      .mockResolvedValueOnce({ decision_model_configured: true });
    const onControls = vi.fn();
    const view = render(
      <ConversationSettings
        agentId="A"
        settingsId="draft"
        native
        advisor
        preparing={false}
        onBusy={vi.fn()}
        onControls={onControls}
      />,
    );
    fireEvent.click(await screen.findByText("approval choice"));
    await waitFor(() =>
      expect(onControls).toHaveBeenLastCalledWith({ approval_level: "SMART" }),
    );
    fireEvent.click(
      screen.getByRole("button", {
        name: /重试加载配置|retry loading settings/i,
      }),
    );
    await waitFor(() =>
      expect(screen.queryByText("approval choice")).toBeNull(),
    );
    expect(onControls).toHaveBeenLastCalledWith(undefined);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    view.unmount();
  });

  it.each(["qwenpaw", "codex"])(
    "moves only confirmed %s draft approval preferences and uses the new key",
    async (backendId) => {
      const native = backendId === "qwenpaw";
      const prefix = native ? "approval_level-" : "harness-approval-codex-";
      const key = (agent: string, id: string) =>
        prefix + JSON.stringify([agent, "conversation-next:" + id]);
      const from = key("A", "draft");
      const to = key("A", "chat");
      const other = key("B", "draft");
      const saved = native ? "SMART" : "manual";
      const props = {
        agentId: "A",
        settingsId: "conversation-next:draft",
        backendId,
        native,
        preparing: false,
        onBusy: vi.fn(),
        onControls: vi.fn(),
        capabilities: {
          approval_presets: ["standard", "manual"].map((id) => ({
            id,
            name: id,
            description: "",
            settings: { policy: id },
          })),
        },
      };
      vi.mocked(request).mockResolvedValue({ approval_level: "STRICT" });
      localStorage.setItem(from, saved);
      localStorage.setItem(other, saved);
      const view = render(<ConversationSettings {...props} />);
      try {
        view.rerender(<ConversationSettings {...props} chatId="chat" />);
        expect(localStorage.getItem(from)).toBe(saved);
        expect(localStorage.getItem(to)).toBeNull();
        view.rerender(
          <ConversationSettings {...props} chatId="chat" created />,
        );
        expect(localStorage.getItem(to)).toBe(saved);
        expect(localStorage.getItem(from)).toBeNull();
        expect(localStorage.getItem(other)).toBe(saved);
        if (native) {
          await screen.findByText("approval choice");
          expect(approval.mock.lastCall![0].sessionId).toBe(
            JSON.stringify(["A", "conversation-next:chat"]),
          );
        } else {
          expect(props.onControls).toHaveBeenLastCalledWith({
            backend_controls: { policy: "manual" },
          });
        }
      } finally {
        view.unmount();
        for (const item of [from, to, other]) localStorage.removeItem(item);
      }
    },
  );

  it("retains the draft preference when the confirmed chat key cannot be written", async () => {
    const from = 'approval_level-["A","conversation-next:draft"]';
    const to = 'approval_level-["A","conversation-next:chat"]';
    localStorage.setItem(from, "STRICT");
    const write = vi.mocked(localStorage.setItem);
    write.mockImplementationOnce(() => {
      throw new DOMException("Full", "QuotaExceededError");
    });
    vi.mocked(request).mockResolvedValue({ approval_level: "SMART" });
    try {
      const view = render(
        <ConversationSettings
          agentId="A"
          backendId="qwenpaw"
          native
          created
          preparing
          settingsId="conversation-next:draft"
          chatId="chat"
          onControls={vi.fn()}
          onBusy={vi.fn()}
        />,
      );
      await screen.findByText("approval choice");
      expect(write).toHaveBeenCalledWith(to, "STRICT");
      expect(localStorage.getItem(from)).toBe("STRICT");
      expect(localStorage.getItem(to)).toBeNull();
      expect(approval.mock.lastCall![0].sessionId).toBe(
        JSON.stringify(["A", "conversation-next:draft"]),
      );
      const alert = await screen.findByRole("alert");
      fireEvent.click(alert.querySelector("button")!);
      expect(localStorage.getItem(to)).toBe("STRICT");
      expect(localStorage.getItem(from)).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(approval.mock.lastCall![0].sessionId).toBe(
        JSON.stringify(["A", "conversation-next:chat"]),
      );
      view.unmount();
    } finally {
      localStorage.removeItem(from);
      localStorage.removeItem(to);
    }
  });

  it("leaves policy to the backend when configuration cannot be loaded", async () => {
    vi.mocked(request).mockRejectedValue(new Error("offline"));
    const onControls = vi.fn();
    render(
      <ConversationSettings
        agentId="A"
        settingsId="draft"
        native
        preparing={false}
        onControls={onControls}
        onBusy={vi.fn()}
      />,
    );
    await screen.findByRole("button", {
      name: /重试加载配置|retry loading settings/i,
    });
    expect(onControls).toHaveBeenLastCalledWith(undefined);
    expect(screen.queryByText("approval choice")).not.toBeInTheDocument();
  });
});

it("replaces the single-model control with the explicit agent's Advisor pair", async () => {
  vi.mocked(request).mockResolvedValue({
    approval_level: "STRICT",
    decision_model_configured: true,
  });
  const props = {
    agentId: "A",
    settingsId: "draft",
    native: true,
    preparing: false,
    onControls: vi.fn(),
    onBusy: vi.fn(),
  };
  const view = render(<ConversationSettings {...props} advisor />);
  expect(screen.getByText("advisor models for A")).toBeInTheDocument();
  expect(screen.queryByText("single model control")).toBeNull();
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request).toHaveBeenCalledWith(
    "/chats/thinking-default",
    expect.objectContaining({
      headers: { "X-Agent-Id": "A" },
    }),
  );
  await waitFor(() =>
    expect(approval.mock.lastCall![0].decisionModelConfigured).toBe(true),
  );
  view.rerender(<ConversationSettings {...props} advisor={false} />);
  expect(approval.mock.lastCall![0].decisionModelConfigured).toBeUndefined();
  expect(screen.getByText("single model control")).toBeInTheDocument();
  expect(screen.queryByText("advisor models for A")).toBeNull();
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  expect(
    vi
      .mocked(request)
      .mock.calls.filter(([url]) => url === "/chats/thinking-default"),
  ).toHaveLength(1);
  view.unmount();
});

it("publishes only the current model's limit and clears it for Advisor", async () => {
  vi.mocked(request).mockResolvedValue({ approval_level: "STRICT" });
  const onMaxInputLength = vi.fn();
  const onModelView = vi.fn();
  const props = {
    agentId: "A",
    settingsId: "chat-A",
    native: true,
    preparing: false,
    onControls: vi.fn(),
    onBusy: vi.fn(),
    onMaxInputLength,
    onModelView,
  };
  const view = render(<ConversationSettings {...props} />);
  const oldAccept = model.mock.lastCall![0].onView;
  act(() => oldAccept({ effective_max_input_length: 1000 } as ThinkingView));
  expect(onMaxInputLength).toHaveBeenLastCalledWith(1000);
  expect(onModelView).toHaveBeenLastCalledWith({
    effective_max_input_length: 1000,
  });
  view.rerender(
    <ConversationSettings {...props} agentId="B" settingsId="chat-B" />,
  );
  expect(onMaxInputLength).toHaveBeenLastCalledWith(undefined);
  expect(onModelView).toHaveBeenLastCalledWith(undefined);
  act(() =>
    model.mock.lastCall![0].onView({
      effective_max_input_length: 2000,
    } as ThinkingView),
  );
  expect(onMaxInputLength).toHaveBeenLastCalledWith(2000);
  act(() => oldAccept({ effective_max_input_length: 9999 } as ThinkingView));
  expect(onMaxInputLength).toHaveBeenLastCalledWith(2000);
  act(() =>
    model.mock.lastCall![0].onView({
      effective_max_input_length: null,
    } as ThinkingView),
  );
  expect(onMaxInputLength).toHaveBeenLastCalledWith(null);
  view.rerender(
    <ConversationSettings {...props} agentId="B" settingsId="chat-B" advisor />,
  );
  expect(onMaxInputLength).toHaveBeenLastCalledWith(undefined);
});

it("shows only a known limit before usage arrives and preserves session commands", () => {
  const command = vi.fn();
  const view = render(
    <ConversationUsage snapshot={null} maxInputLength={128000} />,
  );
  expect(view.container).toHaveTextContent("128K tokens");
  expect(screen.getByText(i18n.t("chat.contextLimitShort"))).toHaveAttribute(
    "aria-hidden",
    "true",
  );
  expect(
    screen.getByTitle(
      `${i18n.t(
        "models.maxInputLengthLabel",
      )} ${(128000).toLocaleString()} tokens`,
    ),
  ).toHaveTextContent(i18n.t("models.maxInputLengthLabel"));
  expect(view.container).not.toHaveTextContent("—");
  expect(view.container.querySelector("button")).toBeNull();
  view.rerender(
    <ConversationUsage
      snapshot={null}
      maxInputLength={128000}
      onCommand={command}
    />,
  );
  expect(
    view.container.querySelector("button[aria-haspopup=dialog]"),
  ).toHaveTextContent("128K tokens");
  expect(view.container).not.toHaveTextContent("—");
  fireEvent.click(
    view.container.querySelector("button[aria-haspopup=dialog]")!,
  );
  fireEvent.click(
    screen.getByRole("button", {
      name: i18n.t("chat.turnUsagePopover.compact"),
    }),
  );
  expect(command).toHaveBeenCalledWith("/compact");
  view.rerender(<ConversationUsage snapshot={null} maxInputLength={null} />);
  expect(view.container).toBeEmptyDOMElement();
});

it("shows session cache inside the context dial and opens on hover without taking focus", async () => {
  render(
    <ConversationUsage
      compact
      snapshot={{
        usage: {
          session_cache_observed: true,
          session_cache_hit_rate: 61,
          total_tokens: 10,
        },
        context_usage: {
          estimated_tokens: 7000,
          max_input_length: 991808,
          context_usage_ratio: 0.7,
        },
      }}
    />,
  );
  const trigger = screen.getByRole("button", { name: /0\.7%/ });
  expect(trigger.querySelector("svg text")).toHaveTextContent("61");
  const previous = document.activeElement;
  fireEvent.mouseEnter(trigger);
  const panel = await screen.findByRole("dialog");
  expect(panel).toHaveTextContent("61%");
  expect(panel).toHaveTextContent("7K / 991.8K");
  expect(document.activeElement).toBe(previous);
});

it("opens compact capacity details without fabricating progress or commands", () => {
  render(<ConversationUsage compact snapshot={null} maxInputLength={128000} />);
  const trigger = screen.getByRole("button", { name: /128K tokens/ });
  fireEvent.click(trigger);
  const panel = screen.getByRole("dialog");
  expect(panel).toHaveTextContent("128K tokens");
  expect(panel.querySelector("progress, footer")).toBeNull();
});

it("closes usage on Escape, returns focus, and leaves busy commands disabled", () => {
  const command = vi.fn();
  render(
    <ConversationUsage
      disabled
      onCommand={command}
      snapshot={{ usage: { total_tokens: 72 }, context_usage: null }}
    />,
  );
  const trigger = screen.getByRole("button", { name: /72 tokens/ });
  fireEvent.click(trigger);
  const panel = screen.getByRole("dialog", {
    name: i18n.t("chat.turnUsagePopover.manageContext"),
  });
  expect(panel).toHaveTextContent(
    i18n.t("chat.turnUsagePopover.cacheNotReported"),
  );
  const compact = screen.getByRole("button", {
    name: i18n.t("chat.turnUsagePopover.compact"),
  });
  expect(compact).toBeDisabled();
  fireEvent.click(compact);
  expect(command).not.toHaveBeenCalled();
  fireEvent.keyDown(panel, { key: "Escape" });
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute("aria-expanded", "false");
});

it("does not reopen an obsolete usage panel when the available data changes", () => {
  const usage = (
    <ConversationUsage
      snapshot={{ usage: { total_tokens: 31 }, context_usage: null }}
    />
  );
  const view = render(usage);
  const trigger = screen.getByRole("button", { name: /31 tokens/ });
  fireEvent.click(trigger);
  expect(trigger).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("dialog")).toHaveTextContent("31 tokens");
  view.rerender(
    <ConversationUsage
      snapshot={{ usage: null, context_usage: null }}
      maxInputLength={128000}
    />,
  );
  expect(view.container).toHaveTextContent("128K tokens");
  view.rerender(usage);
  expect(screen.getByRole("button", { name: /31 tokens/ })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("recalculates context against the chosen limit without mutating history or inventing an unknown limit", () => {
  const snapshot = {
    usage: { total_tokens: 42 },
    context_usage: {
      estimated_tokens: 200,
      max_input_length: 1000,
      context_usage_ratio: 20,
    },
  };
  const view = render(
    <ConversationUsage snapshot={snapshot} maxInputLength={2000} />,
  );
  expect(
    view.container.querySelector("button[aria-haspopup=dialog]"),
  ).toHaveTextContent("10%");
  expect(snapshot.context_usage.max_input_length).toBe(1000);
  view.rerender(
    <ConversationUsage snapshot={snapshot} maxInputLength={null} />,
  );
  expect(
    view.container.querySelector("button[aria-haspopup=dialog]"),
  ).not.toHaveTextContent("20%");
  expect(
    view.container.querySelector("button[aria-haspopup=dialog]"),
  ).toHaveTextContent("—");
  view.rerender(<ConversationUsage snapshot={snapshot} />);
  expect(
    view.container.querySelector("button[aria-haspopup=dialog]"),
  ).toHaveTextContent("20%");
});

it("changes the rate-limit model only on selection, scopes the write, retains errors and releases admission", async () => {
  const scope = { agentId: "rate-agent", chatId: "rate-chat" };
  const event = {
    type: "rate_limited",
    alternatives: Array.from({ length: 4 }, (_, i) => ({
      provider_id: "p",
      model_id: `m${i}`,
      model_name: `Candidate ${i}`,
    })),
  };
  const write = vi
    .spyOn(providerApi, "setActiveLlm")
    .mockRejectedValueOnce(new Error("offline"));
  const onBusy = vi.fn();
  const stop = conversationActivity.subscribe(() =>
    onBusy(conversationActivity.hasPendingSettings(scope)),
  );
  const changed = vi.fn();
  window.addEventListener("model-switched", changed);
  const view = render(
    <ConversationRateLimit event={event} scope={scope} disabled={false} />,
  );
  try {
    expect(write).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Candidate 3" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Candidate 0" }));
    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
    expect(write).toHaveBeenCalledWith({
      provider_id: "p",
      model: "m0",
      scope: "agent",
      agent_id: "rate-agent",
    });
    expect(changed).not.toHaveBeenCalled();
    expect(conversationActivity.getOperations(scope)).toEqual([]);
    let resolve!: (
      value: Awaited<ReturnType<typeof providerApi.setActiveLlm>>,
    ) => void;
    write.mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Candidate 1" }));
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
    expect(screen.getByRole("button", { name: "Candidate 0" })).toBeDisabled();
    await act(async () =>
      resolve({} as Awaited<ReturnType<typeof providerApi.setActiveLlm>>),
    );
    expect(changed).toHaveBeenCalledOnce();
    expect(screen.getByRole("status")).toHaveTextContent("Candidate 1");
    expect(conversationActivity.getOperations(scope)).toEqual([]);
    expect(onBusy.mock.calls.map(([busy]) => busy)).toEqual([
      true,
      false,
      true,
      false,
    ]);
  } finally {
    stop();
    view.unmount();
    write.mockRestore();
    window.removeEventListener("model-switched", changed);
  }
});

it("keeps rate-limit settings admission until a detached request settles without dispatching into a different page", async () => {
  const scope = { agentId: "detached-rate-agent", chatId: "chat" };
  const event = {
    type: "rate_limited",
    alternatives: [
      { provider_id: "p", model_id: "m", model_name: "Detached candidate" },
    ],
  };
  let resolve!: (
    value: Awaited<ReturnType<typeof providerApi.setActiveLlm>>,
  ) => void;
  const write = vi.spyOn(providerApi, "setActiveLlm").mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  const changed = vi.fn();
  window.addEventListener("model-switched", changed);
  const view = render(
    <ConversationRateLimit event={event} scope={scope} disabled={false} />,
  );
  try {
    const frozen = conversationActivity.tryFreeze(scope)!;
    fireEvent.click(screen.getByRole("button", { name: "Detached candidate" }));
    expect(write).not.toHaveBeenCalled();
    frozen.release();
    fireEvent.click(screen.getByRole("button", { name: "Detached candidate" }));
    view.unmount();
    expect(conversationActivity.getOperations(scope)).toEqual([
      "agent-settings",
    ]);
    await act(async () =>
      resolve({} as Awaited<ReturnType<typeof providerApi.setActiveLlm>>),
    );
    expect(conversationActivity.getOperations(scope)).toEqual([]);
    expect(changed).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    write.mockRestore();
    window.removeEventListener("model-switched", changed);
  }
});

it("loads attachment capabilities on demand and rejects stale model results", async () => {
  type Info = Awaited<ReturnType<typeof providerApi.previewModelInfo>>;
  let oldResult!: (value: Info) => void;
  const preview = vi
    .spyOn(providerApi, "previewModelInfo")
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          oldResult = resolve;
        }),
    )
    .mockResolvedValueOnce({
      supports_image: true,
      supports_video: false,
    } as Info)
    .mockRejectedValueOnce(new Error("offline"));
  const old = { provider_id: "provider-a", model: "old" } as ThinkingView;
  const current = { provider_id: "provider-b", model: "new" } as ThinkingView;
  const view = render(
    <ConversationAttachmentWarning model={old} mimeTypes={[]} />,
  );
  const unknown = /图片输入|image input/i;
  const videoWarning = /视频输入|video input/i;
  try {
    expect(preview).not.toHaveBeenCalled();
    view.rerender(
      <ConversationAttachmentWarning model={old} mimeTypes={["video/mp4"]} />,
    );
    expect(preview).toHaveBeenCalledWith("provider-a", "old");
    expect(screen.queryByRole("status")).toBeNull();
    view.rerender(
      <ConversationAttachmentWarning
        model={current}
        mimeTypes={["video/mp4"]}
      />,
    );
    await screen.findByText(videoWarning);
    expect(preview).toHaveBeenLastCalledWith("provider-b", "new");
    await act(async () =>
      oldResult({ supports_image: true, supports_video: true } as Info),
    );
    expect(screen.getByText(videoWarning)).toBeVisible();
    view.rerender(
      <ConversationAttachmentWarning
        model={current}
        mimeTypes={["image/png"]}
      />,
    );
    expect(screen.queryByText(videoWarning)).toBeNull();
    expect(preview).toHaveBeenCalledTimes(2);
    await act(async () =>
      view.rerender(
        <ConversationAttachmentWarning
          model={{ ...current, model: "unknown" }}
          mimeTypes={["image/png"]}
        />,
      ),
    );
    expect(preview).toHaveBeenCalledTimes(3);
    expect(screen.getByText(unknown)).toBeVisible();
    view.rerender(
      <ConversationAttachmentWarning model={current} mimeTypes={[]} />,
    );
    expect(screen.queryByText(unknown)).toBeNull();
    view.rerender(<ConversationAttachmentWarning mimeTypes={["image/png"]} />);
    expect(preview).toHaveBeenCalledTimes(3);
    expect(screen.getByText(unknown)).toBeVisible();
  } finally {
    view.unmount();
    preview.mockRestore();
  }
});

it("rechecks a returning model without showing an earlier capability warning", async () => {
  const preview = vi
    .spyOn(providerApi, "previewModelInfo")
    .mockResolvedValueOnce({ supports_video: false } as Awaited<
      ReturnType<typeof providerApi.previewModelInfo>
    >)
    .mockImplementation(() => new Promise(() => {}));
  const warning = (model: string) => (
    <ConversationAttachmentWarning
      model={{ provider_id: "p", model } as ThinkingView}
      mimeTypes={["video/mp4"]}
    />
  );
  const view = render(warning("A"));
  try {
    await screen.findByRole("status");
    view.rerender(warning("B"));
    view.rerender(warning("A"));
    expect(preview).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole("status")).toBeNull();
  } finally {
    view.unmount();
    preview.mockRestore();
  }
});

it.each([true, false])(
  "retries only a failed media lookup and respects current focus (focused=%s)",
  async (focused) => {
    type Info = Awaited<ReturnType<typeof providerApi.previewModelInfo>>;
    let finish!: (value: Info) => void;
    const preview = vi
      .spyOn(providerApi, "previewModelInfo")
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      );
    const focusEditor = vi.fn();
    const view = render(
      <>
        <ConversationAttachmentWarning
          model={{ provider_id: "p", model: "A" } as ThinkingView}
          mimeTypes={["audio/wav"]}
          focusEditor={focusEditor}
        />
        <textarea />
      </>,
    );
    try {
      const retry = await screen.findByRole("button", {
        name: i18n.t("common.retry"),
      });
      retry.focus();
      fireEvent.click(retry);
      fireEvent.click(retry);
      expect(preview).toHaveBeenCalledTimes(2);
      expect(retry).toHaveAttribute("aria-disabled", "true");
      if (!focused) screen.getByRole("textbox").focus();
      await act(async () => finish({ supports_audio: true } as Info));
      expect(screen.queryByRole("status")).toBeNull();
      expect(focusEditor).toHaveBeenCalledTimes(focused ? 1 : 0);
    } finally {
      view.unmount();
      preview.mockRestore();
    }
  },
);

it("checks only attached media types and respects explicit audio support", async () => {
  const preview = vi
    .spyOn(providerApi, "previewModelInfo")
    .mockResolvedValueOnce({
      supports_image: true,
      supports_video: true,
      supports_audio: false,
      supports_multimodal: true,
    } as Awaited<ReturnType<typeof providerApi.previewModelInfo>>)
    .mockResolvedValueOnce({
      supports_image: true,
      supports_video: false,
      supports_audio: true,
    } as Awaited<ReturnType<typeof providerApi.previewModelInfo>>);
  const model = { provider_id: "p", model: "vision" } as ThinkingView;
  const view = render(
    <ConversationAttachmentWarning model={model} mimeTypes={["text/plain"]} />,
  );
  try {
    expect(preview).not.toHaveBeenCalled();
    view.rerender(
      <ConversationAttachmentWarning
        model={model}
        mimeTypes={["audio/wav", "audio/mpeg", "image/png", "video/mp4"]}
      />,
    );
    const warning = await screen.findByRole("status");
    expect(warning.textContent?.match(/音频输入|audio input/gi)).toHaveLength(
      1,
    );
    expect(warning).not.toHaveTextContent(/视频|图片|video|image/i);
    await act(async () =>
      view.rerender(
        <ConversationAttachmentWarning
          model={{ ...model, model: "audio" }}
          mimeTypes={["audio/wav"]}
        />,
      ),
    );
    expect(screen.queryByRole("status")).toBeNull();
  } finally {
    view.unmount();
    preview.mockRestore();
  }
});

it("handles empty and duplicate rate-limit choices without an empty action or an implicit write", () => {
  const scope = { agentId: "A", chatId: "chat" };
  const choice = { provider_id: "p", model_id: "model", model_name: "Model" };
  const renderLimit = (alternatives: (typeof choice)[]) => (
    <ConversationRateLimit
      event={{ type: "rate_limited", alternatives }}
      scope={scope}
      disabled={false}
    />
  );
  const view = render(renderLimit([{ ...choice, model_name: "   " }]));
  expect(screen.getByRole("alert")).toHaveTextContent(
    i18n.t("chat.rateLimitUnavailable"),
  );
  expect(screen.getAllByRole("button")).toHaveLength(1);
  view.rerender(
    renderLimit([
      choice,
      choice,
      { ...choice, model_name: "Other", model_id: "other" },
      { ...choice, model_name: "Third", model_id: "third" },
    ]),
  );
  expect(screen.getAllByRole("button", { name: "Model" })).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Third" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: i18n.t("common.close") }));
  expect(screen.queryByRole("alert")).toBeNull();
});
