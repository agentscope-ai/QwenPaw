import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "../../../api/request";
import { createSdkSessionAdapter } from "../sdkSessionAdapter";
import {
  ChatSessionTransition,
  ReadyChatWelcome,
} from "./ChatSessionTransition";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

beforeEach(() => {
  vi.restoreAllMocks();
});

it("keeps the SDK surface inert and suppresses welcome until ready", async () => {
  const session = { id: "target", name: "target", messages: [] };
  const adapter = createSdkSessionAdapter({
    getSession: async () => session,
    getSessionList: async () => [],
    updateSession: async () => [],
    removeSession: async () => [],
    createSession: async () => ({ session, sessions: [session] }),
  });
  render(
    <ChatSessionTransition
      adapter={adapter}
      sessionId="target"
      onRetry={vi.fn()}
    >
      <div>Previous conversation</div>
      <ReadyChatWelcome adapter={adapter} sessionId="target">
        <div>Welcome</div>
      </ReadyChatWelcome>
    </ChatSessionTransition>,
  );
  const surface = screen.getByText("Previous conversation").parentElement!;
  expect(surface.inert).toBe(true);
  expect(surface).toBeVisible();
  expect(screen.queryByText("Welcome")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("common.loading");
  await act(async () => {
    await adapter.api.getSession("target");
  });
  expect(surface.inert).toBe(false);
  expect(screen.getByText("Welcome")).toBeVisible();
  expect(screen.queryByRole("status")).toBeNull();
});

function draftAdapter() {
  return createSdkSessionAdapter({
    getSession: async () => undefined,
    getSessionList: async () => [],
    updateSession: async () => [],
    removeSession: async () => [],
    createSession: async () => [],
  });
}

it("keeps the SDK mounted and inert while route ownership is pending", () => {
  const adapter = draftAdapter();
  const view = render(
    <ChatSessionTransition adapter={adapter} pending>
      <div>SDK surface</div>
    </ChatSessionTransition>,
  );
  const surface = screen.getByText("SDK surface").parentElement!;
  expect(surface).toBeVisible();
  expect(surface.inert).toBe(true);
  expect(screen.getByRole("status")).toHaveTextContent("common.loading");

  view.rerender(
    <ChatSessionTransition adapter={adapter}>
      <div>SDK surface</div>
    </ChatSessionTransition>,
  );
  expect(screen.getByText("SDK surface").parentElement).toBe(surface);
  expect(surface.inert).toBe(false);
});

it.each([
  [new ApiError(409, "Ambiguous Chat"), "chat.routeAmbiguous"],
  [new Error("Network error"), "chat.historyLoadFailed"],
])("shows a route error and an interactive retry action (%s)", (error, key) => {
  const retry = vi.fn();
  render(
    <ChatSessionTransition
      adapter={draftAdapter()}
      error={error}
      onRetry={retry}
    >
      <div>SDK surface</div>
    </ChatSessionTransition>,
  );

  expect(screen.getByText("SDK surface")).toBeVisible();
  expect(screen.getByText("SDK surface").parentElement?.inert).toBe(true);
  expect(screen.getByRole("alert")).toHaveTextContent(key as string);
  fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
  expect(retry).toHaveBeenCalledOnce();
});

it("offers an inline empty state without a dialog after navigating to a missing conversation", async () => {
  render(
    <ChatSessionTransition
      adapter={draftAdapter()}
      sessionId="missing"
      error={new ApiError(404, "missing")}
      onRetry={vi.fn()}
    >
      <div>SDK surface</div>
    </ChatSessionTransition>,
  );
  const newChat = vi.fn();
  window.addEventListener("qwenpaw:sidebar-new-chat", newChat);
  try {
    const alert = screen.getByRole("alert");
    expect(
      within(alert).getByRole("heading", { name: "chat.routeNotFoundTitle" }),
    ).toBeVisible();
    expect(alert).toHaveTextContent("chat.routeNotFoundDescription");
    expect(alert.querySelector("svg")).toHaveClass("lucide-message-square");
    expect(within(alert).getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "common.retry" })).toBeNull();
    expect(screen.getByText("SDK surface").parentElement).toHaveAttribute(
      "aria-hidden",
      "true",
    );
    fireEvent.click(
      within(alert).getByRole("button", { name: "chat.newTask" }),
    );
    expect(newChat).toHaveBeenCalledOnce();
  } finally {
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChat);
  }
});

