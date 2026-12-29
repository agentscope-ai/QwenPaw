import { readConversationSession } from "../../plugins/hostSdk/conversationSession";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { flushSync } from "react-dom";
import { ConsoleRouter } from "../../features/conversation-host/ConsoleRouter";
import { useEffect, type ComponentProps, type ReactNode } from "react";
import {
  BrowserRouter,
  MemoryRouter,
  useLocation,
  useNavigate,
} from "react-router-dom";
import i18n from "../../i18n";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import type { ChatSpec } from "../../api/types/chat";
import { useAgentStore } from "../../stores/agentStore";
import {
  SESSION_LIST_REFRESH_EVENT,
  useSessionListStore,
} from "../../stores/sessionListStore";
import { getConversationNavigationVersion } from "../../features/conversation-host/versionChoice";
import { useConversationVersionState } from "../../features/conversation-host/useConversationVersionState";
import type ChatNext from "./index";
import { ApprovalProvider } from "../../contexts/ApprovalContext";
import ConversationRoute, { ChatPage } from "./ConversationRoute";
const probe = vi.hoisted(() => ({
  load: vi.fn(),
  loadDisplay: vi.fn(),
  mount: vi.fn(),
  props: undefined as ComponentProps<typeof ChatNext> | undefined,
}));
vi.mock("./ActiveConversation", () => {
  probe.loadDisplay();
  return { default: () => null };
});
vi.mock("./index", () => {
  probe.load();
  return {
    default: function NextPageProbe(props: ComponentProps<typeof ChatNext>) {
      probe.props = props;
      const scope =
        props.target.kind === "chat"
          ? props.target.session
          : { agentId: props.target.agentId, chatId: "" };
      useConversationVersionState(scope, () => ({
        hasUnsentContent: false,
        contentRevision: 0,
      }));
      useEffect(() => {
        probe.mount();
      }, []);
      return (
        <div data-testid="next-target">{JSON.stringify(props.target)}</div>
      );
    },
  };
});
vi.mock("../Chat/ChatRouteGate", () => ({
  default: function LegacyPageProbe() {
    useConversationVersionState({ agentId: "A", chatId: "" }, () => ({
      hasUnsentContent: false,
      contentRevision: 0,
    }));
    return <div>legacy page</div>;
  },
}));
const chat: ChatSpec = {
  id: "chat-A",
  session_id: "runtime",
  user_id: "user",
  channel: "console",
  created_at: null,
  updated_at: null,
};
beforeEach(() => {
  localStorage.removeItem("qwenpaw_conversation_version");
  useAgentStore.setState({ selectedAgent: "A", lastChatIdByAgent: {} });
  useSessionListStore.setState({ sessions: [], resolvedRouteSession: null });
  probe.props = undefined;
  probe.mount.mockClear();
});
afterEach(() => vi.restoreAllMocks());
function Location() {
  const location = useLocation();
  return (
    <output data-testid="location">
      {location.pathname}
      {location.search}
      {location.hash}
    </output>
  );
}
function renderRoute(path = "/chat", controls?: ReactNode) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      {controls}
      <Location />
      <ApprovalProvider>
        <ConversationRoute />
      </ApprovalProvider>
    </MemoryRouter>,
  );
}
it("loads the next page during identity resolution without mounting it before canonical ownership is known", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  const legacy = renderRoute();
  // Wait for the lazy legacy adapter and its SDK context before inspecting
  // which next-only modules were evaluated.
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  await screen.findByText("legacy page");
  expect(probe.load).not.toHaveBeenCalled();
  expect(probe.loadDisplay).not.toHaveBeenCalled();
  legacy.unmount();
  localStorage.removeItem("qwenpaw_conversation_version");
  let resolve!: (value: { agent_id: string; chat: ChatSpec }) => void;
  vi.spyOn(chatApi, "resolveChat").mockReturnValue(
    new Promise((done) => {
      resolve = done;
    }),
  );
  window.history.replaceState({}, "", "/chat/runtime");
  const view = render(
    <BrowserRouter>
      <ApprovalProvider>
        <ConversationRoute />
      </ApprovalProvider>
    </BrowserRouter>,
  );
  await waitFor(() => expect(probe.load).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(probe.loadDisplay).toHaveBeenCalledTimes(1));
  expect(readConversationSession()).toMatchObject({
    chatId: null,
    runtimeSessionId: null,
  });
  expect(probe.mount).not.toHaveBeenCalled();
  expect(screen.queryByTestId("next-target")).toBeNull();
  await act(async () => resolve({ agent_id: "B", chat }));
  await screen.findByTestId("next-target");
  expect(probe.props!.target).toMatchObject({
    kind: "chat",
    session: { agentId: "B", chatId: "chat-A", runtimeSessionId: "runtime" },
  });
  expect(probe.mount).toHaveBeenCalledTimes(1);
  expect(window.location.pathname).toBe("/chat/chat-A");
  expect(readConversationSession()).toMatchObject({
    chatId: "chat-A",
    runtimeSessionId: "runtime",
  });
  view.unmount();
  window.history.replaceState({}, "", "/");
  expect(readConversationSession()).toBeUndefined();
});
it("ignores a late title save after the owning agent changes", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "next");
  vi.spyOn(chatApi, "resolveChat").mockResolvedValue({ agent_id: "A", chat });
  let complete!: (value: ChatSpec) => void;
  const update = vi.spyOn(chatApi, "updateChat").mockReturnValue(
    new Promise((done) => {
      complete = done;
    }),
  );
  const view = renderRoute("/chat/chat-A");
  await screen.findByTestId("next-target");
  const controls = render(<>{probe.props!.titleControls}</>);
  fireEvent.click(controls.container.querySelector("button")!);
  const input = controls.container.querySelector("input")!;
  fireEvent.change(input, { target: { value: "new title" } });
  fireEvent.submit(input.form!);
  expect(update).toHaveBeenCalledWith(chat.id, { name: "new title" });
  act(() => {
    useAgentStore.setState({ selectedAgent: "B" });
    useSessionListStore.setState({
      sessions: [{ id: chat.id, name: "other", messages: [] }],
    });
  });
  await act(async () => complete(chat));
  expect(useSessionListStore.getState().sessions[0].name).toBe("other");
  controls.unmount();
  view.unmount();
});

