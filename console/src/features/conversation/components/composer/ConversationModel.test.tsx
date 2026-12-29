import { ConfigProvider } from "antd";
import type { ReactElement } from "react";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import {
  act,
  fireEvent,
  render as renderView,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import { conversationActivity } from "../../../conversation-host/activityGate";
import { ConversationModel } from "./ConversationModel";
import { OsWindowContainerContext } from "../../../../os/osWindowContainer";
import {
  saveSessionModel,
  loadSessionThinkingView,
} from "../../../session-settings/sessionModel";
import { confirmFreeModelSwitch } from "../../../../utils/freeModelSwitchWarning";
import type { ThinkingView } from "../../../thinking/types";

// jsdom does not complete the modal appearance animation.
function render(element: ReactElement) {
  return renderView(element, {
    wrapper: ({ children }) => (
      <ConfigProvider theme={{ token: { motion: false } }}>
        {children}
      </ConfigProvider>
    ),
  });
}

const mocks = vi.hoisted(() => ({ picker: vi.fn(), loadCatalog: vi.fn() }));
vi.mock("../../../../pages/Chat/ModelSelector", () => ({
  default: (props: { onPick(provider: string, model: string): void }) => {
    mocks.picker(props);
    return (
      <button onClick={() => props.onPick("provider", "next")}>
        candidate
      </button>
    );
  },
}));
vi.mock("../../../../pages/Chat/ModelSelector/useEligibleProviders", () => ({
  useProviderCatalog: () => ({ providers: [], load: mocks.loadCatalog }),
}));
vi.mock("../../../../pages/Chat/ModelSelector/OAuthConfirmModal", () => ({
  OAuthConfirmModal: ({ onSuccess }: { onSuccess(): void }) => (
    <button onClick={onSuccess}>Authorize</button>
  ),
}));
vi.mock("../../../../utils/freeModelSwitchWarning", () => ({
  confirmFreeModelSwitch: vi.fn(),
}));
vi.mock("../../../thinking/ThinkingControl", () => ({
  ThinkingControl: () => null,
}));
vi.mock("../../../session-settings/sessionModel", () => ({
  loadSessionThinkingView: vi.fn(),
  saveSessionModel: vi.fn(),
  resetSessionModel: vi.fn(),
  readPendingModel: vi.fn(),
}));
const view: ThinkingView = {
  provider_id: "provider",
  model: "old",
  model_key: "provider:old",
  value: { level: "inherit" },
  effective: { level: "high" },
  source: "agent",
  reason: null,
  control: { kind: "effort", efforts: ["low", "high"], supports_off: true },
};
beforeEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
  vi.mocked(loadSessionThinkingView).mockResolvedValue(view);
  vi.mocked(saveSessionModel).mockResolvedValue({
    active_llm: { provider_id: "provider", model: "next" },
    effective_max_input_length: null,
  });
  mocks.loadCatalog.mockReset().mockResolvedValue([
    {
      id: "provider",
      name: "Provider",
      supports_oauth: true,
      oauth_connected: false,
      api_key: "",
      models: [{ id: "next", name: "Next", is_free: true }],
      extra_models: [],
    },
  ]);
});
async function openPicker() {
  fireEvent.click(await screen.findByRole("button", { name: "old" }));
  fireEvent.click(
    screen.getByRole("button", { name: /更换模型|change model/i }),
  );
  fireEvent.click(screen.getByText("candidate"));
  await screen.findByText("Authorize");
}
describe("conversation model selection", () => {
  it("exposes the full displayed model name when the launcher is truncated", async () => {
    const name = "Qwen-Long-Context-Preview-2026-12-Model";
    vi.mocked(loadSessionThinkingView).mockResolvedValueOnce({
      ...view,
      model_name: name,
    });
    render(
      <ConversationModel
        agentId="A"
        settingsId="chat"
        chatId="chat"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />,
    );
    expect(await screen.findByRole("button", { name })).toHaveAttribute(
      "title",
      [i18n.t("chat.modelSettings"), name].join("\n"),
    );
  });

  it("recovers a malformed model snapshot through a read-only retry", async () => {
    vi.mocked(loadSessionThinkingView).mockResolvedValueOnce({
      ...view,
      control: null,
    } as unknown as ThinkingView);
    const onView = vi.fn();
    render(
      <ConversationModel
        agentId="A"
        settingsId="chat"
        chatId="chat"
        disabled={false}
        onBusy={vi.fn()}
        onView={onView}
      />,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      i18n.t("chat.modelUnconfirmed"),
    );
    expect(onView).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    await screen.findByRole("button", { name: "old" });
    expect(onView).toHaveBeenCalledWith(view);
    expect(saveSessionModel).not.toHaveBeenCalled();
    expect(loadSessionThinkingView).toHaveBeenCalledTimes(2);
  });

  it.each(["success", "failure", "moved"])(
    "manages keyboard focus after a model retry (%s)",
    async (outcome) => {
      let finish!: (value: ThinkingView) => void;
      vi.mocked(loadSessionThinkingView)
        .mockResolvedValueOnce(view)
        .mockRejectedValueOnce(new Error("offline"))
        .mockReturnValueOnce(
          new Promise((resolve) => {
            finish = resolve;
          }),
        );
      render(
        <ConversationModel
          agentId="A"
          settingsId="chat"
          chatId="chat"
          disabled={false}
          onBusy={vi.fn()}
          onView={vi.fn()}
        />,
      );
      fireEvent.click(await screen.findByRole("button", { name: "old" }));
      const retry = await screen.findByRole("button", {
        name: i18n.t("common.retry"),
      });
      retry.focus();
      fireEvent.click(retry);
      const dialog = screen.getByRole("dialog");
      expect(dialog.contains(document.activeElement)).toBe(true);
      const close = screen.getByRole("button", { name: /close|关闭/i });
      if (outcome === "moved") close.focus();
      await act(async () =>
        finish(
          outcome === "failure"
            ? ({ ...view, control: null } as unknown as ThinkingView)
            : view,
        ),
      );
      if (outcome === "moved") expect(close).toHaveFocus();
      else
        expect(
          screen.getByRole("button", {
            name: i18n.t(
              outcome === "failure" ? "common.retry" : "chat.chooseModel",
            ),
          }),
        ).toHaveFocus();
    },
  );

  it.each(["page", "window"])(
    "keeps the nonmodal desktop panel and Escape focus in its %s host",
    async (host) => {
      const overlay =
        host === "window"
          ? document.body.appendChild(document.createElement("div"))
          : null;
      const view = render(
        <OsWindowContainerContext.Provider value={overlay}>
          <ConversationModel
            agentId="A"
            settingsId="draft"
            disabled={false}
            onBusy={vi.fn()}
            onView={vi.fn()}
          />
        </OsWindowContainerContext.Provider>,
      );
      try {
        const trigger = await screen.findByRole("button", { name: "old" });
        trigger.focus();
        fireEvent.click(trigger);
        const dialog = await screen.findByRole("dialog", {
          name: i18n.t("chat.modelSettings"),
        });
        expect(overlay ?? document.body).toContainElement(dialog);
        expect(dialog).not.toHaveAttribute("aria-modal", "true");
        const change = within(dialog).getByRole("button", {
          name: i18n.t("chat.chooseModel"),
        });
        change.focus();
        fireEvent.keyDown(change, { key: "Escape" });
        await waitFor(() => expect(trigger).toHaveFocus());
        expect(trigger).toHaveAttribute("aria-expanded", "false");
      } finally {
        view.unmount();
        overlay?.remove();
      }
    },
  );

  it("keeps picker loading stable across host renders and returns without saving", async () => {
    const element = () => (
      <ConversationModel
        agentId="A"
        settingsId="draft"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />
    );
    const host = render(element());
    const trigger = await screen.findByRole("button", { name: "old" });
    fireEvent.click(trigger);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.chooseModel") }),
    );
    await screen.findByText("candidate");
    const pick = mocks.picker.mock.lastCall![0].onPick;
    host.rerender(element());
    expect(mocks.picker.mock.lastCall![0].onPick).toBe(pick);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("common.back") }),
    );
    expect(screen.queryByText("candidate")).toBeNull();
    expect(
      screen.getByRole("button", { name: i18n.t("chat.chooseModel") }),
    ).toBeEnabled();
    expect(saveSessionModel).not.toHaveBeenCalled();
    host.unmount();
    await pick("provider", "next");
    expect(mocks.loadCatalog).not.toHaveBeenCalled();
  });

  it("ignores catalog results after returning from the picker", async () => {
    let finish!: (list: unknown[]) => void;
    mocks.loadCatalog.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    render(
      <ConversationModel
        agentId="A"
        settingsId="draft"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { name: "old" }));
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.chooseModel") }),
    );
    fireEvent.click(await screen.findByText("candidate"));
    expect(mocks.loadCatalog).toHaveBeenCalledOnce();
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("common.back") }),
    );
    await act(async () =>
      finish([
        { id: "provider", supports_oauth: true, models: [{ id: "next" }] },
      ]),
    );
    expect(screen.queryByText("Authorize")).toBeNull();
    expect(
      screen.getByRole("button", { name: i18n.t("chat.chooseModel") }),
    ).toBeEnabled();
    expect(saveSessionModel).not.toHaveBeenCalled();
  });

  it.each([
    { enabled: false },
    { models: [{ id: "next", name: "Next", model_type: "decision" }] },
    { discovered_models: {} },
  ])(
    "rejects stale or malformed choices after authorization %#",
    async (change) => {
      render(
        <ConversationModel
          agentId="A"
          settingsId="draft"
          disabled={false}
          onBusy={vi.fn()}
          onView={vi.fn()}
        />,
      );
      await openPicker();
      mocks.loadCatalog.mockResolvedValueOnce([
        {
          id: "provider",
          name: "Provider",
          models: [{ id: "next", name: "Next" }],
          ...change,
        },
      ]);
      await act(async () => fireEvent.click(screen.getByText("Authorize")));
      expect(confirmFreeModelSwitch).not.toHaveBeenCalled();
      expect(saveSessionModel).not.toHaveBeenCalled();
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("modelSelector.loadFailed"),
      );
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("common.retry") }),
      );
      await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
      expect(saveSessionModel).not.toHaveBeenCalled();
      expect(confirmFreeModelSwitch).not.toHaveBeenCalled();
    },
  );

  it("retries the catalog after OAuth without replaying selection or refreshing settings", async () => {
    render(
      <ConversationModel
        agentId="A"
        settingsId="draft"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />,
    );
    await openPicker();
    mocks.loadCatalog.mockRejectedValueOnce(new Error("catalog offline"));
    fireEvent.click(screen.getByText("Authorize"));
    await screen.findByText("catalog offline");
    vi.mocked(loadSessionThinkingView).mockClear();
    mocks.loadCatalog
      .mockClear()
      .mockRejectedValueOnce(new Error("still offline"));
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("common.retry") }),
    );
    expect(mocks.loadCatalog).toHaveBeenCalledWith(true);
    await screen.findByText("still offline");
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("common.retry") }),
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(mocks.loadCatalog).toHaveBeenCalledTimes(2);
    expect(loadSessionThinkingView).not.toHaveBeenCalled();
    expect(saveSessionModel).not.toHaveBeenCalled();
    expect(confirmFreeModelSwitch).not.toHaveBeenCalled();
    expect(screen.getByText("candidate")).toBeEnabled();
  });

  it("leaves picker errors behind when returning to the current model", async () => {
    render(
      <ConversationModel
        agentId="A"
        settingsId="draft"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />,
    );
    await openPicker();
    mocks.loadCatalog.mockResolvedValueOnce([]);
    fireEvent.click(screen.getByText("Authorize"));
    await screen.findByRole("alert");
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("common.back") }),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(saveSessionModel).not.toHaveBeenCalled();
  });

  it("reconciles a failed save after closing without a second write", async () => {
    let reject!: (reason: Error) => void;
    vi.mocked(saveSessionModel).mockReturnValueOnce(
      new Promise<never>((_, fail) => {
        reject = fail;
      }),
    );
    vi.mocked(confirmFreeModelSwitch).mockResolvedValueOnce(true);
    render(
      <ConversationModel
        agentId="A"
        settingsId="session"
        chatId="chat"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />,
    );
    await openPicker();
    fireEvent.click(screen.getByText("Authorize"));
    await waitFor(() => expect(saveSessionModel).toHaveBeenCalledOnce());
    fireEvent.keyDown(screen.getByRole("dialog"), {
      key: "Escape",
      keyCode: 27,
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("button", { name: "old" })).toBeDisabled();
    await act(async () =>
      reject(new Error('save interrupted - {"detail":"save interrupted"}')),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "save interrupted",
    );
    expect(screen.getByRole("alert")).not.toHaveTextContent("detail");
    mocks.loadCatalog.mockClear();
    vi.mocked(loadSessionThinkingView)
      .mockClear()
      .mockResolvedValueOnce({
        ...view,
        model: "next",
        model_key: "provider:next",
      });
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.reloadSettings") }),
    );
    expect(await screen.findByRole("button", { name: "next" })).toBeEnabled();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(loadSessionThinkingView).toHaveBeenCalledExactlyOnceWith("A", {
      sessionId: "session",
      chatId: "chat",
    });
    expect(mocks.loadCatalog).not.toHaveBeenCalled();
    expect(saveSessionModel).toHaveBeenCalledOnce();
  });

  it("waits for authorization and confirmation before saving the explicit conversation", async () => {
    let confirm!: (value: boolean) => void;
    vi.mocked(confirmFreeModelSwitch).mockReturnValue(
      new Promise((resolve) => {
        confirm = resolve;
      }),
    );
    const busy = vi.fn();
    const rendered = render(
      <ConversationModel
        agentId="B"
        settingsId="draft-B"
        chatId="canonical-B"
        disabled={false}
        onBusy={busy}
        onView={vi.fn()}
      />,
    );
    await openPicker();
    expect(saveSessionModel).not.toHaveBeenCalled();
    expect(mocks.picker.mock.lastCall?.[0]).toMatchObject({
      selectedSlot: { provider_id: "provider", model: "old" },
    });
    fireEvent.click(screen.getByText("Authorize"));
    await waitFor(() =>
      expect(confirmFreeModelSwitch).toHaveBeenCalledTimes(1),
    );
    expect(saveSessionModel).not.toHaveBeenCalled();
    // A mouse click in the portaled confirmation is outside the Popover.
    fireEvent.pointerDown(document.body);
    fireEvent.mouseDown(document.body);
    await act(async () => confirm(true));
    await waitFor(() =>
      expect(saveSessionModel).toHaveBeenCalledWith(
        "B",
        { sessionId: "draft-B", chatId: "canonical-B" },
        { provider_id: "provider", model: "next" },
      ),
    );
    expect(busy).toHaveBeenCalledWith(true);
    rendered.unmount();
  });

  it("does not apply a confirmation that returns after leaving the page", async () => {
    let confirm!: (value: boolean) => void;
    vi.mocked(confirmFreeModelSwitch).mockReturnValue(
      new Promise((resolve) => {
        confirm = resolve;
      }),
    );
    const rendered = render(
      <ConversationModel
        agentId="A"
        settingsId="draft"
        disabled={false}
        onBusy={vi.fn()}
        onView={vi.fn()}
      />,
    );
    await openPicker();
    fireEvent.click(screen.getByText("Authorize"));
    await waitFor(() =>
      expect(confirmFreeModelSwitch).toHaveBeenCalledTimes(1),
    );
    rendered.unmount();
    await act(async () => confirm(true));
    expect(saveSessionModel).not.toHaveBeenCalled();
  });
});

