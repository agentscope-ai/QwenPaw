import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import { createRef } from "react";
import { createPortal } from "react-dom";
import {
  ConversationViewport,
  HistoryButton,
  type TimelineHandle,
} from "./ConversationViewport";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { createConversationFork } from "../runtime/creation";
import { chatApi } from "../../../api/modules/chat";
import { createActivityGate } from "../../conversation-host/activityGate";
import { ConversationTimeline } from "./ConversationTimeline";
import { readHistoryRecords } from "../domain/history";
import { executionTurnTimingKey } from "../domain/executionRecord";
import {
  projectConversationRows,
  type ConversationRow,
} from "../domain/conversationRows";
import { copyText } from "../../../utils/clipboard";
vi.mock("react-markdown", { spy: true });
vi.mock("../../../utils/clipboard", () => ({
  copyText: vi.fn().mockResolvedValue(undefined),
}));
const copyOwner = expect.objectContaining({
  signal: expect.any(AbortSignal),
  onSuperseded: expect.any(Function),
});
const scope = { agentId: "agent", chatId: "chat" };
it("skips unchanged request actions during streaming but updates their own row", () => {
  const action = vi.fn(() => <button>Request action</button>);
  const plugin = chatExtensions.addRequestAction("test", {
    id: "request",
    render: action,
  });
  const [request, answer] = readHistoryRecords(
    scope,
    [
      { id: "u", role: "user", content: "question" },
      { id: "a", role: "assistant", content: "first" },
    ],
    "page",
  );
  const timeline = (text: string, user = request) => (
    <ConversationTimeline
      records={[
        user,
        { ...answer, message: { ...answer.message, content: text } },
      ]}
      timingByMessage={{ [answer.key]: { source: "server", durationMs: 10 } }}
    />
  );
  const view = render(timeline("first"));
  try {
    expect(action).toHaveBeenCalled();
    action.mockClear();
    view.rerender(timeline("second"));
    expect(action).not.toHaveBeenCalled();
    expect(screen.getByText("second")).toBeVisible();
    view.rerender(
      timeline("second", {
        ...request,
        message: { ...request.message, content: "updated question" },
      }),
    );
    expect(action).toHaveBeenCalled();
    expect(screen.getByText("updated question")).toBeVisible();
  } finally {
    view.unmount();
    plugin.dispose();
  }
});

it("avoids reparsing unchanged Markdown while the following reply grows", async () => {
  const markdown = vi.mocked((await import("react-markdown")).default);
  const history = "|file|count|\n|---|---|\n|report.csv|2|";
  const timeline = (text: string, table = history) => (
    <ConversationTimeline
      records={readHistoryRecords(
        scope,
        [
          { id: "before", role: "assistant", content: table },
          { id: "request", role: "user", content: "summarize" },
          {
            id: "reply",
            role: "assistant",
            status: "in_progress",
            content: text,
          },
        ],
        "page",
      )}
    />
  );
  try {
    const view = render(timeline("Two"));
    await act(async () => {
      await vi.dynamicImportSettled();
    });
    expect(
      await screen.findByRole("cell", { name: "report.csv" }),
    ).toBeVisible();
    markdown.mockClear();
    view.rerender(timeline("Two entries"));
    expect(screen.getByText("Two entries")).toBeVisible();
    const parsed = markdown.mock.calls.map(([props]) => props.children);
    expect(parsed).toContain("Two entries");
    expect(parsed).not.toContain(history);
    view.rerender(
      timeline("Two entries", history.replace("report.csv", "fixed.csv")),
    );
    expect(screen.getByRole("cell", { name: "fixed.csv" })).toBeVisible();
  } finally {
    markdown.mockClear();
  }
});

it.each([
  { visible: true, direction: "single" },
  { visible: false, direction: "single" },
  { visible: true, direction: "forward" },
  { visible: true, direction: "backward" },
  { visible: false, direction: "backward" },
])(
  "preserves the selected focus cell when streamed columns widen ($direction, visible $visible)",
  async ({ visible, direction }) => {
    const table = "|file|count|tag|\n|---|---|---|\n|a|42|b|";
    const timeline = (content: string) => (
      <ConversationTimeline
        records={readHistoryRecords(
          scope,
          [{ id: "table", role: "assistant", status: "in_progress", content }],
          "page",
        )}
      />
    );
    const view = render(timeline(table));
    const selection = window.getSelection()!;
    try {
      await act(async () => {
        await vi.dynamicImportSettled();
      });
      const cell = await screen.findByRole("cell", { name: "42" });
      const area = screen.getByRole("table").parentElement!;
      area.scrollLeft = 100;
      area.getBoundingClientRect = () => ({ left: 0, right: 300 }) as DOMRect;
      cell.getBoundingClientRect = () => {
        const left =
          (visible ? 250 : 450) +
          (area.querySelectorAll("tbody tr").length - 1) * 280 -
          area.scrollLeft;
        return { left, right: left + 80 } as DOMRect;
      };
      const other = screen.getByRole("cell", { name: "a" }).firstChild!;
      const focus = cell.firstChild!;
      if (direction === "forward")
        selection.setBaseAndExtent(other, 0, focus, 2);
      else if (direction === "backward") {
        const next = screen.getByRole("cell", { name: "b" }).firstChild!;
        selection.setBaseAndExtent(next, 1, focus, 0);
      } else selection.setBaseAndExtent(focus, 2, focus, 0);
      const selected = selection.toString();
      view.rerender(timeline(table + "\n|a much longer file name|43|"));
      expect(selected).toContain("42");
      expect(selection.toString()).toBe(selected);
      expect(selection.focusNode).toBe(focus);
      expect(area.scrollLeft).toBe(visible ? 380 : 100);
    } finally {
      selection.removeAllRanges();
      view.unmount();
    }
  },
);

it("locates an instruction inside a grouped response by its own record key", () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "q", role: "user", content: "question" },
      { id: "a", role: "assistant", content: "before" },
      {
        id: "s",
        role: "user",
        content: "correction",
        metadata: { input_kind: "steer" },
      },
    ],
    "page",
  );
  const ref = createRef<TimelineHandle>();
  render(
    <ConversationViewport ref={ref}>
      <ConversationTimeline records={records} />
    </ConversationViewport>,
  );
  act(() => {
    expect(ref.current?.locate(records[2].key)).toBe(true);
  });
});

it("keeps focus in portaled tool controls when clicking an action", () => {
  const onBlur = vi.fn();
  render(
    <ConversationViewport>
      {createPortal(
        <button onBlur={onBlur}>Extend timeout</button>,
        document.body,
      )}
    </ConversationViewport>,
  );
  const action = screen.getByRole("button", { name: "Extend timeout" });
  action.focus();
  fireEvent.click(action);
  expect(action).toHaveFocus();
  expect(onBlur).not.toHaveBeenCalled();
});

it("preserves the exact backward selection while a reply grows and never reselects rewritten text", async () => {
  const timeline = (text: string, status = "in_progress", target = scope) => (
    <ConversationTimeline
      records={readHistoryRecords(
        target,
        [
          {
            id: "reply",
            role: "assistant",
            status,
            content: "**Result**\n\n" + text,
          },
        ],
        "page",
      )}
    />
  );
  const view = render(timeline("One selected"));
  const selection = window.getSelection()!;
  try {
    await act(async () => {
      await vi.dynamicImportSettled();
    });
    await screen.findByText("Result");
    const node = screen.getByText("One selected").firstChild!;
    selection.setBaseAndExtent(node, 12, node, 4);
    expect(selection.toString()).toBe("selected");
    view.rerender(timeline("One selected phrase"));
    expect(screen.getByText("One selected phrase")).toBeVisible();
    expect(selection.toString()).toBe("selected");
    expect(selection.anchorOffset).toBe(12);
    expect(selection.focusOffset).toBe(4);
    view.rerender(timeline("One selected phrase.", "completed"));
    expect(selection.toString()).toBe("selected");
    view.rerender(timeline("New selected phrase.", "completed"));
    expect(selection.isCollapsed).toBe(true);

    const rewritten = screen.getByText("New selected phrase.").firstChild!;
    selection.setBaseAndExtent(rewritten, 4, rewritten, 12);
    view.rerender(
      timeline("New selected phrase. More", "in_progress", {
        ...scope,
        chatId: "other",
      }),
    );
    expect(selection.isCollapsed).toBe(true);
  } finally {
    selection.removeAllRanges();
    view.unmount();
  }
});

it("marks only the requested direction busy and retries in place", () => {
  const load = vi.fn();
  const panel = (phase: "loading" | "error") =>
    (["older", "newer", "latest"] as const).map((direction) => (
      <HistoryButton
        key={direction}
        direction={direction}
        history={{ phase, operation: "newer" }}
        onClick={load}
      />
    ));
  const view = render(<>{panel("loading")}</>);
  const buttons = screen.getAllByRole("button");
  expect(buttons[1]).toHaveAttribute("aria-busy", "true");
  expect(buttons[1]).toHaveTextContent(i18n.t("common.loading"));
  expect(buttons[0]).not.toHaveAttribute("aria-busy");
  for (const button of buttons) fireEvent.click(button);
  expect(load).not.toHaveBeenCalled();
  view.rerender(<>{panel("error")}</>);
  expect(buttons[1]).toHaveTextContent(i18n.t("common.retry"));
  fireEvent.click(buttons[1]);
  expect(load).toHaveBeenCalledOnce();
});

it("keeps a wheel move that precedes the scroll event during paging", () => {
  const panel = (loading: boolean) => (
    <ConversationViewport loading={loading} onOlder={vi.fn()}>
      history
    </ConversationViewport>
  );
  const view = render(panel(false));
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  Object.defineProperties(scroll, {
    scrollHeight: { value: 1000 },
    clientHeight: { value: 200 },
  });
  scroll.scrollTop = 435;
  fireEvent.scroll(scroll);
  scroll.scrollTop = 0;
  fireEvent.wheel(scroll, { deltaY: -460 });
  view.rerender(panel(true));
  expect(scroll.scrollTop).toBe(0);
});

it("preserves the old window edge when newer messages arrive", () => {
  const panel = (loading: boolean) => (
    <ConversationViewport
      loading={loading}
      history={{
        phase: loading ? "loading" : "ready",
        hasNewer: true,
        records: [],
      }}
    >
      history
    </ConversationViewport>
  );
  const view = render(panel(false));
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  let height = 1000;
  Object.defineProperties(scroll, {
    scrollHeight: { get: () => height },
    clientHeight: { value: 200 },
  });
  scroll.scrollTop = 800;
  fireEvent.scroll(scroll);
  view.rerender(panel(true));
  height += 199;
  view.rerender(panel(false));
  expect(scroll.scrollTop).toBe(800);
});

it("keeps the reading edge when the final empty page removes the button", () => {
  const panel = (canLoadNewer: boolean) => (
    <ConversationViewport
      history={{ phase: "ready", hasNewer: true, canLoadNewer, records: [] }}
    >
      history
      {canLoadNewer && <button>more</button>}
    </ConversationViewport>
  );
  const view = render(panel(true));
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  const content = scroll.firstElementChild as HTMLElement;
  let top = 800;
  Object.defineProperties(scroll, {
    scrollHeight: {
      get: () =>
        Math.max(
          content.querySelector("button") ? 1000 : 904,
          parseFloat(content.style.minHeight) || 0,
        ),
    },
    clientHeight: { value: 200 },
    scrollTop: {
      get: () => Math.min(top, scroll.scrollHeight - 200),
      set: (value: number) => {
        top = value;
      },
    },
  });
  fireEvent.scroll(scroll);
  view.rerender(panel(false));
  expect(scroll.scrollTop).toBe(800);
  scroll.scrollTop = 600;
  fireEvent.scroll(scroll);
  expect(scroll.scrollHeight).toBe(904);
});