it("removes the previous target before a browser navigation can paint", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "next");
  window.history.replaceState({}, "", "/chat/chat-A");
  vi.spyOn(chatApi, "resolveChat")
    .mockResolvedValueOnce({ agent_id: "A", chat })
    .mockReturnValue(new Promise(() => {}));
  function Switch() {
    const navigate = useNavigate();
    return <button onClick={() => navigate("/chat/B")}>switch chat</button>;
  }
  const view = render(
    <ConsoleRouter>
      <Switch />
      <ApprovalProvider>
        <ConversationRoute />
      </ApprovalProvider>
    </ConsoleRouter>,
  );
  try {
    const previous = await screen.findByTestId("next-target");
    const button = screen.getByText("switch chat");
    act(() => {
      flushSync(() => button.click());
      expect(window.location.pathname).toBe("/chat/B");
      expect(previous).not.toBeInTheDocument();
    });
    expect(screen.queryByTestId("next-target")).toBeNull();
  } finally {
    view.unmount();
    window.history.replaceState({}, "", "/");
  }
});
it("starts an independent draft and handles repeated sidebar new-chat requests", async () => {
  const resolve = vi.spyOn(chatApi, "resolveChat");
  renderRoute();
  await screen.findByTestId("next-target");
  const first = probe.props!.target;
  act(() => window.dispatchEvent(new Event("qwenpaw:sidebar-new-chat")));
  await waitFor(() => expect(probe.props!.target).not.toEqual(first));
  expect(probe.props!.target).toMatchObject({ kind: "new", agentId: "A" });
  expect(resolve).not.toHaveBeenCalled();
});
it("imports a root q link only after the input accepts it, preserving draft identity and other URL fields", async () => {
  const resolve = vi.spyOn(chatApi, "resolveChat");
  const view = renderRoute("/chat?q=hello%0Aworld&keep=yes#section");
  try {
    await screen.findByTestId("next-target");
    expect(probe.props!.initialText).toBe("hello\nworld");
    expect(screen.getByTestId("location")).toHaveTextContent("q=hello");
    const target = probe.props!.target;
    act(() => probe.props!.onInitialTextAccepted!());
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/chat?keep=yes#section",
      ),
    );
    expect(screen.getByTestId("location")).not.toHaveTextContent("q=");
    expect(probe.props!.initialText).toBeUndefined();
    expect(probe.props!.target).toEqual(target);
    expect(probe.mount).toHaveBeenCalledTimes(1);
    expect(resolve).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it("cancels a slow switch and ignores its late resolution", async () => {
  function Switch() {
    const go = useNavigate();
    return <button onClick={() => go("/chat/chat-B")}>switch to B</button>;
  }
  let finish!: () => void;
  vi.spyOn(chatApi, "resolveChat").mockImplementation(async (id) => {
    if (id === "chat-B")
      await new Promise<void>((done) => {
        finish = done;
      });
    return { agent_id: "A", chat: { ...chat, id } };
  });
  const view = renderRoute("/chat/chat-A", <Switch />);
  await screen.findByTestId("next-target");
  fireEvent.click(screen.getByText("switch to B"));
  await screen.findByText(/Opening chat-B|正在打开.*chat-B/);
  expect(screen.queryByTestId("next-target")).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("common.cancel") }),
  );
  await screen.findByTestId("next-target");
  await act(async () => finish());
  expect(screen.getByTestId("next-target")).toHaveTextContent("chat-A");
  view.unmount();
});