it.each([false, true])(
  "restores the replacement model launcher only if focus was lost (moved=%s)",
  async (moved) => {
    const page = render(
      <>
        <button>Other control</button>
        <ConversationModel
          agentId="A"
          settingsId="draft"
          disabled={false}
          onBusy={vi.fn()}
          onView={vi.fn()}
        />
      </>,
    );
    try {
      const original = await screen.findByRole("button", { name: "old" });
      original.focus();
      fireEvent.click(original);
      await waitFor(() => expect(screen.getByRole("dialog")).toBeVisible());
      act(() => {
        chatExtensions.renderComposerControl(
          "model-focus",
          "model",
          ({ activate }) => (
            <button onClick={() => void activate()}>
              Replacement launcher
            </button>
          ),
        );
      });
      expect(screen.getByRole("dialog")).toBeVisible();
      const close = screen.getByRole("button", { name: /close|关闭/i });
      close.focus();
      fireEvent.click(close);
      const other = screen.getByRole("button", { name: "Other control" });
      if (moved) other.focus();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await act(
        async () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => resolve()),
          ),
      );
      expect(
        moved
          ? other
          : screen.getByRole("button", { name: "Replacement launcher" }),
      ).toHaveFocus();
      expect(saveSessionModel).not.toHaveBeenCalled();
    } finally {
      page.unmount();
      chatExtensions.disposeAll("model-focus");
    }
  },
);