it("pages when a wheel reaches the newer threshold before a stream render", () => {
  const onNewer = vi.fn();
  const panel = (text: string) => (
    <ConversationViewport onNewer={onNewer}>{text}</ConversationViewport>
  );
  const view = render(panel("a"));
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  Object.defineProperties(scroll, {
    scrollHeight: { value: 1000 },
    clientHeight: { value: 200 },
  });
  scroll.scrollTop = 500;
  fireEvent.scroll(scroll);
  scroll.scrollTop = 780;
  fireEvent.wheel(scroll, { deltaY: 280 });
  view.rerender(panel("ab"));
  fireEvent.scroll(scroll);
  expect(onNewer).toHaveBeenCalledOnce();
});

it("does not page again on a scroll caused by restoring the viewport", () => {
  const onNewer = vi.fn();
  const panel = (text: string) => (
    <ConversationViewport onNewer={onNewer}>{text}</ConversationViewport>
  );
  const view = render(panel("loading"));
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  Object.defineProperties(scroll, {
    scrollHeight: { value: 1000 },
    clientHeight: { value: 200 },
  });
  view.rerender(panel("loaded"));
  expect(scroll.scrollTop).toBe(800);
  fireEvent.scroll(scroll);
  expect(onNewer).not.toHaveBeenCalled();
  scroll.scrollTop = 500;
  fireEvent.scroll(scroll);
  scroll.scrollTop = 780;
  fireEvent.scroll(scroll);
  expect(onNewer).toHaveBeenCalledTimes(1);
});

it("allows reading a long welcome from the top and resumes following actual messages", () => {
  const panel = (welcome: boolean, text: string) => (
    <ConversationViewport welcome={welcome}>{text}</ConversationViewport>
  );
  const view = render(panel(false, "loading"));
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  Object.defineProperties(scroll, {
    scrollHeight: { value: 1000 },
    clientHeight: { value: 200 },
  });
  scroll.scrollTop = 800;
  view.rerender(panel(true, "welcome"));
  expect(scroll.scrollTop).toBe(0);
  scroll.scrollTop = 120;
  fireEvent.scroll(scroll);
  view.rerender(panel(true, "plugin prompts"));
  expect(scroll.scrollTop).toBe(120);
  const latest = () =>
    screen.queryByRole("button", { name: i18n.t("chat.backToLatest") });
  expect(latest()).toBeNull();
  view.rerender(panel(false, "first reply"));
  expect(scroll.scrollTop).toBe(800);
  scroll.scrollTop = 100;
  fireEvent.scroll(scroll);
  expect(latest()).toBeVisible();
  view.rerender(panel(true, "new task"));
  expect(scroll.scrollTop).toBe(0);
  expect(latest()).toBeNull();
});

it("reclaims the latest button row when a collapsed turn fits the whole viewport", () => {
  const panel = (onLatest?: () => Promise<boolean>) => (
    <ConversationViewport onLatest={onLatest}>
      <details>
        <summary>Steps</summary>Progress
      </details>
      Answer
    </ConversationViewport>
  );
  const view = render(panel());
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  const latest = () =>
    screen.queryByRole("button", { name: i18n.t("chat.backToLatest") });
  let height = 682;
  Object.defineProperty(scroll.parentElement, "clientHeight", { value: 480 });
  Object.defineProperties(scroll, {
    clientHeight: { get: () => (scroll.nextElementSibling ? 444 : 480) },
    scrollHeight: { get: () => Math.max(scroll.clientHeight, height) },
  });
  const summary = screen.getByText("Steps");
  fireEvent.click(summary);
  fireEvent.scroll(scroll);
  expect(latest()).toBeVisible();
  fireEvent.click(summary);
  height = 464;
  view.rerender(panel());
  expect(latest()).toBeNull();
  expect(scroll.scrollTop).toBe(0);
  expect(scroll.clientHeight).toBe(480);
  view.rerender(panel(async () => true));
  expect(latest()).toBeVisible();
});

it("returns latest focus to the final message without moving the scroll position", () => {
  render(
    <ConversationViewport>
      <ConversationTimeline
        records={readHistoryRecords(
          scope,
          [
            { id: "first", role: "user", content: "Question" },
            { id: "last", role: "assistant", content: "Answer" },
          ],
          "page",
        )}
      />
    </ConversationViewport>,
  );
  const scroll = screen.getByRole("region", { name: i18n.t("chat.messages") });
  Object.defineProperties(scroll, {
    scrollHeight: { value: 1000 },
    clientHeight: { value: 200 },
  });
  fireEvent.scroll(scroll);
  const latest = screen.getByRole("button", {
    name: i18n.t("chat.backToLatest"),
  });
  latest.focus();
  fireEvent.click(latest);
  expect(scroll.querySelector('[data-message-id="last"]')).toHaveFocus();
  expect(scroll.scrollTop).toBe(800);
});

it("leaves latest focus with the editor during a delayed history update", () => {
  const panel = (loading: boolean, onLatest?: () => Promise<boolean>) => (
    <>
      <ConversationViewport loading={loading} onLatest={onLatest}>
        <section tabIndex={-1} data-conversation-anchor="last">
          Answer
        </section>
      </ConversationViewport>
      <textarea />
    </>
  );
  const load = vi.fn(async () => true);
  const view = render(panel(false, load));
  const latest = screen.getByRole("button", {
    name: i18n.t("chat.backToLatest"),
  });
  latest.focus();
  view.rerender(panel(true, load));
  expect(latest).toHaveFocus();
  expect(latest).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(latest);
  expect(load).not.toHaveBeenCalled();
  const editor = screen.getByRole("textbox");
  editor.focus();
  view.rerender(panel(false));
  expect(editor).toHaveFocus();
});

it("does not force a delayed return-to-latest scroll after newer reader interaction", async () => {
  let finish!: (ready: boolean) => void;
  const onLatest = vi.fn(
    () =>
      new Promise<boolean>((resolve) => {
        finish = resolve;
      }),
  );
  const view = render(
    <ConversationViewport onLatest={onLatest}>
      <div>history</div>
    </ConversationViewport>,
  );
  try {
    const scroll = screen.getByRole("region", {
      name: i18n.t("chat.messages"),
    });
    Object.defineProperties(scroll, {
      scrollHeight: { value: 1000 },
      clientHeight: { value: 200 },
    });
    scroll.scrollTop = 100;
    fireEvent.scroll(scroll);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.backToLatest") }),
    );
    fireEvent.wheel(scroll);
    scroll.scrollTop = 77;
    fireEvent.scroll(scroll);
    await act(async () => finish(true));
    expect(scroll.scrollTop).toBe(77);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.backToLatest") }),
    );
    await act(async () => finish(true));
    expect(scroll.scrollTop).toBe(800);
  } finally {
    view.unmount();
  }
});

const position = (turn: string, ordinal: number) => ({
  qwenpaw_transcript_position: { turn_id: turn, turn_seq: 1, ordinal },
});
it("keeps soft line breaks in user prose without doubling hard breaks or changing replies", async () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "q", role: "user", content: "first\nsecond  \nthird" },
      { id: "a", role: "assistant", content: "answer\ncontinued" },
    ],
    "page",
  );
  const { container } = render(<ConversationTimeline records={records} />);
  await waitFor(() =>
    expect(container.querySelectorAll("[data-user-text] p br")).toHaveLength(2),
  );
  expect(container.querySelector("[data-kind=response] p br")).toBeNull();
});

it("handles End on the focused message row after mouse selection", () => {
  const { container } = render(
    <ConversationViewport>
      <section tabIndex={-1} data-conversation-anchor="reply">
        selected reply
        <input />
      </section>
    </ConversationViewport>,
  );
  const row = screen.getByText("selected reply");
  row.focus();
  expect(fireEvent.keyDown(row, { key: "End" })).toBe(false);
  expect(
    fireEvent.keyDown(container.querySelector("input")!, { key: "End" }),
  ).toBe(true);
});

it("shows the parent only at the matching response boundary", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "q",
        role: "user",
        content: "question",
        metadata: position("fork", 0),
      },
      {
        id: "a",
        role: "assistant",
        content: "answer",
        metadata: position("fork", 1),
      },
    ],
    "page",
  );
  const view = render(
    <ConversationTimeline
      records={records}
      forkSource={{
        turnId: "fork",
        content: <a href="/chat/parent">parent</a>,
      }}
    />,
  );
  expect(screen.getByText("parent")).toHaveAttribute("href", "/chat/parent");
  view.rerender(
    <ConversationTimeline
      records={records}
      forkSource={{ turnId: "other", content: "parent" }}
    />,
  );
  expect(screen.queryByText("parent")).toBeNull();
});

it("offers copy and fork only after the reply's own turn settles", () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "old-user", role: "user", content: "First question" },
      {
        id: "old-reply",
        role: "assistant",
        content: "Previous answer",
        metadata: position("old", 1),
      },
      {
        id: "active-user",
        role: "user",
        content: "Next question",
        metadata: {
          ...position("run", 0),
          qwenpaw_turn_state: { status: "running" },
        },
      },
      {
        id: "handoff",
        role: "tool",
        type: "plugin_call_output",
        status: "completed",
        content: [{ type: "data", data: { name: "shell", call_id: "call" } }],
        metadata: {
          ...position("run", 1),
          qwenpaw_offload_instance_id: "instance",
        },
      },
      {
        id: "active-reply",
        role: "assistant",
        status: "completed",
        content: "Response text so far",
        metadata: position("run", 2),
      },
    ],
    "page",
  );
  const onFork = vi.fn();
  const key = executionTurnTimingKey(scope, "run");
  const view = render(
    <ConversationTimeline records={records} onFork={onFork} />,
  );
  const actions = (id: string) =>
    within(
      view.container.querySelector<HTMLElement>(`[data-message-id="${id}"]`)!,
    );
  const copy = { name: i18n.t("common.copy") };
  const fork = { name: i18n.t("chat.fork") };
  expect(actions("handoff").queryByRole("button", copy)).toBeNull();
  expect(actions("handoff").queryByRole("button", fork)).toBeNull();
  expect(actions("old-reply").getByRole("button", copy)).toBeEnabled();
  expect(actions("old-reply").getByRole("button", fork)).toBeEnabled();
  expect(actions("active-user").getByRole("button", copy)).toBeEnabled();

  view.rerender(
    <ConversationTimeline
      records={records}
      onFork={onFork}
      statusByTurn={{ [key]: "unknown" }}
    />,
  );
  expect(actions("handoff").queryByRole("button", copy)).toBeNull();
  expect(actions("handoff").queryByRole("button", fork)).toBeNull();

  view.rerender(
    <ConversationTimeline
      records={records}
      onFork={onFork}
      statusByTurn={{ [key]: "completed" }}
      forkCapabilities={{ run: false }}
    />,
  );
  expect(actions("handoff").getByRole("button", copy)).toBeEnabled();
  expect(actions("handoff").queryByRole("button", fork)).toBeNull();
  view.rerender(
    <ConversationTimeline
      records={records}
      onFork={onFork}
      statusByTurn={{ [key]: "completed" }}
    />,
  );
  expect(actions("handoff").getByRole("button", fork)).toBeEnabled();
});