it("respects an existing draft when opening a chat with metadata", async () => {
  const key = "qwenpaw_chat_input_draft_A_chat-A";
  localStorage.setItem(
    key,
    JSON.stringify({ value: "keep", selectionStart: 4, selectionEnd: 4 }),
  );
  vi.spyOn(chatApi, "resolveChat").mockResolvedValue({
    agent_id: "A",
    chat: { ...chat, meta: { prefill_text: "skip this" } },
  });
  const view = renderRoute("/chat/chat-A");
  try {
    await screen.findByTestId("next-target");
    expect(probe.props?.initialText).toBeUndefined();
    expect(localStorage.getItem(key)).toContain("keep");
  } finally {
    localStorage.removeItem(key);
    view.unmount();
  }
});

it("accepts metadata once for the canonical chat", async () => {
  localStorage.clear();
  vi.spyOn(chatApi, "resolveChat").mockResolvedValue({
    agent_id: "A",
    chat: { ...chat, meta: { prefill_text: "check this" } },
  });
  const first = renderRoute("/chat/chat-A");
  await screen.findByTestId("next-target");
  expect(probe.props?.initialText).toBe("check this");
  act(() => probe.props?.onInitialTextAccepted?.());
  first.unmount();
  const second = renderRoute("/chat/chat-A");
  await screen.findByTestId("next-target");
  expect(probe.props?.initialText).toBeUndefined();
  second.unmount();
  localStorage.clear();
});
it("discards pending linked text when the sidebar requests a blank draft", async () => {
  const view = renderRoute("/chat?q=previous&keep=yes#section");
  try {
    await screen.findByTestId("next-target");
    const pending = probe.props!;
    expect(pending.initialText).toBe("previous");
    act(() => window.dispatchEvent(new Event("qwenpaw:sidebar-new-chat")));
    await waitFor(() =>
      expect(probe.props!.target).not.toEqual(pending.target),
    );
    const blank = probe.props!.target;
    expect(blank.kind).toBe("new");
    expect(probe.props!.initialText).toBeUndefined();
    expect(screen.getByTestId("location").textContent).toBe(
      "/chat?keep=yes#section",
    );
    act(() => {
      pending.onInitialTextAccepted!();
      pending.onCreated!(chat);
      pending.onForked!(chat);
    });
    expect(probe.props!.target).toEqual(blank);
    expect(screen.getByTestId("location").textContent).toBe(
      "/chat?keep=yes#section",
    );
    expect(useAgentStore.getState().getLastChatId("A")).toBeFalsy();
  } finally {
    view.unmount();
  }
});
it("does not import q text into an existing conversation", async () => {
  vi.spyOn(chatApi, "resolveChat").mockResolvedValue({ agent_id: "A", chat });
  const view = renderRoute("/chat/chat-A?q=leave-alone");
  try {
    await screen.findByTestId("next-target");
    expect(probe.props!.initialText).toBeUndefined();
    act(() => probe.props!.onInitialTextAccepted!());
    expect(screen.getByTestId("location")).toHaveTextContent("q=leave-alone");
  } finally {
    view.unmount();
  }
});
it("rejects a departed link's acknowledgement and preserves the current draft on an empty q link", async () => {
  function Links() {
    const navigate = useNavigate();
    return (
      <>
        <button onClick={() => navigate("/chat?q=second")}>Second link</button>
        <button onClick={() => navigate("/chat?q=%20%0A")}>Empty link</button>
      </>
    );
  }
  const view = renderRoute("/chat?q=first", <Links />);
  try {
    await screen.findByTestId("next-target");
    const first = probe.props!;
    fireEvent.click(screen.getByRole("button", { name: "Second link" }));
    await waitFor(() => expect(probe.props!.initialText).toBe("second"));
    expect(probe.props!.target).not.toEqual(first.target);
    act(() => first.onInitialTextAccepted!());
    expect(screen.getByTestId("location")).toHaveTextContent("q=second");
    const second = probe.props!.target;
    act(() => probe.props!.onInitialTextAccepted!());
    await waitFor(() =>
      expect(screen.getByTestId("location")).not.toHaveTextContent("q="),
    );
    fireEvent.click(screen.getByRole("button", { name: "Empty link" }));
    await waitFor(() =>
      expect(screen.getByTestId("location")).not.toHaveTextContent("q="),
    );
    expect(probe.props!.target).toEqual(second);
    expect(probe.props!.initialText).toBeUndefined();
  } finally {
    view.unmount();
  }
});
it("replaces a resolved alias without leaving it in browser history", async () => {
  const resolve = vi.spyOn(chatApi, "resolveChat").mockResolvedValue({
    agent_id: "A",
    chat: { ...chat, id: "chat/A" },
  });
  function Back() {
    const navigate = useNavigate();
    const location = useLocation();
    return (
      <button onClick={() => navigate(-1)}>
        {location.state?.from ?? "back"}
      </button>
    );
  }
  render(
    <MemoryRouter
      initialEntries={[
        "/chat",
        {
          pathname: "/chat/runtime",
          search: "?keep=1",
          hash: "#anchor",
          state: { from: "sidebar" },
        },
      ]}
    >
      <Location />
      <Back />
      <ApprovalProvider>
        <ConversationRoute />
      </ApprovalProvider>
    </MemoryRouter>,
  );
  await screen.findByTestId("next-target");
  expect(screen.getByTestId("location").textContent).toBe(
    "/chat/chat%2FA?keep=1#anchor",
  );
  expect(probe.mount).toHaveBeenCalledTimes(1);
  expect(resolve).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "sidebar" }));
  await waitFor(() =>
    expect(screen.getByTestId("location").textContent).toBe("/chat"),
  );
  expect(resolve).toHaveBeenCalledOnce();
});
it("checks and switches the confirmed chat even if the old alias changes owners", async () => {
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockResolvedValueOnce({ agent_id: "A", chat })
    .mockResolvedValue({ agent_id: "A", chat: { ...chat, id: "sibling" } });
  const status = vi
    .spyOn(chatApi, "getChatStatus")
    .mockResolvedValue({ status: "idle" });
  renderRoute("/chat/runtime");
  await screen.findByTestId("next-target");
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
  );
  await screen.findByText("legacy page");
  expect(screen.queryByTestId("next-target")).toBeNull();
  expect(screen.getByTestId("location").textContent).toBe("/chat/chat-A");
  expect(resolve).toHaveBeenCalledOnce();
  expect(status).toHaveBeenCalledWith(
    "chat-A",
    expect.objectContaining({ agentId: "A" }),
  );
});
it("synchronizes deep-link ownership without resolving or mounting the next page twice", async () => {
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockResolvedValue({ agent_id: "B", chat });
  renderRoute("/chat/runtime?approval=pending-id&agent=%20hint-agent%20");
  await screen.findByTestId("next-target");
  expect(useAgentStore.getState().selectedAgent).toBe("B");
  expect(probe.props!.target).toMatchObject({
    kind: "chat",
    session: { agentId: "B", chatId: "chat-A" },
  });
  expect(probe.mount).toHaveBeenCalledTimes(1);
  expect(probe.props!.approvalRequestId).toBe("pending-id");
  expect(probe.props!.approvalFocusKey).toBeTruthy();
  expect(screen.getByTestId("location").textContent).toBe(
    "/chat/chat-A?approval=pending-id&agent=%20hint-agent%20",
  );
  expect(resolve).toHaveBeenCalledTimes(1);
  expect(resolve).toHaveBeenCalledWith(
    "runtime",
    expect.objectContaining({ currentAgentId: "hint-agent" }),
  );
});
it.each(["/chat", "/chat?agent=A", "/chat/new?agent=A"])(
  "adopts a created chat from %s without a remount and resolves a fork independently",
  async (path) => {
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockResolvedValue({ agent_id: "A", chat: { ...chat, id: "fork" } });
    const refresh = vi.fn();
    window.addEventListener(SESSION_LIST_REFRESH_EVENT, refresh);
    const view = renderRoute(path);
    try {
      await screen.findByTestId("next-target");
      act(() => probe.props!.onCreated!(chat));
      await waitFor(() =>
        expect(screen.getByTestId("location")).toHaveTextContent(
          "/chat/chat-A",
        ),
      );
      expect(resolve).not.toHaveBeenCalled();
      expect(probe.mount).toHaveBeenCalledTimes(1);
      expect(probe.props!.target).toMatchObject({
        kind: "chat",
        session: { chatId: "chat-A" },
      });
      expect(refresh).toHaveBeenCalledTimes(1);
      act(() => probe.props!.onForked!({ ...chat, id: "fork" }));
      await waitFor(() =>
        expect(probe.props!.target).toMatchObject({
          kind: "chat",
          session: { chatId: "fork" },
        }),
      );
      expect(refresh).toHaveBeenCalledTimes(2);
      expect(resolve).toHaveBeenCalledTimes(1);
    } finally {
      view.unmount();
      window.removeEventListener(SESSION_LIST_REFRESH_EVENT, refresh);
    }
  },
);
it("restores the selected agent's own last chat instead of reopening the previous agent's route", async () => {
  vi.spyOn(chatApi, "resolveChat").mockImplementation(async (id) => ({
    agent_id: id === "chat-B" ? "B" : "A",
    chat: { ...chat, id },
  }));
  useAgentStore.setState({ lastChatIdByAgent: { B: "chat-B" } });
  renderRoute("/chat/chat-A");
  await screen.findByTestId("next-target");
  act(() => useAgentStore.getState().setSelectedAgent("B"));
  await waitFor(() =>
    expect(probe.props!.target).toMatchObject({
      kind: "chat",
      session: { agentId: "B", chatId: "chat-B" },
    }),
  );
  expect(screen.getByTestId("location")).toHaveTextContent("/chat/chat-B");
  expect(chatApi.resolveChat).not.toHaveBeenCalledWith(
    "chat-A",
    expect.objectContaining({ currentAgentId: "B" }),
  );
});
it("offers retry and a new chat when the route is missing", async () => {
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockRejectedValueOnce(new ApiError(404, "missing"))
    .mockResolvedValueOnce({ agent_id: "A", chat });
  renderRoute("/chat/chat-A");
  await screen.findByText(i18n.t("chat.conversationNotFound"));
  expect(screen.queryByTestId("next-target")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /重试|retry/i }));
  await screen.findByTestId("next-target");
  expect(resolve).toHaveBeenCalledTimes(2);
});
it("explains an ambiguous runtime link and opens only a confirmed chat on retry", async () => {
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockRejectedValueOnce(new ApiError(409, "ambiguous"))
    .mockResolvedValueOnce({ agent_id: "A", chat });
  renderRoute("/chat/runtime");
  await screen.findByText(i18n.t("chat.routeAmbiguous"));
  expect(probe.mount).not.toHaveBeenCalled();
  expect(useAgentStore.getState().lastChatIdByAgent).toEqual({});
  expect(screen.getByTestId("location")).toHaveTextContent("/chat/runtime");
  fireEvent.click(screen.getByRole("button", { name: /重试|retry/i }));
  await screen.findByTestId("next-target");
  expect(probe.props!.target).toMatchObject({
    kind: "chat",
    session: { chatId: "chat-A", runtimeSessionId: "runtime" },
  });
  expect(resolve).toHaveBeenCalledTimes(2);
});
it.each([404, 409])(
  "returns an unavailable approval link to the inbox for status %s",
  async (status) => {
    vi.spyOn(chatApi, "resolveChat").mockRejectedValue(
      new ApiError(status, "unavailable"),
    );
    const view = renderRoute("/chat/runtime?approval=request&agent=owner");
    try {
      await waitFor(() =>
        expect(screen.getByTestId("location")).toHaveTextContent(
          "/inbox?tab=approvals",
        ),
      );
    } finally {
      view.unmount();
    }
  },
);
it("keeps a transient approval-link resolution failure retryable on the current route", async () => {
  vi.spyOn(chatApi, "resolveChat").mockRejectedValue(
    new ApiError(503, "offline"),
  );
  const view = renderRoute("/chat/runtime?approval=request");
  try {
    await screen.findByRole("button", { name: /重试|retry/i });
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/chat/runtime?approval=request",
    );
  } finally {
    view.unmount();
  }
});
it("does not switch from an idle legacy composer while resolving a saved chat link", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  let resolve!: (value: { agent_id: string; chat: ChatSpec }) => void;
  const resolution = vi.spyOn(chatApi, "resolveChat").mockReturnValue(
    new Promise((done) => {
      resolve = done;
    }),
  );
  const status = vi.spyOn(chatApi, "getChatStatus");
  const view = renderRoute("/chat/runtime");
  try {
    await screen.findByText("legacy page");
    expect(resolution).toHaveBeenCalledOnce();
    await act(async () =>
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.switchNext") }),
      ),
    );
    expect(
      screen.getByText(i18n.t("chat.versionSwitch.session-transition")),
    ).toBeVisible();
    await act(async () => resolve({ agent_id: "A", chat }));
    expect(screen.getByText("legacy page")).toBeVisible();
    expect(
      screen.queryByText(i18n.t("chat.versionSwitch.session-transition")),
    ).toBeNull();
    expect(status).not.toHaveBeenCalled();
    expect(probe.mount).not.toHaveBeenCalled();
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBe("legacy");
  } finally {
    view.unmount();
  }
});