it("loads model state while its launcher is hidden and retains host selection after replacement", async () => {
  const onView = vi.fn();
  const hidden = chatExtensions.renderComposerControl(
    "model-test",
    "model",
    null,
  );
  const rendered = render(
    <ConversationModel
      agentId="B"
      settingsId="draft-B"
      chatId="canonical-B"
      disabled={false}
      onBusy={vi.fn()}
      onView={onView}
    />,
  );
  try {
    await waitFor(() => expect(onView).toHaveBeenCalledWith(view));
    expect(screen.queryByRole("button", { name: "old" })).toBeNull();
    const loads = vi.mocked(loadSessionThinkingView).mock.calls.length;
    act(() => hidden.dispose());
    expect(screen.getByRole("button", { name: "old" })).toBeEnabled();
    expect(loadSessionThinkingView).toHaveBeenCalledTimes(loads);
    act(() => {
      chatExtensions.renderComposerControl(
        "model-test",
        "model",
        ({ label, activate, disabled }) => (
          <button disabled={disabled} onClick={() => void activate()}>
            Custom {label}
          </button>
        ),
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "Custom old" }));
    await waitFor(() => expect(screen.getByRole("dialog")).toBeVisible());
    fireEvent.click(
      screen.getByRole("button", { name: /更换模型|change model/i }),
    );
    fireEvent.click(screen.getByText("candidate"));
    await screen.findByText("Authorize");
    expect(saveSessionModel).not.toHaveBeenCalled();
    vi.mocked(confirmFreeModelSwitch).mockResolvedValue(true);
    fireEvent.click(screen.getByText("Authorize"));
    await waitFor(() =>
      expect(saveSessionModel).toHaveBeenCalledWith(
        "B",
        { sessionId: "draft-B", chatId: "canonical-B" },
        { provider_id: "provider", model: "next" },
      ),
    );
  } finally {
    rendered.unmount();
    chatExtensions.disposeAll("model-test");
  }
});