it("does not offer copy on a streaming reply without a turn status", () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "u", role: "user", content: "question" },
      {
        id: "a",
        role: "assistant",
        status: "in_progress",
        content: "partial reply",
      },
    ],
    "page",
  );
  const view = render(<ConversationTimeline records={records} />);
  const reply = within(
    view.container.querySelector<HTMLElement>('[data-message-id="a"]')!,
  );
  const copy = { name: i18n.t("common.copy") };
  expect(reply.queryByRole("button", copy)).toBeNull();
  view.rerender(
    <ConversationTimeline
      records={records}
      endedRecordKeys={new Set([records[1].key])}
    />,
  );
  expect(reply.getByRole("button", copy)).toBeEnabled();
});

it("refreshes an unchanged reply when only the request carries a new turn outcome", () => {
  const [request, reply] = readHistoryRecords(
    scope,
    [
      {
        id: "u",
        role: "user",
        content: "request",
        metadata: position("run", 0),
      },
      {
        id: "a",
        role: "assistant",
        content: "reply",
        metadata: position("run", 1),
      },
    ],
    "page",
  );
  const timeline = (status: string) => (
    <ConversationTimeline
      records={[
        {
          ...request,
          message: {
            ...request.message,
            metadata: { ...position("run", 0), qwenpaw_turn_state: { status } },
          },
        },
        reply,
      ]}
    />
  );
  const view = render(timeline("running"));
  const answer = view.container.querySelector('[data-message-id="a"]')!;
  view.rerender(timeline("failed"));
  expect(answer).toHaveTextContent(i18n.t("chat.executionTurnFailed"));
  view.rerender(timeline("canceled"));
  expect(answer).toHaveTextContent(i18n.t("chat.executionTurnCanceled"));
  expect(answer).not.toHaveTextContent(i18n.t("chat.executionTurnFailed"));
  view.rerender(timeline("completed"));
  expect(answer).not.toHaveTextContent(i18n.t("chat.executionTurnCanceled"));
  expect(answer).toHaveTextContent("reply");
});

it("restores the duration from a reply-only history page", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "reason",
        role: "assistant",
        type: "reasoning",
        status: "completed",
        content: [{ type: "text", text: "thinking" }],
        metadata: {
          ...position("run", 1),
          qwenpaw_turn_duration_ms: 2875,
          qwenpaw_turn_state: { status: "completed" },
        },
      },
    ],
    "page",
  );
  const view = render(<ConversationTimeline records={records} />);
  expect(screen.getByText("2.9 s")).toBeVisible();
  view.rerender(
    <ConversationTimeline
      records={records}
      timingByTurn={{
        [executionTurnTimingKey(scope, "run")]: {
          source: "server",
          durationMs: 3100,
        },
      }}
    />,
  );
  expect(screen.getByText("3.1 s")).toBeVisible();
  expect(screen.queryByText("2.9 s")).toBeNull();
});

function toggleDetails(details: HTMLDetailsElement) {
  details.open = !details.open;
  fireEvent(details, new Event("toggle", { bubbles: true }));
}

it("keeps the ordered process in one disclosure with independent tool duration", async () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "reason",
        role: "assistant",
        type: "reasoning",
        status: "completed",
        content: "thinking",
        metadata: { ...position("run", 1), qwenpaw_turn_duration_ms: 9000 },
      },
      {
        id: "comment",
        role: "assistant",
        content: "checking another source",
        metadata: position("run", 2),
      },
      {
        id: "steer",
        role: "user",
        content: "check the second source",
        metadata: { ...position("run", 3), input_kind: "steer" },
      },
      {
        id: "result",
        role: "tool",
        type: "plugin_call_output",
        status: "completed",
        content: [
          {
            type: "data",
            data: {
              name: "search",
              call_id: "call",
              output: "result",
              provider_type: "commandExecution",
              duration_ms: 2300,
            },
          },
        ],
        metadata: position("run", 4),
      },
      {
        id: "answer",
        role: "assistant",
        content: "the final answer",
        metadata: {
          ...position("run", 5),
          qwenpaw_turn_state: { status: "completed" },
        },
      },
    ],
    "page",
  );
  const { container } = render(<ConversationTimeline records={records} />);
  const process = container.querySelector("details")!;
  expect(
    container.querySelectorAll("details:not(details details)"),
  ).toHaveLength(1);
  expect(process.querySelector("summary")).toHaveTextContent("9.0 s");
  expect(screen.getByText("the final answer").closest("details")).toBeNull();
  expect(
    screen.getByText("check the second source").closest("details"),
  ).toBeNull();

  toggleDetails(process);
  const [reason, tool] = [...process.querySelectorAll("details")];
  const comment = await screen.findByText("checking another source");
  expect(process).toContainElement(comment);
  expect(
    reason.compareDocumentPosition(comment) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    comment.compareDocumentPosition(tool) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(tool.querySelector("summary")).not.toHaveTextContent(/2\.3 s|9\.0 s/);
  toggleDetails(tool);
  expect(await within(tool).findByText("2.3 s")).toBeVisible();
  expect(screen.getAllByText("9.0 s")).toHaveLength(1);
});

it("does not replace an open turn summary or mistake tool success for turn success", async () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "user",
        role: "user",
        content: "request",
        metadata: position("run", 0),
      },
      {
        id: "reason",
        role: "assistant",
        type: "reasoning",
        status: "completed",
        content: "trace",
        metadata: position("run", 2),
      },
      {
        id: "result",
        role: "tool",
        type: "plugin_call_output",
        status: "completed",
        content: [{ type: "data", data: { name: "search", call_id: "call" } }],
        metadata: position("run", 3),
      },
    ],
    "page",
  );
  const before = readHistoryRecords(
    scope,
    [
      {
        id: "earlier",
        role: "assistant",
        type: "reasoning",
        status: "completed",
        content: "earlier trace",
        metadata: position("run", 1),
      },
    ],
    "earlier page",
  );
  const timeline = (status: string, prepend = false) => (
    <ConversationTimeline
      records={[
        {
          ...records[0],
          message: {
            ...records[0].message,
            metadata: { ...position("run", 0), qwenpaw_turn_state: { status } },
          },
        },
        ...(prepend ? before : []),
        ...records.slice(1),
      ]}
      timingByTurn={{
        [executionTurnTimingKey(scope, "run")]: {
          source: "server",
          durationMs: 9000,
        },
      }}
    />
  );
  const view = render(timeline("running"));
  const process = view.container.querySelector("details")!;
  const summary = process.querySelector("summary")!;
  expect(summary).toHaveTextContent(i18n.t("chat.toolStatus.running"));
  toggleDetails(process);
  summary.focus();
  view.rerender(timeline("failed", true));
  expect(view.container.querySelector("details")).toBe(process);
  expect(process.open).toBe(true);
  expect(summary).toHaveFocus();
  expect(summary).toHaveTextContent(i18n.t("chat.toolStatus.failed"));
  expect(summary).not.toHaveTextContent("9.0 s");
});

it("uses a compact marker for an active tool without exposing it outside the process", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "output",
        role: "tool",
        type: "plugin_call_output",
        status: "in_progress",
        content: [{ type: "data", data: { name: "search", call_id: "call" } }],
        metadata: position("run", 1),
      },
    ],
    "page",
  );
  const { container } = render(<ConversationTimeline records={records} />);
  const process = container.querySelector("details")!;
  expect(process.querySelector("summary")).not.toHaveTextContent("search");
  expect(screen.getByText("search")).not.toBeVisible();
  toggleDetails(process);
  const tool = screen.getByText("search").closest("summary")!;
  expect(tool).toBeVisible();
  expect(tool).toHaveTextContent(/^search$/);
  expect(
    within(tool).getByRole("img", { name: i18n.t("chat.toolStatus.running") }),
  ).toBeVisible();
});

it("measures the span of parallel steps without summing or guessing", () => {
  const records = readHistoryRecords(
    scope,
    ["left", "right"].map((id, index) => ({
      id,
      role: "tool",
      type: "plugin_call_output",
      status: "completed",
      content: [{ type: "data", data: { name: "search", call_id: id } }],
      metadata: position("run", index + 1),
    })),
    "page",
  );
  const finished = (durationMs: number, observedFromMs?: number) => ({
    source: "local-observation" as const,
    durationMs,
    observedFromMs,
  });
  const timeline = (rightStart?: number) => (
    <ConversationTimeline
      records={records}
      timingByMessage={{
        [records[0].key]: finished(3000, 1000),
        [records[1].key]: finished(3000, rightStart),
      }}
    />
  );
  const view = render(timeline(2000));
  const process = view.container.querySelector("details")!;
  expect(process.querySelector("summary")).not.toHaveTextContent("4.0 s");
  toggleDetails(process);
  expect(within(process).getByText(/4\.0 s/)).toBeVisible();
  expect(screen.queryByText(/6\.0 s/)).toBeNull();
  view.rerender(timeline());
  expect(within(process).queryByText(/4\.0 s/)).toBeNull();
});

it("refreshes turn and tool timers independently without replacing the open detail", async () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "result",
        role: "tool",
        type: "plugin_call_output",
        status: "completed",
        content: [
          {
            type: "data",
            data: { name: "search", call_id: "one", output: "result" },
          },
        ],
        metadata: position("run", 1),
      },
    ],
    "page",
  );
  const duration = (durationMs: number) => ({
    source: "server" as const,
    durationMs,
  });
  const timeline = (
    total: ReturnType<typeof duration>,
    step: ReturnType<typeof duration>,
  ) => (
    <ConversationTimeline
      records={records}
      statusByTurn={{ [executionTurnTimingKey(scope, "run")]: "completed" }}
      timingByTurn={{ [executionTurnTimingKey(scope, "run")]: total }}
      timingByMessage={{ [records[0].key]: step }}
    />
  );
  const step = duration(500);
  const total = duration(4000);
  const view = render(timeline(duration(3000), step));
  const details = view.container.querySelector("details")!;
  toggleDetails(details);
  const tool = details.querySelector("details")!;
  toggleDetails(tool);
  expect(await within(tool).findByText("0.5 s")).toBeVisible();
  view.rerender(timeline(total, step));
  expect(screen.getByText("4.0 s")).toBeVisible();
  view.rerender(timeline(total, duration(800)));
  expect(screen.getByText("0.8 s")).toBeVisible();
  expect(view.container.querySelector("details")).toBe(details);
  expect(details.open).toBe(true);
});