it.each(["next", "legacy"])(
  "leaves the pending sidebar request only for the active legacy initializer (%s)",
  async (version) => {
    const key = "qwenpaw_pending_new_chat";
    sessionStorage.setItem(key, "1");
    localStorage.setItem("qwenpaw_conversation_version", version);
    const view = renderRoute();
    try {
      if (version === "next") {
        await screen.findByTestId("next-target");
        expect(sessionStorage.getItem(key)).toBeNull();
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
        );
      }
      await screen.findByText("legacy page");
      expect(sessionStorage.getItem(key)).toBe(version === "next" ? null : "1");
    } finally {
      view.unmount();
      sessionStorage.removeItem(key);
    }
  },
);
it("honors the remembered legacy choice without mounting the next page", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  renderRoute();
  await screen.findByText("legacy page");
  expect(screen.queryByTestId("next-target")).toBeNull();
  expect(probe.mount).not.toHaveBeenCalled();
});

it("ignores creation and fork callbacks after the route has unmounted", async () => {
  const refresh = vi.fn();
  window.addEventListener(SESSION_LIST_REFRESH_EVENT, refresh);
  const view = renderRoute();
  try {
    await screen.findByTestId("next-target");
    const captured = probe.props!;
    view.unmount();
    act(() => {
      captured.onCreated!(chat);
      captured.onForked!(chat);
    });
    expect(refresh).not.toHaveBeenCalled();
    expect(useAgentStore.getState().getLastChatId("A")).toBeUndefined();
  } finally {
    view.unmount();
    window.removeEventListener(SESSION_LIST_REFRESH_EVENT, refresh);
  }
});