it("falls back to the host model launcher when a replacement fails or suspends", async () => {
  const onView = vi.fn();
  const pending = new Promise<void>(() => {});
  const registration = chatExtensions.renderComposerControl(
    "model-fallback",
    "model",
    () => {
      throw pending;
    },
  );
  const rendered = render(
    <ConversationModel
      agentId="B"
      settingsId="draft-B"
      disabled={false}
      onBusy={vi.fn()}
      onView={onView}
    />,
  );
  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  try {
    await screen.findByRole("button", { name: "old" });
    expect(onView).toHaveBeenCalledWith(view);
    act(() => {
      chatExtensions.renderComposerControl("model-fallback", "model", () => {
        throw new Error("control renderer failed");
      });
    });
    expect(screen.getByRole("button", { name: "old" })).toBeEnabled();
    act(() => {
      chatExtensions.disposeAll("model-fallback");
    });
    fireEvent.click(screen.getByRole("button", { name: "old" }));
    await waitFor(() => expect(screen.getByRole("dialog")).toBeVisible());
  } finally {
    rendered.unmount();
    registration.dispose();
    chatExtensions.disposeAll("model-fallback");
    errors.mockRestore();
  }
});

it("keeps the plugin and built-in launcher disabled while a previous owner saves", async () => {
  const lease = conversationActivity.begin(
    { agentId: "B", chatId: "canonical-B" },
    "settings",
  )!;
  const busy = vi.fn();
  const host = render(
    <ConversationModel
      agentId="B"
      settingsId="view"
      chatId="canonical-B"
      disabled={false}
      onBusy={busy}
      onView={vi.fn()}
    />,
  );
  try {
    expect(screen.getByRole("button")).toBeDisabled();
    expect(busy).toHaveBeenLastCalledWith(true);
    act(() => {
      chatExtensions.renderComposerControl(
        "waiting-model",
        "model",
        ({ disabled, pending, label }) => (
          <button disabled={disabled} aria-busy={pending}>
            Custom {label}
          </button>
        ),
      );
    });
    expect(screen.getByRole("button", { name: /Custom/ })).toBeDisabled();
    expect(screen.getByRole("button")).toHaveAttribute("aria-busy", "true");
    expect(loadSessionThinkingView).not.toHaveBeenCalled();
    await act(async () => lease.release());
    expect(
      await screen.findByRole("button", { name: "Custom old" }),
    ).toBeEnabled();
    expect(loadSessionThinkingView).toHaveBeenCalledOnce();
    expect(busy).toHaveBeenLastCalledWith(false);
  } finally {
    host.unmount();
    lease.release();
    chatExtensions.disposeAll("waiting-model");
  }
});
