import { StrictMode } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { ConversationNavigation } from "./ConversationNavigation";
import { readHistoryRecords } from "../domain/history";
import type { ChatUserMessagePage } from "../../../api/types/chat";

const scope = { agentId: "A", chatId: "canonical" };
it("adds loaded optimistic users without fetching on deltas and merges their later directory receipts", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce({ items: [], has_more: false })
    .mockResolvedValueOnce({
      items: [
        {
          message_id: "persisted",
          client_message_id: "client",
          anchor: "server-anchor",
          preview: "New question",
          created_at: "",
        },
      ],
      has_more: false,
    });
  const onNavigate = vi.fn().mockResolvedValue(true);
  const props = { scope, source: { readPage }, onNavigate, onCancel: vi.fn() };
  const view = render(<ConversationNavigation {...props} />);
  const user = {
    role: "user",
    content: "New question",
    metadata: { qwenpaw_client_message_id: "client" },
  };
  const records = readHistoryRecords(scope, [user], "live");
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    await waitFor(() =>
      expect(screen.queryByText(i18n.t("chat.loadingUserIndex"))).toBeNull(),
    );
    view.rerender(
      <ConversationNavigation
        {...props}
        records={records}
        activeRowKey={records[0].key}
      />,
    );
    fireEvent.click(screen.getByText("New question"));
    await waitFor(() =>
      expect(onNavigate).toHaveBeenCalledWith(
        expect.objectContaining({
          rowKey: records[0].key,
          clientMessageId: "client",
          messageId: undefined,
        }),
      ),
    );
    view.rerender(
      <ConversationNavigation
        {...props}
        records={[
          ...records,
          ...readHistoryRecords(
            scope,
            [{ role: "assistant", content: "delta" }],
            "delta",
          ),
        ]}
      />,
    );
    expect(readPage).toHaveBeenCalledTimes(1);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    await waitFor(() => expect(readPage).toHaveBeenCalledTimes(2));
    expect(screen.getAllByText("New question")).toHaveLength(1);
    fireEvent.click(screen.getByText("New question"));
    await waitFor(() =>
      expect(onNavigate).toHaveBeenLastCalledWith(
        expect.objectContaining({
          messageId: "persisted",
          anchor: "server-anchor",
          rowKey: records[0].key,
        }),
      ),
    );
  } finally {
    view.unmount();
  }
});

const page = (ids: string[], before?: string): ChatUserMessagePage => ({
  items: ids.map((id) => ({
    message_id: id,
    anchor: `anchor-${id}`,
    preview: `Question ${id}`,
    created_at: "",
  })),
  snapshot: "s",
  has_more: Boolean(before),
  next_before: before,
});

it("follows reading-position updates without reloading the index and drops feedback after a gesture", async () => {
  const readPage = vi.fn().mockResolvedValue(page(["a", "b"]));
  const source = { readPage };
  let finish!: (found: boolean) => void;
  const onNavigate = vi.fn(
    () =>
      new Promise<boolean>((resolve) => {
        finish = resolve;
      }),
  );
  const onCancel = vi.fn();
  const props = { scope, source, onNavigate, onCancel };
  const view = render(
    <ConversationNavigation {...props} activeMessageId="b" />,
  );
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    expect(
      await screen.findByRole("button", { name: "Question b" }),
    ).toHaveAttribute("aria-current", "true");
    view.rerender(<ConversationNavigation {...props} activeMessageId="a" />);
    expect(screen.getByRole("button", { name: "Question a" })).toHaveAttribute(
      "aria-current",
      "true",
    );
    fireEvent.click(screen.getByText("Question b"));
    expect(screen.getByText(i18n.t("chat.cancelLocate"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Question b" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    view.rerender(
      <ConversationNavigation
        {...props}
        activeMessageId="a"
        interactionVersion={1}
      />,
    );
    expect(screen.queryByText(i18n.t("chat.cancelLocate"))).toBeNull();
    await act(async () => finish(false));
    expect(screen.queryByText(i18n.t("chat.userNotLocated"))).toBeNull();
    expect(readPage).toHaveBeenCalledTimes(1);
  } finally {
    view.unmount();
  }
});

it("loads on open in StrictMode, pages previous entries and navigates through explicit index identities", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockResolvedValueOnce(page(["a"]));
  const onNavigate = vi.fn().mockResolvedValue(true);
  const onCancel = vi.fn();
  const view = render(
    <StrictMode>
      <ConversationNavigation
        scope={scope}
        source={{ readPage }}
        onNavigate={onNavigate}
        onCancel={onCancel}
      />
    </StrictMode>,
  );
  try {
    expect(readPage).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    await screen.findByRole("button", { name: "Question b" });
    expect(readPage.mock.calls[0][0]).toEqual(scope);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.previousUser") }),
    );
    await waitFor(() =>
      expect(onNavigate).toHaveBeenCalledWith(
        expect.objectContaining({ messageId: "a", anchor: "anchor-a" }),
      ),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.nextUser") }),
    );
    await waitFor(() =>
      expect(onNavigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ messageId: "b" }),
      ),
    );
  } finally {
    view.unmount();
  }
});

