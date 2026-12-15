import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import {
  MemoryRouter,
  useLocation,
  useNavigate,
  useNavigationType,
} from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatHistory, ChatSpec } from "../../api/types";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { useAgentStore } from "../../stores/agentStore";
import ChatRouteGate from "./ChatRouteGate";
import { prefetchChatHistory } from "./chatRoutePrefetch";
import sessionApi from "./sessionApi";
import en from "../../locales/en.json";
import id from "../../locales/id.json";
import ja from "../../locales/ja.json";
import ptBR from "../../locales/pt-BR.json";
import ru from "../../locales/ru.json";
import viLocale from "../../locales/vi.json";
import zh from "../../locales/zh.json";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("./index", () => ({
  default: () => <div>Chat page</div>,
}));

vi.mock("./sessionApi", () => ({
  default: {
    getActiveOwner: vi.fn(() => ({ agentId: "b", generation: 2 })),
    registerResolvedChat: vi.fn(),
  },
}));

vi.mock("./chatRoutePrefetch", () => ({
  prefetchChatHistory: vi.fn(),
}));

const TARGET = "22222222-2222-4222-8222-222222222222";

function chat(status?: ChatSpec["status"]): ChatSpec {
  return {
    id: TARGET,
    name: "Target conversation",
    session_id: `runtime-${TARGET}`,
    user_id: "target-user",
    channel: "console",
    created_at: null,
    updated_at: null,
    status,
  };
}