it("keeps explicit turns and scopes separate while grouping a reply including steer inputs", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "u",
        role: "user",
        content: "question",
        metadata: position("one", 0),
      },
      {
        id: "a",
        role: "assistant",
        content: "answer",
        metadata: position("one", 1),
      },
      {
        id: "steer",
        role: "user",
        content: "steer",
        metadata: { ...position("one", 2), input_kind: "steer" },
      },
      {
        id: "b",
        role: "assistant",
        content: "another turn",
        metadata: position("two", 0),
      },
    ],
    "one",
  );
  const rows = projectConversationRows(records);
  expect(
    rows.map((row) => row.records.map((record) => record.message.id)),
  ).toEqual([["u"], ["a", "steer"], ["b"]]);
  expect(rows.map((row) => row.partial)).toEqual([false, false, true]);
  const other = readHistoryRecords(
    { ...scope, agentId: "other" },
    [{ id: "other", role: "assistant", content: "other scope" }],
    "other",
  );
  expect(projectConversationRows([...records, ...other])).toHaveLength(4);
});
it("preserves a reply view key when an earlier page and reliable turn metadata arrive", () => {
  const tail = readHistoryRecords(
    scope,
    [{ id: "tail", role: "assistant", content: "tail" }],
    "tail",
  );
  const previous = projectConversationRows(tail);
  const earlier = readHistoryRecords(
    scope,
    [
      {
        id: "u",
        role: "user",
        content: "question",
        metadata: position("one", 0),
      },
      {
        id: "early",
        role: "assistant",
        content: "early",
        metadata: position("one", 1),
      },
    ],
    "earlier",
  );
  const merged = projectConversationRows(
    [
      ...earlier,
      {
        ...tail[0],
        message: { ...tail[0].message, metadata: position("one", 2) },
      },
    ],
    previous,
  );
  expect(merged[1].key).toBe(previous[0].key);
  expect(merged[1].partial).toBe(false);
});
it("keeps references in formatted user prose while copying the untouched source", async () => {
  const content = [
    '**请检查** @ "/project/work notes/a.ts" 和 @ /project/b.ts 然后回复。',
    "",
    'Windows @ "C:\\\\work notes\\\\sample.ts"',
    "",
    "src/main.ts:2-4",
    "",
    "示例 `@ /project/example.ts` 和 [@ /project/link.ts ](https://example.com)",
    "",
    "```text\n@ /project/code.ts\n```",
  ].join("\n");
  const records = readHistoryRecords(
    scope,
    [{ id: "u", role: "user", content }],
    "one",
  );
  const view = render(
    <ConversationTimeline records={records} onOpenFile={vi.fn()} />,
  );
  const first = await screen.findByRole(
    "button",
    { name: "a.ts" },
    { timeout: 10000 },
  );
  expect(first.closest("p")).toHaveTextContent(
    "请检查 a.ts 和 b.ts 然后回复。",
  );
  expect(first.closest("p")?.querySelector("strong")).toHaveTextContent(
    "请检查",
  );
  expect(view.container).not.toHaveTextContent("/project/work notes");
  expect(screen.getByRole("button", { name: "sample.ts" })).toBeVisible();
  expect(screen.getByRole("button", { name: "main.ts · 2–4" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /^(example|link|code)\.ts$/ }),
  ).toBeNull();
  expect(screen.getByRole("link", { name: /link\.ts/ })).toBeVisible();
  vi.mocked(copyText).mockClear();
  fireEvent.click(
    within(
      view.container.querySelector<HTMLElement>(
        "section[data-conversation-user]",
      )!,
    ).getAllByRole("button", { name: /复制|copy/i })[0],
  );
  await waitFor(() =>
    expect(copyText).toHaveBeenCalledWith(content, copyOwner),
  );
});
it.each(["before", "after"])(
  "retires the copied snapshot when the reply grows %s clipboard completion",
  async (when) => {
    const timeline = (content: string) => (
      <ConversationTimeline
        records={readHistoryRecords(
          scope,
          [
            { id: "question", role: "user", content: "Question" },
            { id: "answer", role: "assistant", content },
          ],
          "one",
        )}
      />
    );
    let finish!: () => void;
    vi.mocked(copyText).mockReturnValueOnce(
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
    );
    const view = render(timeline("First"));
    const button = screen.getAllByRole("button", {
      name: i18n.t("common.copy"),
    })[1];
    button.focus();
    fireEvent.click(button);
    expect(copyText).toHaveBeenLastCalledWith("First", copyOwner);
    if (when === "before") view.rerender(timeline("First and second"));
    await act(async () => finish());
    if (when === "after") {
      view.rerender(timeline("First"));
      expect(button).toHaveAttribute("title", i18n.t("common.copied"));
      view.rerender(timeline("First and second"));
    }
    expect(button).toHaveAttribute("title", i18n.t("common.copy"));
    expect(button).toHaveFocus();
    expect(screen.queryByText(i18n.t("common.copied"))).toBeNull();
    await act(async () => {
      fireEvent.click(button);
    });
    expect(copyText).toHaveBeenLastCalledWith("First and second", copyOwner);
    expect(button).toHaveAttribute("title", i18n.t("common.copied"));
  },
);

it("clears copy feedback after the announcement without stealing focus", async () => {
  const records = readHistoryRecords(
    scope,
    [{ id: "question", role: "user", content: "Question" }],
    "one",
  );
  const view = render(<ConversationTimeline records={records} />);
  const copy = screen.getByRole("button", { name: i18n.t("common.copy") });
  copy.focus();
  vi.useFakeTimers();
  try {
    await act(async () => {
      fireEvent.click(copy);
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      i18n.t("common.copied"),
    );
    act(() => {
      vi.advanceTimersByTime(1800);
    });
    expect(screen.queryByRole("status")).toBeNull();
    expect(copy).toHaveFocus();
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("closes the touch disclosure when its trigger disappears in pointer mode", () => {
  const records = readHistoryRecords(
    scope,
    [{ id: "question", role: "user", content: "Question" }],
    "one",
  );
  const view = render(<ConversationTimeline records={records} />);
  // jsdom uses the desktop CSS, where the touch trigger is hidden.
  const more = view.container.querySelector<HTMLButtonElement>(
    "button[aria-controls][aria-expanded]",
  )!;
  expect(more).toHaveAttribute("aria-label", i18n.t("chat.messageActions"));
  expect(more).toHaveAttribute("title", i18n.t("chat.messageActions"));
  expect(more.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  const media = window.matchMedia("(hover: none), (any-pointer: coarse)");
  vi.mocked(window.matchMedia).mockReturnValueOnce(media);
  fireEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  const change = vi
    .mocked(media.addEventListener)
    .mock.calls.find(([type]) => type === "change")?.[1];
  expect(change).toBeTypeOf("function");
  act(() => (change as EventListener)(new Event("change")));
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(media.removeEventListener).toHaveBeenCalledWith("change", change);
  view.unmount();
});

it("does not reopen a touch disclosure after plugins remove and restore its last action", async () => {
  const records = readHistoryRecords(
    scope,
    [{ id: "question", role: "user", content: "Question" }],
    "one",
  );
  const view = render(<ConversationTimeline records={records} />);
  const more = view.container.querySelector<HTMLButtonElement>(
    "button[aria-controls][aria-expanded]",
  )!;
  try {
    fireEvent.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    await act(async () => {
      chatExtensions.overrideAction(
        "hide-last",
        "request",
        { builtin: "copy" },
        null,
      );
    });
    expect(
      screen.queryByRole("button", { name: i18n.t("common.copy") }),
    ).toBeNull();
    act(() => chatExtensions.disposeAll("hide-last"));
    expect(
      screen.getByRole("button", { name: i18n.t("common.copy") }),
    ).toBeTruthy();
    expect(more).toHaveAttribute("aria-expanded", "false");
  } finally {
    view.unmount();
    chatExtensions.disposeAll("hide-last");
  }
});

it("keeps a wrapped toolbar in place until the next trigger receives its click", () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "q", role: "user", content: "Question" },
      { id: "a", role: "assistant", content: "Answer" },
    ],
    "one",
  );
  const view = render(<ConversationTimeline records={records} />);
  const [first, next] = view.container.querySelectorAll<HTMLButtonElement>(
    "button[aria-controls][aria-expanded]",
  );
  fireEvent.click(first);
  fireEvent.pointerDown(next);
  act(() => next.focus());
  expect(first).toHaveAttribute("aria-expanded", "true");
  fireEvent.pointerUp(next);
  fireEvent.click(next);
  expect(first).toHaveAttribute("aria-expanded", "false");
  expect(next).toHaveAttribute("aria-expanded", "true");
  fireEvent.pointerDown(first);
  fireEvent.pointerCancel(first);
  act(() => first.focus());
  expect(next).toHaveAttribute("aria-expanded", "false");
  view.unmount();
});

it.each([true, false])(
  "keeps touch actions and focus through clipboard fallback (success %s)",
  async (success) => {
    const clipboard = await vi.importActual<
      typeof import("../../../utils/clipboard")
    >("../../../utils/clipboard");
    const language = i18n.language;
    const original = document.execCommand;
    const command = vi.fn(() => success);
    document.execCommand = command;
    const records = readHistoryRecords(
      scope,
      [{ id: "u", role: "user", content: "Copy this" }],
      "one",
    );
    const view = render(<ConversationTimeline records={records} />);
    try {
      const more = view.container.querySelector<HTMLButtonElement>(
        "button[aria-controls][aria-expanded]",
      )!;
      fireEvent.click(more);
      const copy = screen.getByRole("button", { name: i18n.t("common.copy") });
      copy.focus();
      vi.mocked(copyText).mockImplementationOnce(clipboard.copyText);
      fireEvent.click(copy);
      await screen.findByRole(success ? "status" : "alert");
      expect(command).toHaveBeenCalledWith("copy");
      expect(more).toHaveAttribute("aria-expanded", "true");
      expect(copy).toHaveFocus();
      if (!success) {
        for (const locale of ["zh", "en"]) {
          await act(async () => {
            await i18n.changeLanguage(locale);
          });
          expect(screen.getByRole("alert")).toHaveTextContent(
            i18n.t("conversationViewer.copyFailed"),
          );
        }
        const close = within(screen.getByRole("alert")).getByRole("button", {
          name: i18n.t("common.close"),
        });
        act(() => close.focus());
        fireEvent.click(close);
        expect(screen.queryByRole("alert")).toBeNull();
        expect(copy).toHaveFocus();
        expect(command).toHaveBeenCalledTimes(1);
        fireEvent.click(copy);
        await screen.findByRole("status");
        expect(screen.queryByRole("alert")).toBeNull();
      }
      const outside = document.createElement("textarea");
      view.container.append(outside);
      act(() => outside.focus());
      expect(more).toHaveAttribute("aria-expanded", "false");
    } finally {
      view.unmount();
      document.execCommand = original;
      await i18n.changeLanguage(language);
    }
  },
);

it("keeps the time inside its disclosure and closes on an outside virtual click", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "question",
        role: "user",
        content: "Question",
        metadata: { timestamp: "2026-12-10T23:59:59+08:00" },
      },
    ],
    "one",
  );
  const view = render(<ConversationTimeline records={records} />);
  const more = view.container.querySelector<HTMLButtonElement>(
    "button[aria-controls][aria-expanded]",
  )!;
  fireEvent.click(more);
  fireEvent.pointerDown(view.container.querySelector("time")!);
  expect(more).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(document.body);
  expect(more).toHaveAttribute("aria-expanded", "false");
  view.unmount();
});

it("keeps multimodal metadata and inline files off the user message clipboard", async () => {
  vi.mocked(copyText).mockClear();
  const content = [
    { type: "text", text: "  请核对 @ /demo/a.md" },
    {
      type: "audio",
      audio_url: "data:audio/wav;base64,AAAA",
      filename: "audio.wav",
    },
    { type: "image", image_url: "/media/photo.png" },
    { type: "video", video_url: "/media/video.mp4" },
    {
      type: "file",
      file_url: "/media/private.csv",
      file_name: "report.csv",
      text: "attachment label",
    },
    { type: "text", text: "给出结论  " },
  ];
  const records = readHistoryRecords(
    scope,
    [{ role: "user", id: "u", content }],
    "page",
  );
  const before = JSON.stringify(records);
  render(<ConversationTimeline records={records} />);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("common.copy") }));
  await waitFor(() =>
    expect(copyText).toHaveBeenCalledExactlyOnceWith(
      "请核对 @ /demo/a.md\n给出结论",
      copyOwner,
    ),
  );
  expect(JSON.stringify(records)).toBe(before);
});