it("cancels pending selection, ignores its late result, and aborts old-scope directory reads", async () => {
  let finish!: (found: boolean) => void;
  const onNavigate = vi.fn(
    () =>
      new Promise<boolean>((resolve) => {
        finish = resolve;
      }),
  );
  const onCancel = vi.fn();
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["a"]))
    .mockReturnValue(new Promise(() => {}));
  const source = { readPage };
  const view = render(
    <ConversationNavigation
      scope={scope}
      source={source}
      onNavigate={onNavigate}
      onCancel={onCancel}
    />,
  );
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    fireEvent.click(await screen.findByText("Question a"));
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.cancelLocate") }),
    );
    await act(async () => finish(false));
    expect(screen.queryByText(i18n.t("chat.userNotLocated"))).toBeNull();
    expect(onCancel).toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    await waitFor(() => expect(readPage).toHaveBeenCalledTimes(2));
    view.rerender(
      <ConversationNavigation
        scope={{ agentId: "B", chatId: "other" }}
        source={source}
        onNavigate={onNavigate}
        onCancel={onCancel}
      />,
    );
    expect(readPage.mock.calls[1][1].aborted).toBe(true);
    expect(screen.queryByText("Question a")).toBeNull();
    expect(readPage).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
  }
});

it("closes the directory with Escape and restores focus without changing navigation", async () => {
  const readPage = vi.fn().mockResolvedValue({
    items: [
      {
        message_id: "one",
        preview: "Question",
        created_at: "",
        anchor: "one",
      },
    ],
    has_more: false,
  });
  const onNavigate = vi.fn();
  const view = render(
    <ConversationNavigation
      scope={scope}
      source={{ readPage }}
      onNavigate={onNavigate}
      onCancel={vi.fn()}
    />,
  );
  try {
    const trigger = screen.getByRole("button", {
      name: i18n.t("chat.userDirectory"),
    });
    fireEvent.click(trigger);
    const item = await screen.findByRole("button", { name: "Question" });
    const panel = document.getElementById(
      trigger.getAttribute("aria-controls")!,
    );
    expect(panel).toContainElement(item);
    fireEvent.pointerDown(item);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    item.focus();
    fireEvent.keyDown(item, { key: "Escape" });
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Question")).toBeNull();
    expect(onNavigate).not.toHaveBeenCalled();
    fireEvent.click(trigger);
    await screen.findByRole("button", { name: "Question" });
    fireEvent.focusIn(document.body);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(trigger);
    await screen.findByRole("button", { name: "Question" });
    fireEvent.pointerDown(document.body);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(onNavigate).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it("dismisses only the matching compact directory after a successful navigation", async () => {
  const media = window.matchMedia;
  const compact = (query: string) =>
    query === "(max-width: 640px)" ? { matches: true } : media?.(query);
  vi.stubGlobal("matchMedia", compact);
  let resolve!: (found: boolean) => void;
  const onNavigate = vi
    .fn()
    .mockResolvedValueOnce(false)
    .mockImplementationOnce(
      () =>
        new Promise<boolean>((done) => {
          resolve = done;
        }),
    )
    .mockResolvedValue(true);
  const readPage = vi.fn().mockResolvedValue({
    items: [
      {
        message_id: "one",
        preview: "Question",
        created_at: "",
        anchor: "one",
      },
    ],
    has_more: false,
  });
  const view = render(
    <ConversationNavigation
      scope={scope}
      source={{ readPage }}
      onNavigate={onNavigate}
      onCancel={vi.fn()}
    />,
  );
  try {
    const trigger = screen.getByRole("button", {
      name: i18n.t("chat.userDirectory"),
    });
    fireEvent.click(trigger);
    const item = await screen.findByRole("button", { name: "Question" });
    for (const key of ["chat.previousUser", "chat.nextUser"]) {
      expect(screen.queryByRole("button", { name: i18n.t(key) })).toBeNull();
    }
    fireEvent.click(item);
    await screen.findByText(i18n.t("chat.userNotLocated"));
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(item);
    fireEvent.click(trigger);
    fireEvent.click(trigger);
    const reopened = await screen.findByRole("button", { name: "Question" });
    await act(async () => resolve(true));
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    reopened.focus();
    fireEvent.click(reopened);
    await waitFor(() =>
      expect(trigger).toHaveAttribute("aria-expanded", "false"),
    );
    expect(trigger).toHaveFocus();
  } finally {
    view.unmount();
    vi.unstubAllGlobals();
  }
});

it("does not start a late previous-message navigation after closing the directory", async () => {
  let finish!: (page: ChatUserMessagePage) => void;
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockReturnValueOnce(
      new Promise<ChatUserMessagePage>((done) => {
        finish = done;
      }),
    );
  const onNavigate = vi.fn().mockResolvedValue(true);
  const view = render(
    <ConversationNavigation
      scope={scope}
      source={{ readPage }}
      onNavigate={onNavigate}
      onCancel={vi.fn()}
    />,
  );
  try {
    const trigger = screen.getByRole("button", {
      name: i18n.t("chat.userDirectory"),
    });
    fireEvent.click(trigger);
    await screen.findByText("Question b");
    const prev = screen.getByRole("button", {
      name: i18n.t("chat.previousUser"),
    });
    prev.focus();
    fireEvent.click(prev);
    expect(readPage).toHaveBeenCalledTimes(2);
    expect(prev).toHaveFocus();
    fireEvent.keyDown(prev, { key: "Escape" });
    expect(trigger).toHaveFocus();
    await act(async () => finish(page(["a"])));
    expect(onNavigate).not.toHaveBeenCalled();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  } finally {
    view.unmount();
  }
});

it("keeps the previous command anchored when a loaded row acquires its directory key", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["c"], "older"))
    .mockResolvedValueOnce(page(["a", "b"]));
  const records = readHistoryRecords(
    scope,
    ["b", "c"].map((id) => ({ role: "user", content: "Question " + id, id })),
    "one",
  );
  const onNavigate = vi.fn().mockResolvedValue(true);
  const view = render(
    <ConversationNavigation
      scope={scope}
      source={{ readPage }}
      onNavigate={onNavigate}
      onCancel={vi.fn()}
      records={records}
      activeRowKey={records[0].key}
    />,
  );
  try {
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
    );
    const prev = screen.getByRole("button", {
      name: i18n.t("chat.previousUser"),
    });
    await waitFor(() => expect(prev).toBeEnabled());
    await act(async () => fireEvent.click(prev));
    expect(onNavigate).toHaveBeenCalledWith(
      expect.objectContaining({ messageId: "a", anchor: "anchor-a" }),
    );
  } finally {
    view.unmount();
  }
});