it("updates the canonical chat title without accepting runtime aliases or remounting the page", async () => {
  const resolve = vi.spyOn(chatApi, "resolveChat").mockResolvedValue({
    agent_id: "A",
    chat: { ...chat, name: "Creation title" },
  });
  const view = renderRoute("/chat/chat-A");
  try {
    await screen.findByTestId("next-target");
    expect(probe.props?.title).toBe("Creation title");
    act(() =>
      useSessionListStore.setState({
        sessions: [
          {
            id: "other",
            realId: "chat-other",
            sessionId: "chat-A",
            name: "Wrong runtime alias",
            messages: [],
          },
        ],
      }),
    );
    expect(probe.props?.title).toBe("Creation title");
    act(() =>
      useSessionListStore.setState({
        sessions: [
          {
            id: "display",
            realId: "chat-A",
            name: "Backend title",
            messages: [],
          },
        ],
      }),
    );
    expect(probe.props?.title).toBe("Backend title");
    act(() =>
      useSessionListStore.setState({
        sessions: [
          {
            id: "display",
            realId: "chat-A",
            name: "Renamed title",
            messages: [],
          },
        ],
      }),
    );
    expect(probe.props?.title).toBe("Renamed title");
    expect(probe.mount).toHaveBeenCalledTimes(1);
    expect(resolve).toHaveBeenCalledTimes(1);
  } finally {
    view.unmount();
  }
});