it("keeps download available without an empty copy control for attachment-only messages", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        role: "user",
        id: "u",
        content: [
          { type: "text", text: "  " },
          {
            type: "file",
            file_url: "/media/report.csv",
            file_name: "report.csv",
          },
        ],
      },
    ],
    "page",
  );
  render(<ConversationTimeline records={records} />);
  expect(screen.getByRole("button", { name: /report.csv/ })).toBeEnabled();
  expect(
    screen.queryByRole("button", { name: i18n.t("common.copy") }),
  ).toBeNull();
});

it.each([true, false])(
  "verifies only the last reply when newer history is outside the window (available %s)",
  async (available) => {
    vi.mocked(copyText).mockClear();
    const records = readHistoryRecords(
      scope,
      [
        { id: "u1", role: "user", content: "one" },
        { id: "a1", role: "assistant", content: "complete" },
        { id: "u2", role: "user", content: "two" },
        { id: "a2", role: "assistant", content: "prefix" },
      ],
      "older",
    );
    const load = vi.fn(async (row: ConversationRow) => {
      if (!available) throw new Error("History changed");
      return row.records[0].message.content + " and tail";
    });
    const timeline = (newer: boolean) => (
      <ConversationTimeline
        records={records}
        historyHasNewer={newer}
        loadCopyText={load}
      />
    );
    const view = render(timeline(true));
    const buttons = screen.getAllByRole("button", {
      name: i18n.t("common.copy"),
    });
    fireEvent.click(buttons[1]);
    expect(copyText).toHaveBeenCalledWith("complete", copyOwner);
    fireEvent.click(buttons[2]);
    expect(copyText).toHaveBeenCalledWith("two", copyOwner);
    expect(load).not.toHaveBeenCalled();
    vi.mocked(copyText).mockClear();
    fireEvent.click(buttons[3]);
    expect(load).toHaveBeenCalledWith(
      expect.objectContaining({ partial: true, kind: "response" }),
      expect.any(AbortSignal),
    );
    if (available)
      await waitFor(() =>
        expect(copyText).toHaveBeenCalledExactlyOnceWith(
          "prefix and tail",
          copyOwner,
        ),
      );
    else {
      await screen.findByText(i18n.t("chat.copyHistoryFailed"));
      expect(copyText).not.toHaveBeenCalled();
    }
    await waitFor(() =>
      expect(buttons[3]).not.toHaveAttribute("aria-disabled"),
    );
    view.rerender(timeline(false));
    fireEvent.click(buttons[3]);
    expect(copyText).toHaveBeenLastCalledWith("prefix", copyOwner);
    expect(load).toHaveBeenCalledTimes(1);
  },
);

it("excludes assistant scroll headlines from copy without rewriting user literals or source records", async () => {
  vi.mocked(copyText).mockClear();
  const literal = "⟦ user literal ⟧";
  const records = readHistoryRecords(
    scope,
    [
      { id: "u", role: "user", content: literal },
      { id: "a", role: "assistant", content: "⟦ section ⟧\n**first**" },
      {
        id: "b",
        role: "assistant",
        content: [
          { type: "text", text: "last\n<!-- ⟦ hidden ⟧ -->" },
          { type: "refusal", refusal: "declined\n〚 unfinished" },
        ],
      },
      { id: "u2", role: "user", content: "second question" },
      { id: "c", role: "assistant", content: "⟦ title only ⟧" },
    ],
    "headline",
  );
  const original = JSON.stringify(records);
  render(<ConversationTimeline records={records} />);
  const buttons = screen.getAllByRole("button", {
    name: i18n.t("common.copy"),
  });
  fireEvent.click(buttons[0]);
  fireEvent.click(buttons[1]);
  await waitFor(() => expect(copyText).toHaveBeenCalledTimes(2));
  expect(copyText).toHaveBeenCalledWith(literal, copyOwner);
  expect(copyText).toHaveBeenCalledWith(
    "**first**\n\nlast\n\ndeclined",
    copyOwner,
  );
  expect(buttons).toHaveLength(3);
  expect(JSON.stringify(records)).toBe(original);
});

it("copies the whole loaded reply once and reports partial history instead of silently copying it", async () => {
  vi.mocked(copyText).mockClear();
  const records = readHistoryRecords(
    scope,
    [
      { id: "u", role: "user", content: "/skills @ /project/skill.json" },
      { id: "a", role: "assistant", content: "first" },
      { id: "b", role: "assistant", content: "last" },
    ],
    "one",
  );
  const view = render(
    <ConversationTimeline records={records} onOpenFile={vi.fn()} />,
  );
  // Media visibility is verified in the browser; exercise the same mounted
  // disclosure here without pretending jsdom provides touch media queries.
  const [other, more] = view.container.querySelectorAll<HTMLButtonElement>(
    "button[aria-controls][aria-expanded]",
  );
  fireEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  fireEvent.keyDown(more, { key: "Escape" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(more).toHaveFocus();
  fireEvent.click(more);
  const buttons = screen.getAllByRole("button", { name: /复制|copy/i });
  act(() => buttons[1].focus());
  expect(more).toHaveAttribute("aria-expanded", "true");
  act(() => other.focus());
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(other).toHaveFocus();
  fireEvent.click(more);
  fireEvent.pointerDown(document.body);
  expect(more).toHaveAttribute("aria-expanded", "false");
  // Each row mounts one action bar shared by pointer and touch layouts.
  expect(buttons).toHaveLength(2);
  expect(screen.getByRole("button", { name: "skill.json" })).toBeVisible();
  fireEvent.click(buttons[0]);
  await waitFor(() =>
    expect(copyText).toHaveBeenCalledWith(
      "/skills @ /project/skill.json",
      copyOwner,
    ),
  );
  vi.mocked(copyText).mockClear();
  fireEvent.click(buttons[1]);
  await waitFor(() =>
    expect(copyText).toHaveBeenCalledWith("first\n\nlast", copyOwner),
  );
  expect(await screen.findAllByRole("status")).toHaveLength(2);
  expect(buttons[1]).toHaveAttribute("title", i18n.t("common.copied"));
  vi.mocked(copyText).mockClear();
  view.rerender(<ConversationTimeline records={records.slice(1)} />);
  fireEvent.click(screen.getAllByRole("button", { name: /复制|copy/i })[0]);
  await screen.findByRole("alert");
  expect(copyText).not.toHaveBeenCalled();
  const complete = vi.fn().mockResolvedValue("complete history");
  view.rerender(
    <ConversationTimeline records={records.slice(1)} loadCopyText={complete} />,
  );
  fireEvent.click(screen.getAllByRole("button", { name: /复制|copy/i })[0]);
  await waitFor(() =>
    expect(copyText).toHaveBeenCalledWith("complete history", copyOwner),
  );

  let rejectCopy!: (cause: Error) => void;
  vi.mocked(copyText).mockImplementationOnce(
    () =>
      new Promise((_, reject) => {
        rejectCopy = reject;
      }),
  );
  const copyButton = screen.getAllByRole("button", { name: /复制|copy/i })[0];
  copyButton.focus();
  fireEvent.click(copyButton);
  await waitFor(() =>
    expect(copyButton).toHaveAttribute("aria-disabled", "true"),
  );
  expect(copyButton).toBeEnabled();
  expect(copyButton).toHaveFocus();
  fireEvent.click(copyButton);
  expect(complete).toHaveBeenCalledTimes(2);
  fireEvent.blur(copyButton);
  expect(copyButton.parentElement?.parentElement).toHaveAttribute(
    "data-active",
    "true",
  );
  await act(async () => rejectCopy(new Error("Clipboard unavailable")));
  await screen.findByRole("alert");
  expect(copyButton).not.toHaveAttribute("aria-disabled");
  expect(copyButton).toHaveAttribute("title", i18n.t("common.copy"));
  expect(screen.queryByText(i18n.t("common.copied"))).toBeNull();
  expect(copyButton.parentElement?.parentElement).toHaveAttribute(
    "data-active",
    "true",
  );
});

it.each(["resolved", "rejected"])(
  "revokes a partial copy when a plugin takes over before history is %s",
  async (outcome) => {
    vi.mocked(copyText).mockClear();
    const records = readHistoryRecords(
      scope,
      [{ id: "reply", role: "assistant", content: "tail" }],
      "partial",
    );
    let finish!: () => void;
    const old = new Promise<string>((resolve, reject) => {
      finish = () =>
        outcome === "resolved"
          ? resolve("stale text")
          : reject(new Error("old failure"));
    });
    const load = vi.fn().mockReturnValueOnce(old).mockResolvedValue("new text");
    const view = render(
      <ConversationTimeline records={records} loadCopyText={load} />,
    );
    const copy = () =>
      screen.getByRole("button", { name: i18n.t("common.copy") });
    fireEvent.click(copy());
    expect(load).toHaveBeenCalledOnce();
    let override!: ReturnType<typeof chatExtensions.overrideAction>;
    act(() => {
      override = chatExtensions.overrideAction(
        "takeover",
        "response",
        { builtin: "copy" },
        { id: "plugin-copy", onClick: vi.fn() },
      );
    });
    try {
      expect(screen.getByRole("button", { name: "plugin-copy" })).toBeEnabled();
      act(() => override.dispose());
      expect(copy()).toBeEnabled();
      fireEvent.click(copy());
      await waitFor(() =>
        expect(copyText).toHaveBeenCalledWith("new text", copyOwner),
      );
      await act(async () => finish());
      expect(copyText).toHaveBeenCalledOnce();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(copy()).toHaveAttribute("title", i18n.t("common.copied"));
    } finally {
      view.unmount();
      act(() => chatExtensions.disposeAll("takeover"));
    }
  },
);

it("clears copy failures when a plugin removes the failed action", async () => {
  const records = readHistoryRecords(
    scope,
    [{ id: "reply", role: "assistant", content: "tail" }],
    "partial",
  );
  const view = render(<ConversationTimeline records={records} />);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("common.copy") }));
  await screen.findByRole("alert");
  try {
    act(() => {
      chatExtensions.overrideAction(
        "hide-copy",
        "response",
        { builtin: "copy" },
        null,
      );
    });
    expect(screen.queryByRole("alert")).toBeNull();
  } finally {
    view.unmount();
    act(() => chatExtensions.disposeAll("hide-copy"));
  }
});