it.each(["older", "retry", "dismiss", "move"] as const)(
  "keeps keyboard access during directory reads and after controls disappear (%s)",
  async (mode) => {
    let finish!: (value: ChatUserMessagePage) => void;
    const readPage = vi.fn();
    if (mode === "retry") readPage.mockRejectedValueOnce(new Error("offline"));
    else readPage.mockResolvedValueOnce(page(["b"], "older"));
    readPage.mockReturnValueOnce(
      new Promise<ChatUserMessagePage>((resolve) => {
        finish = resolve;
      }),
    );
    const onNavigate = vi.fn();
    const view = render(
      <ConversationNavigation
        scope={scope}
        source={{ readPage }}
        onNavigate={onNavigate}
        onCancel={vi.fn()}
      />,
    );
    try {
      const trigger = screen.getByRole("button", {
        name: i18n.t("chat.userDirectory"),
      });
      fireEvent.click(trigger);
      const action = await screen.findByRole("button", {
        name: i18n.t(
          mode === "retry" ? "chat.retryUserIndex" : "chat.olderUserIndex",
        ),
      });
      action.focus();
      fireEvent.click(action);
      expect(action).toHaveFocus();
      expect(action).toHaveAttribute("aria-disabled", "true");
      fireEvent.click(action);
      expect(readPage).toHaveBeenCalledTimes(2);
      if (mode === "dismiss") fireEvent.keyDown(action, { key: "Escape" });
      if (mode === "move")
        screen.getByRole("button", { name: "Question b" }).focus();
      await act(async () => finish(page(["a"])));
      if (mode === "dismiss") expect(trigger).toHaveFocus();
      else if (mode === "move")
        expect(
          screen.getByRole("button", { name: "Question b" }),
        ).toHaveFocus();
      else
        expect(
          screen.getByRole("button", { name: "Question a" }),
        ).toHaveFocus();
      expect(onNavigate).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  },
);

it("hides a single message and probes incomplete history only when needed", async () => {
  const readPage = vi
    .fn()
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({
      items: [
        {
          message_id: "older",
          anchor: "older",
          preview: "Older",
          created_at: "",
        },
      ],
      has_more: false,
    });
  const props = {
    scope,
    source: { readPage },
    onNavigate: vi.fn(),
    onCancel: vi.fn(),
    records: readHistoryRecords(
      scope,
      [{ id: "new", role: "user", content: "New" }],
      "live",
    ),
  };
  const view = render(<ConversationNavigation {...props} incomplete={false} />);
  try {
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(readPage).not.toHaveBeenCalled();
    view.rerender(<ConversationNavigation {...props} incomplete />);
    const trigger = await screen.findByRole("button", {
      name: i18n.t("chat.userDirectory"),
    });
    fireEvent.click(trigger);
    await screen.findByText("Older");
    expect(readPage).toHaveBeenCalledTimes(2);
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  } finally {
    view.unmount();
  }
});

it("jumps without opening the floating directory and shows indexed times on demand", async () => {
  const data = page(["a", "b"]);
  data.items[0].created_at = "2026-12-22T10:00:00Z";
  const readPage = vi.fn().mockResolvedValue(data);
  const onNavigate = vi.fn().mockResolvedValue(true);
  const records = readHistoryRecords(
    scope,
    ["a", "b"].map((id) => ({ id, role: "user", content: `Question ${id}` })),
    "live",
  );
  const view = render(
    <ConversationNavigation
      scope={scope}
      source={{ readPage }}
      records={records}
      incomplete={false}
      onNavigate={onNavigate}
      onCancel={vi.fn()}
    />,
  );
  try {
    const directory = screen.getByRole("button", {
      name: i18n.t("chat.userDirectory"),
    });
    expect(directory).toHaveTextContent("2");
    const previous = screen.getByRole("button", {
      name: i18n.t("chat.previousUser"),
    });
    expect(
      screen.getByRole("button", { name: i18n.t("chat.nextUser") }),
    ).toBeDisabled();
    fireEvent.click(previous);
    await waitFor(() => expect(previous).toBeDisabled());
    expect(onNavigate).toHaveBeenCalledWith(
      expect.objectContaining({ messageId: "a" }),
    );
    expect(directory).toHaveAttribute("aria-expanded", "false");
    expect(readPage).not.toHaveBeenCalled();
    fireEvent.click(directory);
    await waitFor(() =>
      expect(view.container.querySelector("time")).toHaveAttribute(
        "datetime",
        data.items[0].created_at,
      ),
    );
  } finally {
    view.unmount();
  }
});