function history(): ChatHistory {
  return {
    messages: [
      {
        id: "user-1",
        role: "user",
        type: "message",
        content: [{ type: "text", text: "Preview question" }],
      },
      {
        id: "assistant-1",
        role: "assistant",
        type: "message",
        content: [{ type: "text", text: "**Preview answer**" }],
      },
    ],
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function RouteProbe() {
  const location = useLocation();
  const navigationType = useNavigationType();
  return (
    <div data-testid="route">
      {location.pathname}:{navigationType}
    </div>
  );
}

function mount(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <RouteProbe />
      <ChatRouteGate />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
  vi.clearAllMocks();
  sessionStorage.clear();
  useAgentStore.setState({ selectedAgent: "a", lastChatIdByAgent: {} });
  vi.mocked(prefetchChatHistory).mockResolvedValue(history());
});

describe("ChatRouteGate", () => {
  it("resolves a cold link before mounting the Chat page", async () => {
    const pending = deferred<{ agent_id: string; chat: ChatSpec }>();
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockReturnValue(pending.promise);

    mount(`/chat/${TARGET}`);

    expect(screen.getByRole("status")).toBeVisible();
    expect(screen.queryByText("Chat page")).not.toBeInTheDocument();

    await act(async () => {
      pending.resolve({ agent_id: "b", chat: chat() });
    });

    await waitFor(() => expect(screen.getByText("Chat page")).toBeVisible());
    expect(screen.queryByText("Preview answer")).not.toBeInTheDocument();
    expect(resolve).toHaveBeenCalledWith(TARGET, {
      currentAgentId: "a",
      signal: expect.any(AbortSignal),
    });
    expect(useAgentStore.getState().selectedAgent).toBe("b");
    expect(prefetchChatHistory).toHaveBeenCalledWith(
      TARGET,
      "b",
      expect.any(AbortSignal),
    );
    expect(sessionApi.registerResolvedChat).toHaveBeenCalledWith(
      chat(),
      sessionApi.getActiveOwner(),
    );
  });

  it("mounts routes that do not require blocking history resolution", async () => {
    const resolve = vi.spyOn(chatApi, "resolveChat");

    const draft = mount("/chat");

    expect(await screen.findByText("Chat page")).toBeVisible();
    expect(resolve).not.toHaveBeenCalled();
    draft.unmount();
    const pendingHistory = deferred<ChatHistory>();
    resolve.mockResolvedValue({
      agent_id: "a",
      chat: chat("running"),
    });
    vi.mocked(prefetchChatHistory).mockReturnValue(pendingHistory.promise);

    mount(`/chat/${TARGET}`);

    expect(await screen.findByText("Chat page")).toBeVisible();
    expect(screen.queryByText("Preview answer")).not.toBeInTheDocument();
    expect(sessionApi.registerResolvedChat).toHaveBeenCalledWith(
      chat("running"),
      sessionApi.getActiveOwner(),
    );
  });

  it("retries only the current failed route", async () => {
    const next = "33333333-3333-4333-8333-333333333333";
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({ agent_id: "a", chat: chat() });
    function NavigateNext() {
      const navigate = useNavigate();
      return (
        <>
          <button onClick={() => navigate(`/chat/${next}`)}>Next</button>
          <button onClick={() => navigate(`/chat/${TARGET}`)}>Back</button>
        </>
      );
    }
    render(
      <MemoryRouter initialEntries={[`/chat/${TARGET}`]}>
        <NavigateNext />
        <ChatRouteGate />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("alert")).toBeVisible();
    fireEvent.click(screen.getByText("Next"));
    await waitFor(() => expect(screen.getByText("Chat page")).toBeVisible());
    expect(resolve.mock.calls.map(([reference]) => reference)).toEqual([
      TARGET,
      next,
    ]);
    const mountedPage = screen.getByText("Chat page");
    fireEvent.click(screen.getByText("Back"));
    expect(screen.getByText("Chat page")).toBe(mountedPage);
    expect(resolve).toHaveBeenCalledTimes(2);
  });

  it("shows an inline empty state for a missing route without opening a dialog", async () => {
    vi.spyOn(chatApi, "resolveChat").mockRejectedValue(
      new ApiError(404, "Chat not found"),
    );

    mount(`/chat/${TARGET}`);

    const alert = await screen.findByRole("alert");
    expect(
      within(alert).getByRole("heading", { name: "chat.routeNotFoundTitle" }),
    ).toBeVisible();
    expect(alert).toHaveTextContent("chat.routeNotFoundDescription");
    expect(alert.querySelector("svg")).toHaveClass("lucide-message-square");
    expect(within(alert).getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "common.retry" })).toBeNull();
    expect(screen.queryByText("chat.sessionLoadFailed")).toBeNull();
  });

  it.each([
    new ApiError(404, "Chat not found"),
    new ApiError(403, "Forbidden"),
    new Error("Network error"),
  ])(
    "recovers sidebar new-chat events before Chat mounts (%s)",
    async (error) => {
      vi.spyOn(chatApi, "resolveChat").mockRejectedValue(error);
      mount(`/chat/${TARGET}`);
      await screen.findByRole("alert");

      act(() => {
        window.dispatchEvent(new CustomEvent("qwenpaw:sidebar-new-chat"));
      });

      expect(await screen.findByText("Chat page")).toBeVisible();
      expect(screen.getByTestId("route")).toHaveTextContent("/chat:REPLACE");
      expect(sessionStorage.getItem("qwenpaw_pending_new_chat")).toBe("1");
    },
  );

  it("opens a new task from the inline empty state in the same tab", async () => {
    vi.spyOn(chatApi, "resolveChat").mockRejectedValue(
      new ApiError(404, "missing"),
    );
    const open = vi.spyOn(window, "open");
    mount(`/chat/${TARGET}`);

    const alert = await screen.findByRole("alert");
    expect(
      within(alert).getByRole("heading", { name: "chat.routeNotFoundTitle" }),
    ).toBeVisible();
    expect(alert).toHaveTextContent("chat.routeNotFoundDescription");
    expect(within(alert).getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "common.retry" })).toBeNull();
    fireEvent.click(
      within(alert).getByRole("button", { name: "chat.newTask" }),
    );

    expect(await screen.findByText("Chat page")).toBeVisible();
    expect(screen.getByTestId("route")).toHaveTextContent("/chat:REPLACE");
    expect(sessionStorage.getItem("qwenpaw_pending_new_chat")).toBe("1");
    expect(open).not.toHaveBeenCalled();
  });

  it.each(["escape", "surface"])(
    "keeps the empty state available without navigating on %s",
    async (entry) => {
      const resolve = vi
        .spyOn(chatApi, "resolveChat")
        .mockRejectedValue(new ApiError(404, "missing"));
      mount(`/chat/${TARGET}`);
      const alert = await screen.findByRole("alert");
      expect(
        within(alert).getByRole("heading", { name: "chat.routeNotFoundTitle" }),
      ).toBeVisible();
      expect(screen.queryByRole("dialog")).toBeNull();

      if (entry === "escape") {
        fireEvent.keyDown(alert, { key: "Escape", keyCode: 27 });
      } else {
        fireEvent.click(alert);
      }

      expect(screen.getByTestId("route")).toHaveTextContent(
        `/chat/${TARGET}:POP`,
      );
      expect(sessionStorage.getItem("qwenpaw_pending_new_chat")).toBeNull();
      expect(
        within(alert).getByRole("button", { name: "chat.newTask" }),
      ).toBeEnabled();
      expect(resolve).toHaveBeenCalledOnce();
    },
  );

  it("allows opening an existing conversation from a missing-route empty state", async () => {
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockRejectedValueOnce(new ApiError(404, "missing"))
      .mockResolvedValueOnce({ agent_id: "a", chat: chat() });
    function OpenHistory() {
      const navigate = useNavigate();
      return (
        <button onClick={() => navigate(`/chat/${TARGET}`)}>
          Open history
        </button>
      );
    }
    render(
      <MemoryRouter initialEntries={["/chat/missing"]}>
        <OpenHistory />
        <ChatRouteGate />
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: "chat.routeNotFoundTitle" });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open history" }));
    expect(await screen.findByText("Chat page")).toBeVisible();
    expect(resolve.mock.calls.map(([reference]) => reference)).toEqual([
      "missing",
      TARGET,
    ]);
  });

  it("aborts route resolution when starting a new task during loading", async () => {
    const pending = deferred<{ agent_id: string; chat: ChatSpec }>();
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockReturnValue(pending.promise);
    mount(`/chat/${TARGET}`);
    const signal = resolve.mock.calls[0][1]?.signal;

    act(() => {
      window.dispatchEvent(new CustomEvent("qwenpaw:sidebar-new-chat"));
    });
    expect(signal?.aborted).toBe(true);
    expect(await screen.findByText("Chat page")).toBeVisible();

    await act(async () => pending.resolve({ agent_id: "b", chat: chat() }));

    expect(useAgentStore.getState().selectedAgent).toBe("a");
    expect(sessionApi.registerResolvedChat).not.toHaveBeenCalled();
    expect(prefetchChatHistory).not.toHaveBeenCalled();
    expect(screen.getByTestId("route")).toHaveTextContent("/chat:REPLACE");
  });

  it("releases fallback event handling once the Chat page mounts", async () => {
    vi.spyOn(chatApi, "resolveChat").mockResolvedValue({
      agent_id: "a",
      chat: chat(),
    });
    mount(`/chat/${TARGET}`);
    await screen.findByText("Chat page");

    act(() => {
      window.dispatchEvent(new CustomEvent("qwenpaw:sidebar-new-chat"));
    });

    expect(screen.getByTestId("route")).toHaveTextContent(
      `/chat/${TARGET}:POP`,
    );
    expect(sessionStorage.getItem("qwenpaw_pending_new_chat")).toBeNull();
  });

  it.each([new ApiError(403, "Forbidden"), new Error("Network error")])(
    "keeps non-404 failures retryable without a missing-conversation dialog (%s)",
    async (error) => {
      const resolve = vi
        .spyOn(chatApi, "resolveChat")
        .mockRejectedValueOnce(error)
        .mockResolvedValueOnce({ agent_id: "a", chat: chat() });
      mount(`/chat/${TARGET}`);
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "chat.sessionLoadFailed",
      );
      expect(screen.queryByRole("dialog")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
      expect(await screen.findByText("Chat page")).toBeVisible();
      expect(resolve).toHaveBeenCalledTimes(2);
    },
  );
});

describe("missing-conversation translations", () => {
  it.each(Object.entries({ en, id, ja, "pt-BR": ptBR, ru, vi: viLocale, zh }))(
    "%s includes the empty-state and recovery copy",
    (_locale, messages) => {
      expect(messages.chat).toHaveProperty(
        "routeNotFoundTitle",
        expect.stringMatching(/\S/),
      );
      expect(messages.chat).toHaveProperty(
        "routeNotFoundDescription",
        expect.stringMatching(/\S/),
      );
      expect(messages.chat.newTask).toMatch(/\S/);
    },
  );
});