it("keeps fork focus on failed checks and allows a single retry", async () => {
  vi.mocked(copyText).mockClear();
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "answer",
        role: "assistant",
        content: "answer",
        metadata: position("turn", 1),
      },
    ],
    "page",
  );
  let fail!: () => void;
  const checkFork = vi
    .fn()
    .mockImplementationOnce(
      () =>
        new Promise<void>((_, reject) => {
          fail = () => reject(new Error("Check failed"));
        }),
    )
    .mockResolvedValue(undefined);
  const onFork = vi.fn();
  render(
    <ConversationTimeline
      records={records}
      checkFork={checkFork}
      onFork={onFork}
    />,
  );
  const trigger = screen.getByRole("button", { name: /分叉|fork/i });
  trigger.focus();
  fireEvent.click(trigger);
  expect(trigger).toBeEnabled();
  expect(trigger).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", { name: /复制|copy/i }));
  expect(checkFork).toHaveBeenCalledOnce();
  expect(copyText).not.toHaveBeenCalled();
  await act(async () => fail());
  expect(screen.getByRole("alert")).toHaveTextContent("Check failed");
  expect(trigger).toHaveFocus();
  expect(trigger).not.toHaveAttribute("aria-disabled");
  fireEvent.click(trigger);
  await screen.findByRole("dialog");
  expect(checkFork).toHaveBeenCalledTimes(2);
  expect(onFork).not.toHaveBeenCalled();
});

it.each(["message", "copy", "cut", "turn"] as const)(
  "retires an unfinished history copy after a newer %s operation",
  async (reason) => {
    const clipboard = await vi.importActual<
      typeof import("../../../utils/clipboard")
    >("../../../utils/clipboard");
    const writeText = vi.fn().mockResolvedValue(undefined);
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "a",
          role: "assistant",
          content: "earlier",
          metadata: position("a", 1),
        },
        { id: "gap", role: "assistant", content: "unpositioned" },
        {
          id: "b",
          role: "assistant",
          content: "later",
          metadata: position("b", 1),
        },
        { id: "request", role: "user", content: "new copy" },
      ],
      "page",
    );
    let finish!: (text: string) => void;
    const load = vi.fn<
      (row: ConversationRow, signal: AbortSignal) => Promise<string>
    >(
      () =>
        new Promise<string>((resolve) => {
          finish = resolve;
        }),
    );
    const timeline = (start: number) => (
      <ConversationTimeline
        records={records.slice(start)}
        loadCopyText={load}
      />
    );
    const view = render(timeline(1));
    const buttons = screen.getAllByRole("button", {
      name: i18n.t("common.copy"),
    });
    const native = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    const secure = Object.getOwnPropertyDescriptor(window, "isSecureContext");
    try {
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText },
        configurable: true,
      });
      Object.defineProperty(window, "isSecureContext", {
        value: true,
        configurable: true,
      });
      vi.mocked(copyText).mockImplementation(clipboard.copyText);
      fireEvent.click(buttons[0]);
      expect(load.mock.calls[0][0].turnId).toBe("b");
      if (reason === "message") fireEvent.click(buttons[1]);
      else if (reason === "turn") view.rerender(timeline(0));
      else fireEvent(document, new Event(reason, { bubbles: true }));
      const signal = load.mock.calls[0][1];
      await act(async () => finish("obsolete copy"));
      expect(writeText.mock.calls).toEqual(
        reason === "message" ? [["new copy"]] : [],
      );
      expect(signal.aborted).toBe(true);
      expect(screen.queryByRole("alert")).toBeNull();
      expect(
        screen.getAllByRole("button", { name: i18n.t("common.copy") })[0],
      ).not.toHaveAttribute("aria-disabled");
    } finally {
      view.unmount();
      vi.mocked(copyText).mockReset().mockResolvedValue(undefined);
      if (native) Object.defineProperty(navigator, "clipboard", native);
      else Reflect.deleteProperty(navigator, "clipboard");
      if (secure) Object.defineProperty(window, "isSecureContext", secure);
      else Reflect.deleteProperty(window, "isSecureContext");
    }
  },
);

it.each(["checking", "confirming", "submitted"])(
  "respects fork ownership when older history moves the row to a different turn while %s",
  async (phase) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "a",
          role: "assistant",
          content: "older",
          metadata: position("a", 1),
        },
        { id: "gap", role: "assistant", content: "unpositioned" },
        {
          id: "b",
          role: "assistant",
          content: "later",
          metadata: position("b", 1),
        },
      ],
      "page",
    );
    let finish!: () => void;
    const checkFork = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValue(undefined);
    let fail!: () => void;
    const onFork = vi.fn<(row: ConversationRow) => Promise<void>>(async () => {
      if (phase !== "submitted") return;
      await new Promise<void>((_, reject) => {
        fail = () => reject({ code: "fork_result_unknown" });
      });
    });
    const timeline = (start: number) => (
      <ConversationTimeline
        records={records.slice(start)}
        checkFork={checkFork}
        onFork={onFork}
      />
    );
    const view = render(timeline(1));
    const trigger = () =>
      screen.getAllByRole("button", { name: /分叉|fork/i })[0];
    fireEvent.click(trigger());
    expect(checkFork.mock.calls[0][0].turnId).toBe("b");
    if (phase !== "checking") {
      await act(async () => finish());
      expect(screen.getByRole("dialog")).toBeVisible();
    }
    if (phase === "submitted") {
      fireEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", {
          name: /确认|confirm/i,
        }),
      );
      expect(onFork.mock.calls[0][0].turnId).toBe("b");
    }
    view.rerender(timeline(0));
    if (phase === "checking") {
      expect(checkFork.mock.calls[0][1].aborted).toBe(true);
      await act(async () => finish());
    }
    expect(screen.queryByRole("dialog")).toBeNull();
    if (phase === "submitted") {
      expect(trigger()).toHaveAttribute("aria-disabled", "true");
      await act(async () => fail());
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("chat.forkResultUnknown"),
      );
      expect(onFork).toHaveBeenCalledOnce();
      expect(checkFork).toHaveBeenCalledOnce();
      return;
    }
    expect(onFork).not.toHaveBeenCalled();
    fireEvent.click(trigger());
    const dialog = await screen.findByRole("dialog");
    expect(checkFork.mock.calls[1][0].turnId).toBe("a");
    view.rerender(timeline(0));
    expect(screen.getByRole("dialog")).toBe(dialog);
    fireEvent.click(
      within(dialog).getByRole("button", { name: /确认|confirm/i }),
    );
    await waitFor(() => expect(onFork).toHaveBeenCalledOnce());
    expect(onFork.mock.calls[0][0].turnId).toBe("a");
  },
);

it.each(["checking", "confirming"])(
  "requires a fresh fork check after capability changes while %s",
  async (phase) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "reply",
          role: "assistant",
          content: "answer",
          metadata: position("turn", 1),
        },
      ],
      "page",
    );
    const onFork = vi.fn();
    let finish!: () => void;
    const checkFork = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValue(undefined);
    const timeline = (allowed: boolean) => (
      <ConversationTimeline
        records={records}
        forkCapabilities={{ turn: allowed }}
        checkFork={checkFork}
        onFork={onFork}
      />
    );
    const view = render(timeline(true));
    const trigger = () => screen.getByRole("button", { name: /分叉|fork/i });
    fireEvent.click(trigger());
    if (phase === "confirming") {
      await act(async () => finish());
      expect(screen.getByRole("dialog")).toBeVisible();
    }
    view.rerender(timeline(false));
    expect(screen.queryByRole("dialog")).toBeNull();
    view.rerender(timeline(true));
    expect(trigger()).toBeEnabled();
    if (phase === "checking") {
      expect(checkFork.mock.calls[0][1]?.aborted).toBe(true);
      await act(async () => finish());
    }
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onFork).not.toHaveBeenCalled();
    fireEvent.click(trigger());
    await screen.findByRole("dialog");
    expect(checkFork).toHaveBeenCalledTimes(2);
    let hidden!: ReturnType<typeof chatExtensions.overrideAction>;
    act(() => {
      hidden = chatExtensions.overrideAction(
        "hide-fork",
        "response",
        { builtin: "fork" },
        null,
      );
    });
    try {
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.queryByRole("button", { name: /分叉|fork/i })).toBeNull();
    } finally {
      act(() => hidden.dispose());
    }
    expect(trigger()).toBeEnabled();
    expect(screen.queryByRole("dialog")).toBeNull();
    view.unmount();
  },
);

it.each(["check", "create"])(
  "removes only preflight feedback when hiding fork during %s",
  async (phase) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "answer",
          role: "assistant",
          content: "answer",
          metadata: position("turn", 1),
        },
      ],
      "page",
    );
    const checkFork = vi.fn(async () => {
      if (phase === "check") throw new Error("check failed");
    });
    let fail!: () => void;
    const onFork = vi.fn(
      () =>
        new Promise<void>((_, reject) => {
          fail = () =>
            reject(
              Object.assign(new Error("unknown"), {
                code: "fork_result_unknown",
              }),
            );
        }),
    );
    const view = render(
      <ConversationTimeline
        records={records}
        checkFork={checkFork}
        onFork={onFork}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: i18n.t("chat.fork") }));
    if (phase === "check") await screen.findByRole("alert");
    else {
      const dialog = await screen.findByRole("dialog");
      fireEvent.click(
        within(dialog).getByRole("button", { name: i18n.t("common.confirm") }),
      );
    }
    try {
      act(() => {
        chatExtensions.overrideAction(
          "hide-fork",
          "response",
          { builtin: "fork" },
          null,
        );
      });
      if (phase === "create") {
        await act(async () => fail());
        expect(screen.getByRole("alert")).toHaveTextContent(
          i18n.t("chat.forkResultUnknown"),
        );
        expect(onFork).toHaveBeenCalledOnce();
      } else {
        expect(screen.queryByRole("alert")).toBeNull();
        expect(onFork).not.toHaveBeenCalled();
      }
    } finally {
      view.unmount();
      act(() => chatExtensions.disposeAll("hide-fork"));
    }
  },
);

it.each(["checking", "failed", "completed"])(
  "keeps typing focus when a delayed fork operation settles (%s)",
  async (phase) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "answer",
          role: "assistant",
          content: "answer",
          metadata: position("turn", 1),
        },
      ],
      "page",
    );
    let finish!: () => void;
    const delayed = new Promise<void>((resolve, reject) => {
      finish = () =>
        phase === "failed" ? reject(new Error("fork failed")) : resolve();
    });
    const onFork = vi.fn(() => delayed);
    render(
      <>
        <ConversationTimeline
          records={records}
          checkFork={() => (phase === "checking" ? delayed : Promise.resolve())}
          onFork={onFork}
        />
        <textarea />
      </>,
    );
    const trigger = screen.getByRole("button", { name: /分叉|fork/i });
    trigger.focus();
    fireEvent.click(trigger);
    if (phase !== "checking") {
      const dialog = await screen.findByRole("dialog");
      fireEvent.click(
        within(dialog).getByRole("button", { name: /确认|confirm/i }),
      );
      expect(onFork).toHaveBeenCalledOnce();
    }
    const editor = screen.getByRole("textbox");
    editor.focus();
    await act(async () => finish());
    expect(editor).toHaveFocus();
    if (phase === "checking") expect(onFork).not.toHaveBeenCalled();
    if (phase === "failed")
      expect(screen.getByRole("alert")).toHaveTextContent("fork failed");
    if (phase === "completed") expect(screen.queryByRole("dialog")).toBeNull();
  },
);