it.each(["escape", "surface"])(
  "does not start a task on %s and restores the mounted SDK when the route changes",
  (entry) => {
    const adapter = draftAdapter();
    const view = render(
      <ChatSessionTransition
        adapter={adapter}
        sessionId="missing"
        error={new ApiError(404, "missing")}
        onRetry={vi.fn()}
      >
        <div>SDK surface</div>
      </ChatSessionTransition>,
    );
    const alert = screen.getByRole("alert");
    expect(
      within(alert).getByRole("heading", { name: "chat.routeNotFoundTitle" }),
    ).toBeVisible();
    const surface = screen.getByText("SDK surface").parentElement!;
    expect(surface.inert).toBe(true);
    expect(surface).toHaveAttribute("aria-hidden", "true");
    expect(screen.queryByRole("dialog")).toBeNull();
    const newChat = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChat);
    try {
      if (entry === "escape") {
        fireEvent.keyDown(alert, { key: "Escape", keyCode: 27 });
      } else {
        fireEvent.click(alert);
      }
      expect(newChat).not.toHaveBeenCalled();
      view.rerender(
        <ChatSessionTransition adapter={adapter}>
          <div>SDK surface</div>
        </ChatSessionTransition>,
      );
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByText("SDK surface").parentElement).toBe(surface);
      expect(surface.inert).toBe(false);
      expect(surface).not.toHaveAttribute("aria-hidden", "true");
    } finally {
      window.removeEventListener("qwenpaw:sidebar-new-chat", newChat);
    }
  },
);

it.each([new ApiError(403, "Forbidden"), new Error("network")])(
  "does not show a missing-conversation dialog for non-404 errors (%s)",
  (error) => {
    render(
      <ChatSessionTransition
        adapter={draftAdapter()}
        error={error}
        onRetry={vi.fn()}
      >
        <div>SDK surface</div>
      </ChatSessionTransition>,
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "common.retry" })).toBeEnabled();
  },
);

it("offers retry when the SDK history load rejects", async () => {
  const adapter = draftAdapter();
  const retry = vi.fn();
  render(
    <ChatSessionTransition
      adapter={adapter}
      sessionId="missing"
      onRetry={retry}
    >
      <div>SDK surface</div>
    </ChatSessionTransition>,
  );
  await act(async () => {
    await adapter.api.getSession("missing");
  });

  expect(screen.getByRole("alert")).toHaveTextContent("chat.historyLoadFailed");
  fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
  expect(retry).toHaveBeenCalledOnce();
});

it("delegates failed hydration retry without bypassing the SDK loader", async () => {
  const session = { id: "target", name: "target", messages: [] };
  const getSession = vi.fn().mockRejectedValueOnce(new Error("offline"));
  const onRetry = vi.fn();
  const adapter = createSdkSessionAdapter({
    getSession,
    getSessionList: async () => [],
    updateSession: async () => [],
    removeSession: async () => [],
    createSession: async () => ({ session, sessions: [session] }),
  });
  render(
    <ChatSessionTransition
      adapter={adapter}
      sessionId="target"
      onRetry={onRetry}
    >
      <div>Recovered conversation</div>
    </ChatSessionTransition>,
  );

  await act(async () => {
    await expect(adapter.api.getSession("target")).rejects.toThrow("offline");
  });

  const surface = screen.getByText("Recovered conversation").parentElement!;
  expect(surface.inert).toBe(true);
  expect(surface).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("chat.historyLoadFailed");

  fireEvent.click(screen.getByRole("button", { name: "common.retry" }));

  expect(onRetry).toHaveBeenCalledOnce();
  expect(getSession).toHaveBeenCalledOnce();
  expect(surface.inert).toBe(true);
  expect(surface).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("chat.historyLoadFailed");
});