it("keeps the product entry and navigation aligned before and after a saved choice", async () => {
  const open = () =>
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <ApprovalProvider>
          <ChatPage />
        </ApprovalProvider>
      </MemoryRouter>,
    );
  expect(getConversationNavigationVersion()).toBe("next");
  const first = open();
  await screen.findByTestId("next-target");
  expect(screen.queryByText("legacy page")).toBeNull();
  first.unmount();
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  try {
    expect(getConversationNavigationVersion()).toBe("legacy");
    open();
    await screen.findByText("legacy page");
    expect(screen.queryByTestId("next-target")).toBeNull();
  } finally {
    localStorage.removeItem("qwenpaw_conversation_version");
  }
});

it("allows legacy to retry failed host resolution without switching or remounting the page", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  const resolution = vi
    .spyOn(chatApi, "resolveChat")
    .mockRejectedValueOnce(new Error("offline"))
    .mockRejectedValueOnce(new Error("still offline"))
    .mockResolvedValue({ agent_id: "A", chat });
  const status = vi.spyOn(chatApi, "getChatStatus");
  const view = renderRoute("/chat/runtime");
  try {
    const original = await screen.findByText("legacy page");
    const trigger = screen.getByRole("button", {
      name: i18n.t("chat.switchNext"),
    });
    const retry = () =>
      screen.findByRole("button", { name: i18n.t("common.retry") });
    fireEvent.click(trigger);
    fireEvent.click(await retry());
    await waitFor(() => expect(resolution).toHaveBeenCalledTimes(2));
    fireEvent.click(await retry());
    await waitFor(() => expect(resolution).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(screen.getByText("legacy page")).toBe(original);
    expect(trigger).toHaveFocus();
    expect(status).not.toHaveBeenCalled();
    expect(probe.mount).not.toHaveBeenCalled();
    expect(localStorage.getItem("qwenpaw_conversation_version")).toBe("legacy");
  } finally {
    view.unmount();
  }
});

it("rechecks the canonical identity after leaving a legacy alias for a draft", async () => {
  localStorage.setItem("qwenpaw_conversation_version", "legacy");
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockResolvedValueOnce({ agent_id: "A", chat })
    .mockRejectedValueOnce(new ApiError(404, "gone"));
  function Navigation() {
    const navigate = useNavigate();
    return (
      <>
        <button onClick={() => navigate("/chat")}>Draft</button>
        <button onClick={() => navigate("/chat/chat-A")}>Return</button>
      </>
    );
  }
  const view = renderRoute("/chat/runtime", <Navigation />);
  try {
    await screen.findByText("legacy page");
    await waitFor(() =>
      expect(useAgentStore.getState().getLastChatId("A")).toBe("chat-A"),
    );
    fireEvent.click(screen.getByText("Draft"));
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/chat$/);
    fireEvent.click(screen.getByText("Return"));
    await waitFor(() => expect(resolve).toHaveBeenCalledTimes(2));
    expect(resolve).toHaveBeenLastCalledWith("chat-A", expect.anything());
    expect(screen.getByText("legacy page")).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchNext") }),
    );
    await screen.findByRole("button", { name: i18n.t("common.retry") });
    expect(probe.mount).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});