it.each(["cancel", "Escape"])(
  "releases the message actions when dismissing a failed fork with %s",
  async (exit) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "a",
          role: "assistant",
          content: "Answer",
          metadata: position("turn", 1),
        },
      ],
      "page",
    );
    const onFork = vi.fn().mockRejectedValue(new Error("fork failed"));
    render(<ConversationTimeline records={records} onFork={onFork} />);
    const trigger = screen.getByRole("button", { name: i18n.t("chat.fork") });
    fireEvent.click(trigger);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: i18n.t("common.confirm") }),
    );
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "fork failed",
    );
    const cancel = within(dialog).getByRole("button", {
      name: i18n.t("common.cancel"),
    });
    if (exit === "Escape") fireEvent.keyDown(cancel, { key: "Escape" });
    else fireEvent.click(cancel);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(trigger.closest("[data-active]")).toHaveAttribute(
      "data-active",
      "false",
    );
    expect(trigger).toHaveFocus();
    expect(onFork).toHaveBeenCalledOnce();
  },
);

it("checks capability before confirmation and forks the captured reply only on confirm", async () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "answer",
        role: "assistant",
        content: "answer",
        metadata: position("turn", 1),
      },
    ],
    "page",
  );
  const checkFork = vi.fn().mockResolvedValue(undefined);
  let completeFork!: () => void;
  const onFork = vi.fn<(row: ConversationRow) => Promise<void>>(
    () =>
      new Promise<void>((resolve) => {
        completeFork = resolve;
      }),
  );
  const view = render(
    <ConversationTimeline
      records={records}
      forkCapabilities={{ turn: false }}
      checkFork={checkFork}
      onFork={onFork}
    />,
  );
  expect(screen.queryByRole("button", { name: /分叉|fork/i })).toBeNull();
  expect(checkFork).not.toHaveBeenCalled();
  view.rerender(
    <ConversationTimeline
      records={records}
      forkCapabilities={{ turn: true }}
      checkFork={checkFork}
      onFork={onFork}
    />,
  );
  const forkButton = screen.getByRole("button", { name: /分叉|fork/i });
  forkButton.focus();
  fireEvent.click(forkButton);
  let dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveAccessibleDescription(i18n.t("chat.forkDescription"));
  expect(within(dialog).getByText(i18n.t("chat.forkTitle"))).toBeVisible();
  expect(checkFork).toHaveBeenCalledTimes(1);
  expect(onFork).not.toHaveBeenCalled();
  const cancel = within(dialog).getByRole("button", { name: /取消|cancel/i });
  await waitFor(() => expect(cancel).toHaveFocus());
  fireEvent.click(cancel);
  await waitFor(() => expect(forkButton).toHaveFocus());
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(forkButton);
  dialog = await screen.findByRole("dialog");
  fireEvent.keyDown(dialog, { key: "Escape" });
  await waitFor(() => expect(forkButton).toHaveFocus());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(onFork).not.toHaveBeenCalled();
  fireEvent.click(forkButton);
  dialog = await screen.findByRole("dialog");
  const confirm = within(dialog).getByRole("button", { name: /确认|confirm/i });
  confirm.focus();
  fireEvent.click(confirm);
  expect(confirm).toHaveFocus();
  expect(confirm).toBeEnabled();
  expect(confirm).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(confirm);
  await waitFor(() => expect(onFork).toHaveBeenCalledTimes(1));
  expect(onFork.mock.calls[0][0]).toMatchObject({ turnId: "turn", records });
  fireEvent.keyDown(dialog, { key: "Escape" });
  expect(screen.getByRole("dialog")).toBe(dialog);
  expect(
    within(dialog).getByRole("button", { name: /取消|cancel/i }),
  ).toBeDisabled();
  await act(async () => completeFork());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(forkButton).toHaveFocus();
});

it("keeps the pressed tool under the pointer before the scroll event arrives", () => {
  const view = (version: number) => (
    <ConversationViewport>
      <button type="button">Move to background {version}</button>
    </ConversationViewport>
  );
  const { rerender } = render(view(0));
  const scroll = screen.getByRole("region");
  Object.defineProperties(scroll, {
    scrollHeight: { value: 580 },
    clientHeight: { value: 459 },
  });
  fireEvent.scroll(scroll);
  // Bringing the button into view can precede the queued scroll callback.
  scroll.scrollTop = 121;
  fireEvent.pointerDown(screen.getByRole("button", { name: /Move to/ }));
  rerender(view(1));
  expect(scroll.scrollTop).toBe(121);
  expect(scroll.nextElementSibling).toBeVisible();
  fireEvent.pointerUp(window);
});

it("exposes stable loaded-row anchors and releases resize observation with the view", () => {
  const disconnect = vi.fn();
  const observe = vi.fn();
  const observeText = vi.fn();
  const disconnectText = vi.fn();
  let resized!: ResizeObserverCallback;
  const Original = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    private text = false;
    private callback: ResizeObserverCallback;
    constructor(callback: ResizeObserverCallback) {
      this.callback = callback;
    }
    observe(node: Element) {
      this.text = !!node.closest("[data-user-text]");
      if (this.text) observeText(node);
      else {
        resized = this.callback;
        observe(node);
      }
    }
    unobserve = vi.fn();
    disconnect() {
      if (this.text) disconnectText();
      else disconnect();
    }
  };
  const handle = createRef<TimelineHandle>();
  const onActiveUser = vi.fn();
  const onInteraction = vi.fn();
  const records = readHistoryRecords(
    scope,
    [{ id: "loaded", role: "user", content: "existing history" }],
    "page",
  );
  const view = render(
    <ConversationViewport
      ref={handle}
      onActiveUser={onActiveUser}
      onInteraction={onInteraction}
    >
      <ConversationTimeline records={records} />
    </ConversationViewport>,
  );
  try {
    expect(screen.getByText("existing history")).toBeVisible();
    expect(observe).toHaveBeenCalledTimes(2);
    expect(observeText).toHaveBeenCalledOnce();
    const key = projectConversationRows(records)[0].key;
    expect(onActiveUser).toHaveBeenLastCalledWith(key);
    const scroll = screen.getByRole("region", {
      name: i18n.t("chat.messages"),
    });
    fireEvent.scroll(scroll);
    expect(onInteraction).not.toHaveBeenCalled();
    fireEvent.wheel(scroll);
    fireEvent.touchStart(scroll);
    fireEvent.pointerDown(scroll);
    fireEvent.keyDown(scroll, { key: "PageUp" });
    expect(onInteraction).toHaveBeenCalledTimes(4);
    expect(
      view.container
        .querySelector("[data-conversation-anchor]")
        ?.getAttribute("data-conversation-anchor"),
    ).toBe(key);
    act(() => {
      expect(handle.current?.locate(key)).toBe(true);
    });
    expect(handle.current?.locate("not-loaded")).toBe(false);

    // Late Markdown/media layout changes must preserve the reader's row offset.
    let contentHeight = 1200;
    let rowTop = 400;
    Object.defineProperties(scroll, {
      scrollHeight: { get: () => contentHeight },
      clientHeight: { get: () => 200 },
    });
    vi.spyOn(scroll, "getBoundingClientRect").mockImplementation(
      () => ({ top: 10, bottom: 210 }) as DOMRect,
    );
    const row = view.container.querySelector<HTMLElement>(
      "[data-conversation-anchor]",
    )!;
    vi.spyOn(row, "getBoundingClientRect").mockImplementation(
      () =>
        ({
          top: 10 + rowTop - scroll.scrollTop,
          bottom: 610 + rowTop - scroll.scrollTop,
        }) as DOMRect,
    );
    scroll.scrollTop = 430;
    fireEvent.scroll(scroll);
    rowTop += 180;
    contentHeight += 180;
    act(() => resized([], {} as ResizeObserver));
    expect(scroll.scrollTop).toBe(610);
    expect(handle.current?.captureAnchor()).toMatchObject({
      key,
      offset: -30,
      bottom: false,
    });
    act(() => handle.current?.scrollToBottom());
    expect(scroll.scrollTop).toBe(1180);
    contentHeight += 100;
    act(() => resized([], {} as ResizeObserver));
    expect(scroll.scrollTop).toBe(1280);
    view.unmount();
    expect(disconnect).toHaveBeenCalledOnce();
    expect(disconnectText).toHaveBeenCalledOnce();
    act(() => resized([], {} as ResizeObserver));
  } finally {
    view.unmount();
    globalThis.ResizeObserver = Original;
  }
});

it.each([
  "⟦ hidden headline ⟧",
  "〚 hidden headline 〛",
  "<!-- ⟦ hidden headline ⟧ -->",
  "⟦ hidden headline",
  "<!-- ⟦ hidden headline",
])(
  "hides assistant headline %s only in presentation and preserves user input",
  (headline) => {
    const records = readHistoryRecords(
      scope,
      [
        { id: "literal-user", role: "user", content: "⟦ user literal ⟧" },
        {
          id: "filtered-assistant",
          role: "assistant",
          type: "message",
          content: [{ type: "text", text: `Visible answer\n\n${headline}` }],
        },
      ],
      "headlines",
    );
    const original = JSON.stringify(records);
    const view = render(<ConversationTimeline records={records} />);
    try {
      expect(screen.getByText("Visible answer")).toBeTruthy();
      expect(screen.getByText("⟦ user literal ⟧")).toBeTruthy();
      expect(view.container.textContent).not.toContain("hidden headline");
      expect(JSON.stringify(records)).toBe(original);
    } finally {
      view.unmount();
    }
  },
);

it("shows explicit message times across midnight, updates from live completion and omits invalid timestamps", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "u",
        role: "user",
        content: "when",
        metadata: { timestamp: "2026-12-10T23:59:59+08:00" },
      },
      {
        id: "a",
        role: "assistant",
        content: "reply",
        metadata: {
          timestamp: "2026-12-10T23:59:59+08:00",
          finished_at: "2026-12-11T00:00:05+08:00",
        },
      },
      {
        id: "bad",
        role: "user",
        content: "bad date",
        metadata: { timestamp: "2026-02-30T12:00:00Z" },
      },
      { id: "missing", role: "assistant", content: "no date" },
    ],
    "times",
  );
  const original = JSON.stringify(records);
  const view = render(<ConversationTimeline records={records} />);
  const times = () => [...view.container.querySelectorAll("time")];
  try {
    expect(times().map((node) => node.dateTime)).toEqual([
      "2026-12-10T15:59:59.000Z",
      "2026-12-10T16:00:05.000Z",
    ]);
    expect(
      times().every(
        (node) =>
          node.title &&
          node.textContent &&
          node.getAttribute("aria-label") === node.title,
      ),
    ).toBe(true);
    view.rerender(
      <ConversationTimeline
        records={records}
        completedAtByRecord={{ [records[1].key]: "2026-12-11T00:00:10+08:00" }}
      />,
    );
    expect(times()[1].dateTime).toBe("2026-12-10T16:00:10.000Z");
    expect(view.container.textContent).not.toContain("耗时");
    expect(JSON.stringify(records)).toBe(original);
  } finally {
    view.unmount();
  }
});

it.each(["copy", "checkFork", "fork"] as const)(
  "does not dispatch %s if a plugin hides the built-in action during the click",
  async (phase) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "reply",
          role: "assistant",
          content: "answer",
          metadata: position("turn", 1),
        },
      ],
      "page",
    );
    const checkFork = vi.fn().mockResolvedValue(undefined);
    const onFork = vi.fn().mockResolvedValue(undefined);
    const builtin = phase === "copy" ? "copy" : "fork";
    const hide = vi.fn(() => {
      chatExtensions.overrideAction("capture", "response", { builtin }, null);
    });
    const loadCopyText = vi.fn().mockResolvedValue("answer");
    let armed = phase !== "fork";
    vi.mocked(copyText).mockClear();
    const view = render(
      <div
        onClickCapture={() => {
          if (armed) hide();
        }}
      >
        <ConversationTimeline
          records={records}
          loadCopyText={loadCopyText}
          checkFork={checkFork}
          onFork={onFork}
        />
      </div>,
    );
    try {
      fireEvent.click(
        screen.getByRole("button", {
          name: i18n.t(builtin === "copy" ? "common.copy" : "chat.fork"),
        }),
      );
      if (phase === "fork") {
        const dialog = await screen.findByRole("dialog");
        armed = true;
        fireEvent.click(
          within(dialog).getByRole("button", {
            name: i18n.t("common.confirm"),
          }),
        );
      }
      expect(hide).toHaveBeenCalledOnce();
      expect(loadCopyText).not.toHaveBeenCalled();
      expect(copyText).not.toHaveBeenCalled();
      expect(checkFork).toHaveBeenCalledTimes(phase === "fork" ? 1 : 0);
      expect(onFork).not.toHaveBeenCalled();
      expect(screen.queryByRole("dialog")).toBeNull();
    } finally {
      view.unmount();
      chatExtensions.disposeAll("capture");
    }
  },
);

it("localizes an uncertain fork outcome without resending after language changes", async () => {
  const language = i18n.language;
  await i18n.changeLanguage("en");
  const api = {
    ...chatApi,
    forkCapability: vi.fn().mockResolvedValue({ can_fork: true }),
    forkChat: vi.fn().mockRejectedValue(new TypeError("reply lost")),
  };
  const fork = createConversationFork(scope, api, createActivityGate());
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "reply",
        role: "assistant",
        content: "Retained original answer",
        metadata: position("turn", 1),
      },
    ],
    "page",
  );
  const view = render(
    <ConversationTimeline
      records={records}
      checkFork={(row) => fork.check(row.turnId!)}
      onFork={async (row) => {
        await fork.create(row.turnId!);
      }}
    />,
  );
  try {
    fireEvent.click(screen.getByRole("button", { name: i18n.t("chat.fork") }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: i18n.t("common.confirm") }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The fork result is unconfirmed",
    );
    expect(screen.getByText("Retained original answer")).toBeVisible();
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
    expect(screen.getByRole("alert")).toHaveTextContent("分叉创建结果尚未确认");
    expect(screen.queryByRole("dialog")).toBeNull();
    const trigger = screen.getByRole("button", { name: i18n.t("chat.fork") });
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("核对会话列表"),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.forkCapability).toHaveBeenCalledTimes(2);
    expect(api.forkChat).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    fork.dispose();
    await i18n.changeLanguage(language);
  }
});

it("applies reversible explicit action overrides without reviving unavailable actions", async () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "u", role: "user", content: "question" },
      {
        id: "a",
        role: "assistant",
        content: "answer",
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "turn",
            turn_seq: 1,
            ordinal: 1,
          },
        },
      },
    ],
    "overrides",
  );
  const disposables: Array<{ dispose(): void }> = [];
  const original = vi.fn();
  let rejectReplacement!: (error: Error) => void;
  const pendingReplacement = new Promise<void>((_, reject) => {
    rejectReplacement = reject;
  });
  const replacement = vi
    .fn<(context: { data: unknown }) => Promise<void>>()
    .mockReturnValue(pendingReplacement);
  disposables.push(
    chatExtensions.addAction("original", { id: "share", onClick: original }),
  );
  const view = render(<ConversationTimeline records={records} />);
  try {
    expect(
      screen.getAllByRole("button", { name: i18n.t("common.copy") }),
    ).toHaveLength(2);
    act(() => {
      disposables.push(
        chatExtensions.overrideAction(
          "hidden",
          "response",
          { builtin: "copy" },
          null,
        ),
      );
      disposables.push(
        chatExtensions.overrideAction(
          "replaced",
          "response",
          { pluginId: "original", id: "share" },
          { id: "custom-share", onClick: replacement },
        ),
      );
      disposables.push(
        chatExtensions.overrideAction(
          "unavailable",
          "response",
          { builtin: "fork" },
          { id: "custom-fork", onClick: vi.fn() },
        ),
      );
    });
    expect(
      screen.getAllByRole("button", { name: i18n.t("common.copy") }),
    ).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "share" })).toBeNull();
    expect(screen.queryByRole("button", { name: "custom-fork" })).toBeNull();
    const shareButton = screen.getByRole("button", { name: "custom-share" });
    shareButton.focus();
    fireEvent.click(shareButton);
    await waitFor(() => expect(replacement).toHaveBeenCalledOnce());
    expect(shareButton).toHaveAttribute("aria-disabled", "true");
    expect(shareButton).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "custom-share" }));
    expect(replacement).toHaveBeenCalledOnce();
    expect(original).not.toHaveBeenCalled();
    expect(replacement.mock.calls[0][0]).toMatchObject({
      data: { conversation: { ...scope, turnId: "turn" } },
    });
    let top!: { dispose(): void };
    act(() => {
      top = chatExtensions.overrideAction(
        "top",
        "response",
        { builtin: "copy" },
        { id: "custom-copy", onClick: vi.fn() },
      );
      disposables.push(top);
    });
    expect(screen.getByRole("button", { name: "custom-copy" })).toBeTruthy();
    act(() => top.dispose());
    expect(screen.queryByRole("button", { name: "custom-copy" })).toBeNull();
    expect(
      screen.getAllByRole("button", { name: i18n.t("common.copy") }),
    ).toHaveLength(1);
    act(() => chatExtensions.disposeAll("hidden"));
    expect(
      screen.getAllByRole("button", { name: i18n.t("common.copy") }),
    ).toHaveLength(2);
    let broken!: { dispose(): void };
    const consoleError = vi
      .spyOn(console, "error")
      .mockImplementation(() => {});
    try {
      act(() => {
        broken = chatExtensions.overrideAction(
          "broken",
          "response",
          { builtin: "copy" },
          {
            id: "broken-copy",
            render: () => {
              throw new Error("renderer failed");
            },
          },
        );
        disposables.push(broken);
      });
      expect(
        screen.getAllByRole("button", { name: i18n.t("common.copy") }),
      ).toHaveLength(2);
      act(() => {
        disposables.push(
          chatExtensions.overrideAction(
            "broken",
            "response",
            { builtin: "copy" },
            { id: "recovered-copy", onClick: vi.fn() },
          ),
        );
      });
      expect(
        screen.getByRole("button", { name: "recovered-copy" }),
      ).toBeEnabled();
    } finally {
      act(() => chatExtensions.disposeAll("broken"));
      consoleError.mockRestore();
    }
    act(() => chatExtensions.disposeAll("replaced"));
    expect(screen.getByRole("button", { name: "share" })).toBeTruthy();
    const freshReplacement = vi.fn();
    act(() => {
      disposables.push(
        chatExtensions.overrideAction(
          "replaced",
          "response",
          { pluginId: "original", id: "share" },
          { id: "custom-share", onClick: freshReplacement },
        ),
      );
    });
    await act(async () =>
      rejectReplacement(new Error("Disposed action failed")),
    );
    expect(
      screen.getByRole("button", { name: "custom-share" }),
    ).not.toHaveAttribute("aria-disabled");
    expect(screen.queryByText(i18n.t("chat.pluginActionFailed"))).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "custom-share" }));
    await waitFor(() => expect(freshReplacement).toHaveBeenCalledOnce());
    expect(replacement).toHaveBeenCalledOnce();
    view.rerender(
      <ConversationTimeline
        records={records}
        onFork={vi.fn()}
        forkCapabilities={{ turn: false }}
      />,
    );
    expect(screen.queryByRole("button", { name: "custom-fork" })).toBeNull();
    view.rerender(<ConversationTimeline records={records} onFork={vi.fn()} />);
    expect(screen.getByRole("button", { name: "custom-fork" })).toBeTruthy();
  } finally {
    view.unmount();
    disposables.forEach((item) => item.dispose());
  }
});

it("offers built-in copy only when a complete reply has assistant text", async () => {
  vi.mocked(copyText).mockClear();
  const records = readHistoryRecords(
    scope,
    [
      { id: "u", role: "user", content: "question" },
      { id: "r", role: "assistant", type: "reasoning", content: "thinking" },
      { id: "a", role: "assistant", type: "message", content: "answer" },
    ],
    "stream",
  );
  const view = render(<ConversationTimeline records={records.slice(0, 2)} />);
  const copyButtons = () =>
    screen.getAllByRole("button", { name: i18n.t("common.copy") });
  expect(copyButtons()).toHaveLength(1);
  view.rerender(<ConversationTimeline records={records} />);
  expect(copyButtons()).toHaveLength(2);
  fireEvent.click(copyButtons()[1]);
  await waitFor(() =>
    expect(copyText).toHaveBeenCalledWith("answer", copyOwner),
  );
});
it("does not overwrite the clipboard when a partial reply resolves to empty text", async () => {
  vi.mocked(copyText).mockClear();
  const records = readHistoryRecords(
    scope,
    [{ role: "assistant", content: "partial" }],
    "partial",
  );
  render(
    <ConversationTimeline records={records} loadCopyText={async () => "  "} />,
  );
  fireEvent.click(screen.getByRole("button", { name: i18n.t("common.copy") }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    i18n.t("chat.copyEmpty"),
  );
  expect(copyText).not.toHaveBeenCalled();
});

it.each(["unmount", "cut", "copy-success"] as const)(
  "retires a pending native message copy on %s",
  async (reason) => {
    const clipboard = await vi.importActual<
      typeof import("../../../utils/clipboard")
    >("../../../utils/clipboard");
    let finish!: () => void;
    const writeText = vi.fn(
      () =>
        new Promise<void>((resolve, reject) => {
          finish = () =>
            reason === "copy-success" ? resolve() : reject(new Error("denied"));
        }),
    );
    const exec = document.execCommand;
    const native = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    const secure = Object.getOwnPropertyDescriptor(window, "isSecureContext");
    const records = readHistoryRecords(
      scope,
      [{ role: "user", id: "u", content: "old" }],
      "page",
    );
    const view = render(<ConversationTimeline records={records} />);
    try {
      document.execCommand = vi.fn().mockReturnValue(true);
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText },
        configurable: true,
      });
      Object.defineProperty(window, "isSecureContext", {
        value: true,
        configurable: true,
      });
      vi.mocked(copyText).mockImplementationOnce(clipboard.copyText);
      const button = screen.getByRole("button", {
        name: i18n.t("common.copy"),
      });
      fireEvent.click(button);
      expect(writeText).toHaveBeenCalledWith("old");
      if (reason === "unmount") view.unmount();
      else fireEvent(document, new Event(reason === "cut" ? "cut" : "copy"));
      const pending = button.hasAttribute("aria-disabled");
      await act(async () => finish());
      expect(document.execCommand).not.toHaveBeenCalled();
      expect(screen.queryByRole("alert")).toBeNull();
      if (reason !== "unmount") {
        expect(button.title).toBe(i18n.t("common.copy"));
        expect(pending).toBe(false);
      }
    } finally {
      view.unmount();
      document.execCommand = exec;
      if (native) Object.defineProperty(navigator, "clipboard", native);
      else Reflect.deleteProperty(navigator, "clipboard");
      if (secure) Object.defineProperty(window, "isSecureContext", secure);
      else Reflect.deleteProperty(window, "isSecureContext");
    }
  },
);
