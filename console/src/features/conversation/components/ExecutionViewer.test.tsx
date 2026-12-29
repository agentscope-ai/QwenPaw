import { ConfigProvider } from "antd";
import * as downloads from "../../../utils/downloadFileFromUrl";
import { downloadFileFromUrl } from "../../../utils/downloadFileFromUrl";
import { chatApi } from "../../../api/modules/chat";
import { MessageContent } from "./MessageContent";
import {
  projectExecutionEntries,
  toolExecutionStatus,
  toolResultTiming,
} from "../domain/executionEntries";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ExecutionViewer } from "./ExecutionViewer";
import { ConversationTimeline } from "./ConversationTimeline";
import { readHistoryRecords } from "../domain/history";
import { projectEndedRecordKeys } from "../domain/turnOutcomes";
import { ReadOnlyConversationViewer } from "./ReadOnlyConversationViewer";
import type { ChatMessagePage } from "../../../api/types/chat";
import {
  executionTurnTimingKey,
  type ExecutionRecord,
} from "../domain/executionRecord";
import { projectProcessGroups } from "../domain/processGroups";
import { inboxTraceTiming, projectInboxTrace } from "../domain/inboxTrace";
import { InboxExecutionViewer } from "./InboxExecutionViewer";
import type { InboxTrace } from "../../../api/modules/console";
import { ReadOnlyExecutionContent } from "./ReadOnlyExecutionContent";
import { CodeCopyButton } from "./plugins/CodeCopyButton";
import * as clipboard from "../../../utils/clipboard";
import { SubagentHistoryPreview } from "./SubagentHistoryPreview";
import { createInstance } from "i18next";
import { I18nextProvider } from "react-i18next";
import zh from "../../../locales/zh.json";
import en from "../../../locales/en.json";
import ja from "../../../locales/ja.json";
import id from "../../../locales/id.json";
import ru from "../../../locales/ru.json";
import ptBR from "../../../locales/pt-BR.json";
import viLocale from "../../../locales/vi.json";

const copyOwner = expect.objectContaining({
  signal: expect.any(AbortSignal),
  onSuperseded: expect.any(Function),
});
const scope = { agentId: "agent", chatId: "chat" };

function openDisclosure(details: HTMLDetailsElement) {
  if (!details.open) {
    details.open = true;
    fireEvent(details, new Event("toggle"));
  }
  return details;
}

it.each(["main", "readonly"])(
  "keeps interleaved prose outside independent reasoning disclosures in %s",
  async (surface) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "r1",
          role: "assistant",
          type: "reasoning",
          content: "First reasoning",
        },
        { id: "progress", role: "assistant", content: "Intermediate reply" },
        {
          id: "r2",
          role: "assistant",
          type: "reasoning",
          content: "Second reasoning",
        },
        { id: "final", role: "assistant", content: "Final reply" },
      ].map((message, ordinal) => ({
        ...message,
        status: "completed",
        metadata: {
          qwenpaw_transcript_position: { turn_id: "one", turn_seq: 1, ordinal },
        },
      })),
      "one",
    );
    const view = render(
      surface === "main" ? (
        <ConversationTimeline records={records} />
      ) : (
        <ExecutionViewer records={records} />
      ),
    );
    if (surface === "main") {
      const process = openDisclosure(view.container.querySelector("details")!);
      expect(
        view.container.querySelectorAll("details:not(details details)"),
      ).toHaveLength(1);
      expect(process).toContainElement(
        await screen.findByText("Intermediate reply"),
      );
      const [first, second] = process.querySelectorAll("details");
      expect(first.open).toBe(false);
      expect(second.open).toBe(false);
      expect(screen.getByText("Final reply").closest("details")).toBeNull();
      return;
    }
    const [first, second] = view.container.querySelectorAll("details");
    const prose = screen.getByText("Intermediate reply");
    expect(prose).toBeVisible();
    expect(prose.closest("details")).toBeNull();
    expect(first.open).toBe(false);
    expect(second.open).toBe(false);
    first.open = true;
    fireEvent(first, new Event("toggle"));
    await waitFor(() => expect(first.querySelector("details")).not.toBeNull());
    expect(second.querySelector("details")).toBeNull();
    expect(screen.queryByText("First reasoning")).toBeNull();
    first.open = false;
    fireEvent(first, new Event("toggle"));
    expect(prose).toBeVisible();
    expect(screen.getByText("Final reply")).toBeVisible();
  },
);

it("does not hide prose across missing identity, another turn, or an interactive card", () => {
  const message = { role: "assistant", content: "Keep readable" };
  const reasoning = {
    role: "assistant",
    type: "reasoning",
    content: "Reasoning",
  };
  const position = (turn_id: string) => ({
    qwenpaw_transcript_position: { turn_id, ordinal: 0 },
  });
  for (const messages of [
    [message, reasoning],
    [
      { ...message, metadata: position("one") },
      { ...reasoning, metadata: position("two") },
    ],
    [
      message,
      { role: "assistant", type: "approval", content: "Interaction" },
      reasoning,
    ].map((item) => ({ ...item, metadata: position("one") })),
  ]) {
    const groups = projectProcessGroups(
      readHistoryRecords(scope, messages, "one"),
    );
    expect(groups[0].process).toBe(false);
  }
});

describe("read-only execution viewer", () => {
  it("rejects incomplete read-only targets before fetching and recovers on selection", async () => {
    const readPage = vi.fn().mockResolvedValue({
      messages: [{ role: "assistant", content: "Selected history" }],
      has_more: false,
    });
    const read = vi.fn().mockRejectedValue(new Error("Unexpected read"));
    const view = render(
      <ReadOnlyConversationViewer
        target={{ ...scope, agentId: "" }}
        source={{ readPage }}
      />,
    );
    try {
      expect(readPage).not.toHaveBeenCalled();
      for (const patch of [{ chatId: " " }, { turnId: " " }]) {
        view.rerender(
          <ReadOnlyConversationViewer
            target={{ ...scope, ...patch }}
            source={{ readPage }}
          />,
        );
        expect(screen.getByRole("alert")).toBeInTheDocument();
      }
      expect(readPage).not.toHaveBeenCalled();
      view.rerender(
        <ReadOnlyConversationViewer target={scope} source={{ readPage }} />,
      );
      await screen.findByText("Selected history");
      readPage.mockReturnValueOnce(new Promise(() => {}));
      fireEvent.click(screen.getByRole("button", { name: "刷新历史" }));
      for (const patch of [{ agentId: " " }, { runId: "" }]) {
        view.rerender(
          <InboxExecutionViewer
            target={{
              kind: "inbox-run",
              agentId: "owner",
              runId: "run",
              ...patch,
            }}
            source={{ read }}
          />,
        );
        expect(screen.getByRole("alert")).toBeInTheDocument();
        expect(screen.queryByText("Selected history")).toBeNull();
      }
      expect(read).not.toHaveBeenCalled();
      expect(readPage.mock.calls[1][1].aborted).toBe(true);
    } finally {
      view.unmount();
    }
  });

  it("re-reads newer history after evicting old window pages without execution commands", async () => {
    const readPage = vi.fn(
      async (_scope: unknown, _signal: AbortSignal, before?: string) => ({
        messages: [
          {
            id: before ?? "latest",
            role: "assistant",
            content: `Snapshot ${before ?? "latest"}`,
          },
        ],
        has_more: true,
        next_before: String(Number(before ?? 0) + 1),
        snapshot: "same",
      }),
    );
    const view = render(
      <ReadOnlyConversationViewer target={scope} source={{ readPage }} />,
    );
    try {
      await screen.findByText("Snapshot latest");
      for (let i = 1; i <= 3; i++) {
        fireEvent.click(screen.getByRole("button", { name: "加载更早历史" }));
        await screen.findByText(`Snapshot ${i}`);
      }
      expect(screen.queryByText("Snapshot latest")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "加载较新历史" }));
      await screen.findByText("Snapshot latest");
      expect(screen.queryByText("Snapshot 3")).toBeNull();
      expect(
        screen.queryByRole("button", { name: /发送|停止|批准/ }),
      ).toBeNull();
    } finally {
      view.unmount();
    }
  });

  it.each([
    ["another-chat", "owner", "subagent"],
    ["child", "", "subagent"],
    ["child", "   ", "subagent"],
    ["child", "owner", "chat"],
    ["child", "owner", "cron"],
  ] as const)(
    "rejects an invalid child resolution (%s, %s, %s) before reading and supports retry",
    async (id, owner, source) => {
      const chat = {
        id: "child",
        session_id: "shared-runtime",
        user_id: "user",
        channel: "console",
        created_at: null,
        updated_at: null,
      };
      const resolve = vi
        .spyOn(chatApi, "resolveChat")
        .mockResolvedValueOnce({
          agent_id: owner,
          chat: { ...chat, id, source },
        })
        .mockResolvedValueOnce({ agent_id: "owner", chat });
      const history = vi.spyOn(chatApi, "getChatMessages").mockResolvedValue({
        messages: [{ role: "assistant", content: "Recovered child" }],
        has_more: false,
      });
      const view = render(
        <SubagentHistoryPreview chatId="child" onClose={vi.fn()} />,
      );
      try {
        await screen.findByRole("alert");
        expect(history).not.toHaveBeenCalled();
        const retry = screen.getByRole("button", { name: "重试" });
        retry.focus();
        fireEvent.click(retry);
        await screen.findByText("Recovered child");
        expect(screen.getByText("子智能体只读历史")).toHaveFocus();
        expect(resolve).toHaveBeenCalledTimes(2);
        expect(history).toHaveBeenCalledExactlyOnceWith(
          "child",
          expect.objectContaining({ agentId: "owner" }),
        );
      } finally {
        view.unmount();
        resolve.mockRestore();
        history.mockRestore();
      }
    },
  );
  it("resolves a selected child chat's owner before reading and aborts the resolver on close", async () => {
    const resolve = vi.spyOn(chatApi, "resolveChat").mockResolvedValue({
      agent_id: "child-owner",
      chat: {
        id: "child-canonical",
        source: "subagent",
        session_id: "non-unique-runtime",
        user_id: "user",
        channel: "console",
        created_at: null,
        updated_at: null,
      },
    });
    const history = vi.spyOn(chatApi, "getChatMessages").mockResolvedValue({
      messages: [{ role: "assistant", content: "Child snapshot" }],
      has_more: false,
    });
    const view = render(
      <SubagentHistoryPreview chatId=" " onClose={vi.fn()} />,
    );
    try {
      await screen.findByRole("alert");
      expect(resolve).not.toHaveBeenCalled();
      expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
      view.rerender(
        <SubagentHistoryPreview chatId="child-canonical" onClose={vi.fn()} />,
      );
      await screen.findByText("Child snapshot");
      expect(resolve).toHaveBeenCalledWith("child-canonical", {
        signal: expect.any(AbortSignal),
      });
      expect(history).toHaveBeenCalledWith(
        "child-canonical",
        expect.objectContaining({
          agentId: "child-owner",
          signal: expect.any(AbortSignal),
        }),
      );
      expect(
        screen.queryByRole("button", { name: /发送|停止|批准/ }),
      ).toBeNull();
      view.unmount();
      expect(resolve.mock.calls[0][1]?.signal?.aborted).toBe(true);
    } finally {
      view.unmount();
      resolve.mockRestore();
      history.mockRestore();
    }
  });
  it("keeps the clipboard intact for a blank read-only snapshot", async () => {
    const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(undefined);
    try {
      const records = readHistoryRecords(
        scope,
        [{ role: "assistant", content: "  " }],
        "blank",
      );
      render(<ReadOnlyExecutionContent records={records} />);
      fireEvent.click(screen.getByRole("button", { name: "复制当前快照" }));
      expect(await screen.findByText("暂无可复制的内容")).toBeVisible();
      expect(copy).not.toHaveBeenCalled();
    } finally {
      copy.mockRestore();
    }
  });
  it("copies and previews the loaded read-only snapshot without exposing execution actions", async () => {
    const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(undefined);
    const records = readHistoryRecords(
      scope,
      [{ role: "assistant", content: "Loaded snapshot" }],
      "snapshot",
    );
    const view = render(<ReadOnlyExecutionContent records={records} />);
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Read-only file body", {
        headers: { "Content-Type": "text/plain" },
      }),
    );
    try {
      fireEvent.click(screen.getByRole("button", { name: "复制当前快照" }));
      await screen.findByText("已复制当前快照");
      expect(copy).toHaveBeenCalledWith("Loaded snapshot", copyOwner);
      copy.mockRejectedValueOnce(new Error("denied"));
      fireEvent.click(screen.getByRole("button", { name: "复制当前快照" }));
      await screen.findByText("复制失败，可选择文本后手动复制");
      let finishCopy!: () => void;
      copy.mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            finishCopy = resolve;
          }),
      );
      const copyButton = screen.getByRole("button", { name: "复制当前快照" });
      copyButton.focus();
      fireEvent.click(copyButton);
      expect(copyButton).toBeEnabled();
      expect(copyButton).toHaveAttribute("aria-disabled", "true");
      expect(copyButton).toHaveFocus();
      fireEvent.click(copyButton);
      expect(copy).toHaveBeenCalledTimes(3);
      view.rerender(
        <ReadOnlyExecutionContent
          records={readHistoryRecords(
            scope,
            [{ role: "assistant", content: "Refreshed snapshot" }],
            "refreshed",
          )}
        />,
      );
      expect(copy.mock.calls[2][1]?.signal.aborted).toBe(true);
      expect(copyButton).not.toHaveAttribute("aria-disabled");
      await act(async () => finishCopy());
      expect(screen.queryByText("已复制当前快照")).toBeNull();
      expect(screen.queryByText("复制失败，可选择文本后手动复制")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "复制当前快照" }));
      await screen.findByText("已复制当前快照");
      expect(copy).toHaveBeenLastCalledWith("Refreshed snapshot", copyOwner);
      view.rerender(
        <ReadOnlyExecutionContent
          records={readHistoryRecords(
            scope,
            [
              {
                role: "assistant",
                content: [
                  {
                    type: "file",
                    file_url: "/tmp/trace.txt",
                    filename: "trace.txt",
                  },
                ],
              },
            ],
            "file",
          )}
        />,
      );
      expect(screen.queryByText("已复制当前快照")).toBeNull();
      fireEvent.click(screen.getByRole("link", { name: "trace.txt" }));
      await act(async () => {
        await vi.dynamicImportSettled();
      });
      await screen.findByText("Read-only file body");
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("/files/preview/"),
        { signal: expect.any(AbortSignal) },
      );
      expect(
        screen.queryByRole("button", { name: /发送|停止|分叉/ }),
      ).toBeNull();
    } finally {
      view.unmount();
      copy.mockRestore();
      fetch.mockRestore();
    }
  });
  it("projects original inbox blocks without losing duplicates or unknown events and pairs tools only by IDs", () => {
    const target = {
      kind: "inbox-run" as const,
      agentId: "agent",
      runId: "run",
    };
    const trace: InboxTrace = {
      run_id: "run",
      created_at: 1,
      completed_at: 5,
      status: "completed",
      meta: {},
      events: [
        {
          at: 1,
          event: {
            id: "duplicate",
            role: "assistant",
            content: [
              { type: "text", text: "Same answer" },
              {
                type: "tool_use",
                id: "call",
                name: "lookup",
                input: { query: "value" },
              },
            ],
          },
        },
        {
          at: 2,
          event: {
            role: "tool",
            content: [
              {
                type: "tool_result",
                tool_use_id: "call",
                name: "lookup",
                output: [{ type: "text", text: "Found" }],
              },
            ],
          },
        },
        {
          at: 3,
          event: { id: "duplicate", role: "assistant", content: "Same answer" },
        },
        {
          at: 4,
          event: {
            role: "assistant",
            content: [{ type: "custom_card", payload: { value: 42 } }],
          },
        },
        { at: 5, event: { event: "opaque", extra: "kept" } },
      ],
    };
    const original = structuredClone(trace);
    const records = projectInboxTrace(target, trace);
    expect(records).toHaveLength(6);
    expect(new Set(records.map((record) => record.key)).size).toBe(6);
    expect(records.every((record) => !("chatId" in record.scope))).toBe(true);
    const tool = projectExecutionEntries(records).find((entry) => entry.tool)!;
    expect(tool.tool?.callData?.arguments).toEqual({ query: "value" });
    expect(tool.tool?.resultData?.output).toEqual([
      { type: "text", text: "Found" },
    ]);
    expect(records[4].message.content).toEqual([
      { type: "data", data: { type: "custom_card", payload: { value: 42 } } },
    ]);
    expect(records[5].message.content).toEqual([
      { type: "data", data: { event: "opaque", extra: "kept" } },
    ]);
    expect(trace).toEqual(original);
    const withoutIds = structuredClone(trace);
    withoutIds.events = [
      {
        at: 1,
        event: {
          role: "assistant",
          content: [{ type: "tool_use", name: "lookup", input: "input" }],
        },
      },
      {
        at: 2,
        event: {
          role: "tool",
          content: [{ type: "tool_result", name: "lookup", output: "output" }],
        },
      },
    ];
    expect(
      projectExecutionEntries(projectInboxTrace(target, withoutIds)).every(
        (entry) => !entry.tool,
      ),
    ).toBe(true);
    expect(() =>
      projectInboxTrace({ ...target, runId: "other" }, trace),
    ).toThrow("身份");
  });

  it("checks the trace owner when supplied without requiring it for scheduled runs", () => {
    const scope = { kind: "inbox-run" as const, agentId: "A", runId: "shared" };
    const trace: InboxTrace = {
      run_id: "shared",
      created_at: 10,
      completed_at: 15,
      status: "completed",
      meta: {},
      events: [{ at: 12, event: { role: "assistant", content: "result" } }],
    };
    for (const meta of [{}, { agent_id: null }, { agent_id: "A" }]) {
      expect(projectInboxTrace(scope, { ...trace, meta })).toHaveLength(1);
    }
    expect(() =>
      projectInboxTrace(scope, { ...trace, meta: { agent_id: "B" } }),
    ).toThrow();
  });

  it.each([
    ["wrong owner", { meta: { agent_id: "B" } }],
    ["missing event", { events: [{ at: 1, event: null }] }],
    ["invalid event list", { events: {} }],
    ["invalid diagnostic", { error: { message: "not text" } }],
  ])(
    "keeps the last readable result on invalid inbox refresh (%s) and can recover",
    async (_, patch) => {
      const snapshot = (text: string) => ({
        run_id: "r",
        created_at: 1,
        completed_at: 3,
        status: "success",
        meta: { agent_id: "A" },
        events: [{ at: 2, event: { role: "assistant", content: text } }],
      });
      const read = vi
        .fn()
        .mockResolvedValueOnce(snapshot("verified result"))
        .mockResolvedValueOnce({ ...snapshot("invalid result"), ...patch })
        .mockResolvedValueOnce(snapshot("refreshed result"));
      const view = render(
        <InboxExecutionViewer
          target={{ kind: "inbox-run", agentId: "A", runId: "r" }}
          source={{ read }}
        />,
      );
      try {
        await screen.findByText("verified result");
        const refresh = screen.getByRole("button", { name: "刷新轨迹" });
        fireEvent.click(refresh);
        await screen.findByRole("alert");
        expect(screen.getByText("verified result")).toBeVisible();
        expect(screen.queryByText("invalid result")).toBeNull();
        fireEvent.click(refresh);
        await screen.findByText("refreshed result");
        expect(screen.queryByRole("alert")).toBeNull();
        expect(screen.queryByText("verified result")).toBeNull();
        expect(read).toHaveBeenCalledTimes(3);
      } finally {
        view.unmount();
      }
    },
  );

  it("retains refresh focus without repeating an inbox read or stealing focus on failure", async () => {
    const read = vi
      .fn()
      .mockResolvedValueOnce({
        run_id: "r",
        status: "success",
        created_at: 1,
        events: [],
      })
      .mockRejectedValueOnce(new Error("offline"));
    const view = render(
      <InboxExecutionViewer
        target={{ kind: "inbox-run", agentId: "A", runId: "r" }}
        source={{ read }}
      />,
    );
    try {
      const refresh = screen.getByRole("button", { name: "刷新轨迹" });
      await waitFor(() =>
        expect(refresh).not.toHaveAttribute("aria-disabled", "true"),
      );
      await waitFor(() => expect(refresh).toBeEnabled());
      refresh.focus();
      fireEvent.click(refresh);
      expect(refresh).toHaveAttribute("aria-disabled", "true");
      expect(refresh).toBeEnabled();
      fireEvent.click(refresh);
      await screen.findByRole("alert");
      expect(refresh).toHaveFocus();
      expect(read).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
    }
  });

  it("omits missing inbox thinking status but keeps unconfirmed tool results visible", async () => {
    const scope = { kind: "inbox-run" as const, agentId: "A", runId: "run" };
    const trace: InboxTrace = {
      run_id: "run",
      created_at: 1,
      completed_at: 3,
      status: "success",
      meta: {},
      events: [
        {
          at: 1,
          event: {
            role: "assistant",
            content: [{ type: "thinking", thinking: "notes" }],
          },
        },
      ],
    };
    const view = render(
      <ExecutionViewer records={projectInboxTrace(scope, trace)} />,
    );
    const process = view.container.querySelector("details")!;
    expect(process.querySelector("summary")).not.toHaveTextContent(
      "执行结果待确认",
    );
    process.open = true;
    fireEvent(process, new Event("toggle"));
    await screen.findByText("思考过程");
    expect(screen.queryByText("执行结果待确认")).toBeNull();
    view.rerender(
      <ExecutionViewer
        records={projectInboxTrace(scope, {
          ...trace,
          events: [
            ...trace.events,
            {
              at: 2,
              event: {
                role: "assistant",
                content: [
                  { type: "tool_use", id: "c", name: "lookup", input: {} },
                ],
              },
            },
          ],
        })}
      />,
    );
    expect(process.querySelector("summary")).toHaveTextContent(
      "执行结果待确认",
    );
    view.unmount();
  });

  it.each([
    ["running", "running", "执行中"],
    ["timeout", "running", "执行结果待确认"],
    ["cancelled", "running", "执行结果待确认"],
    ["success", "running", "执行结果待确认"],
    ["error", "error", "执行失败"],
    ["success", "failed", "执行失败"],
    ["cancelled", "interrupted", "已中断"],
  ])(
    "shows inbox tool result state in collapsed and expanded views (%s, %s)",
    async (status, state, label) => {
      const scope = { kind: "inbox-run" as const, agentId: "A", runId: "r" };
      const records = projectInboxTrace(scope, {
        run_id: "r",
        status,
        created_at: 1,
        completed_at: status === "running" ? null : 3,
        meta: {},
        events: [
          {
            at: 2,
            event: {
              role: "tool",
              content: [
                {
                  type: "tool_result",
                  id: "call",
                  name: "lookup",
                  state,
                  output: "partial",
                },
              ],
            },
          },
        ],
      });
      const view = render(<ExecutionViewer records={records} />);
      const process = view.container.querySelector("details")!;
      expect(process.querySelector("summary")).toHaveTextContent(label);
      process.open = true;
      fireEvent(process, new Event("toggle"));
      await screen.findByText("lookup");
      expect(
        process.querySelector("details")?.querySelector("summary"),
      ).toHaveTextContent(label);
      view.unmount();
    },
  );

  it("uses only a valid finalized trace interval, never its message timestamps", () => {
    const trace: InboxTrace = {
      run_id: "r",
      created_at: 1000.5,
      completed_at: 1074.5,
      status: "timeout",
      meta: {},
      events: [{ at: 42, event: { content: "single message" } }],
    };
    expect(inboxTraceTiming(trace)).toEqual({
      durationMs: 74000,
      source: "server",
    });
    for (const patch of [
      { completed_at: null },
      { created_at: NaN },
      { completed_at: Infinity },
      { created_at: -1 },
      { completed_at: 990 },
      { status: "running" },
    ]) {
      expect(inboxTraceTiming({ ...trace, ...patch })).toBeUndefined();
    }
  });

  it("renders raw session media in inbox traces without exposing base64 or consuming unrelated data", async () => {
    const target = { kind: "inbox-run" as const, agentId: "owner", runId: "r" };
    const media = (media_type: string, url: string) => ({
      type: "data",
      source: { type: "url", media_type, url },
    });
    const opaque = { type: "data", data: { note: "ordinary data" } };
    const trace: InboxTrace = {
      run_id: "r",
      status: "completed",
      created_at: 1,
      completed_at: 3,
      meta: {},
      events: [
        {
          at: 1,
          event: {
            role: "user",
            content: [
              { type: "text", text: "Review the recording" },
              {
                type: "data",
                filename: "voice.wav",
                source: {
                  type: "base64",
                  media_type: "audio/wav",
                  data: "UklGRg==",
                },
              },
              media("video/mp4", "https://example.org/movie.mp4"),
              media("application/pdf", "https://example.org/report.pdf"),
            ],
          },
        },
        {
          at: 2,
          event: {
            role: "assistant",
            content: [
              media("image/png", "https://example.org/chart.png"),
              opaque,
            ],
          },
        },
      ],
    };
    const before = structuredClone(trace);
    const view = render(
      <InboxExecutionViewer
        target={target}
        source={{ read: async () => trace }}
      />,
    );
    try {
      await screen.findByText("Review the recording");
      const tray = view.container.querySelector("[data-user-attachments]");
      expect(tray?.querySelector("audio")).toHaveAttribute(
        "src",
        "data:audio/wav;base64,UklGRg==",
      );
      expect(tray?.querySelector("video")).toHaveAttribute(
        "src",
        "https://example.org/movie.mp4",
      );
      expect(
        screen
          .getByRole("link", { name: "report.pdf" })
          .closest("[data-user-attachments]"),
      ).toBe(tray);
      expect(
        screen.getByRole("img", { name: "chart.png" }),
      ).toBeInTheDocument();
      expect(view.container).not.toHaveTextContent("UklGRg==");
      expect(view.container).toHaveTextContent("ordinary data");
      expect(trace).toEqual(before);
    } finally {
      view.unmount();
    }
  });

  it("downloads structured inbox documents locally without opening a file drawer", async () => {
    const trace: InboxTrace = {
      run_id: "r",
      created_at: 1,
      completed_at: 2,
      status: "completed",
      meta: {},
      events: [
        {
          at: 1,
          event: {
            role: "user",
            content: [
              { type: "text", text: "Read this document" },
              {
                type: "data",
                file_name: "report.pdf",
                source: {
                  type: "base64",
                  media_type: "application/pdf",
                  data: "JVBE\nRi0=",
                },
              },
              {
                type: "data",
                source: {
                  type: "base64",
                  media_type: "text/plain",
                  data: "SGk=",
                },
              },
            ],
          },
        },
      ],
    };
    const original = structuredClone(trace);
    const downloader = vi
      .spyOn(downloads, "downloadFileFromUrl")
      .mockResolvedValue();
    const view = render(
      <InboxExecutionViewer
        target={{ kind: "inbox-run", agentId: "owner", runId: "r" }}
        source={{ read: async () => trace }}
      />,
    );
    try {
      await screen.findByText("Read this document");
      const tray = view.container.querySelector<HTMLElement>(
        "[data-user-attachments]",
      )!;
      for (const [name, bytes] of [
        ["report.pdf", "JVBERi0="],
        ["file.txt", "SGk="],
      ]) {
        const link = within(tray).getByRole("link", { name });
        expect(link).toHaveAttribute(
          "href",
          "data:application/octet-stream;base64," + bytes,
        );
        expect(link).toHaveAttribute("download", name);
        expect(link).not.toHaveAttribute("target");
        const click = vi.fn((event: Event) => event.preventDefault());
        link.addEventListener("click", click);
        fireEvent.click(
          within(tray).getByRole("button", { name: new RegExp(name) }),
        );
        expect(click).toHaveBeenCalledOnce();
        expect(screen.queryByRole("dialog")).toBeNull();
        expect(view.container).not.toHaveTextContent(bytes);
      }
      expect(downloader).not.toHaveBeenCalled();
      expect(trace).toEqual(original);
    } finally {
      view.unmount();
      downloader.mockRestore();
    }
  });

  it("keeps malformed inline documents and untrusted data URLs unavailable", () => {
    const source = { type: "base64", media_type: "text/plain" };
    render(
      <MessageContent
        user
        content={[
          { type: "file", file_url: "data:text/plain;base64,SGk=" },
          ...["bad?", "a", "a=b=", "SGk=="].map((data) => ({
            type: "file",
            source: { ...source, data },
          })),
        ]}
      />,
    );
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getAllByRole("status")).toHaveLength(5);
  });

  it("keeps attachments in one tray per inbox user event without joining adjacent requests", async () => {
    const target = { kind: "inbox-run" as const, agentId: "owner", runId: "r" };
    const file = {
      type: "file",
      file_url: "/reports/summary.pdf",
      file_name: "summary.pdf",
    };
    const video = {
      type: "video",
      source: { type: "url", url: "https://example.com/movie.mp4" },
    };
    const trace: InboxTrace = {
      run_id: "r",
      status: "completed",
      created_at: 1,
      completed_at: 3,
      meta: {},
      events: [
        {
          at: 1,
          event: {
            id: "same",
            role: "user",
            content: [
              video,
              { type: "text", text: "Read these" },
              file,
              "And summarize",
            ],
          },
        },
        { at: 2, event: { id: "same", role: "user", content: [file, file] } },
        { at: 3, event: { role: "assistant", content: "Done" } },
      ],
    };
    const baseline = structuredClone(trace);
    const read = vi.fn().mockResolvedValue(trace);
    const view = render(
      <InboxExecutionViewer target={target} source={{ read }} />,
    );
    await screen.findByText("Done");
    const users = view.container.querySelectorAll('article[data-role="user"]');
    expect(users).toHaveLength(2);
    expect(users[0].querySelector("[data-user-text]")).toHaveTextContent(
      "Read these",
    );
    expect(users[0].querySelector("[data-user-text]")).toHaveTextContent(
      "And summarize",
    );
    expect(users[0].querySelector("[data-user-text] figure")).toBeNull();
    expect(
      users[0].querySelector("[data-user-attachments] video"),
    ).toHaveAttribute("controls");
    expect(
      users[0].querySelectorAll("[data-user-attachments] figure"),
    ).toHaveLength(2);
    expect(users[1].querySelector("[data-user-text]")).toBeNull();
    expect(
      users[1].querySelectorAll("[data-user-attachments] figure"),
    ).toHaveLength(2);
    expect(read).toHaveBeenCalledOnce();
    expect(trace).toEqual(baseline);
    view.unmount();
  });

  it.each(["main", "readonly"])(
    "keeps an assistant artifact visible before later process steps in %s",
    async (surface) => {
      const records = readHistoryRecords(
        scope,
        [
          {
            role: "assistant",
            content: [
              { type: "text", text: "Report" },
              {
                type: "file",
                file_url: "/reports/summary.pdf",
                file_name: "summary.pdf",
              },
            ],
          },
          { role: "assistant", content: "Progress" },
          { role: "assistant", type: "reasoning", content: "Checking" },
          { role: "assistant", content: "Done" },
        ].map((msg, ordinal) => ({
          ...msg,
          id: String(ordinal),
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "one",
              turn_seq: 1,
              ordinal,
            },
          },
        })),
        "one",
      );
      const view = render(
        surface === "main" ? (
          <ConversationTimeline records={records} />
        ) : (
          <ExecutionViewer records={records} />
        ),
      );
      expect(screen.getByText("Done")).toBeVisible();
      expect(
        screen.getByRole("link", { name: "summary.pdf" }).closest("details"),
      ).toBeNull();
      expect(screen.getByText("Report")).toBeVisible();
      if (surface === "main") {
        expect(screen.queryByText("Progress")).toBeNull();
        const process = openDisclosure(
          view.container.querySelector("details")!,
        );
        expect(process).toContainElement(await screen.findByText("Progress"));
      } else expect(screen.getByText("Progress")).toBeVisible();
      view.unmount();
    },
  );

  it("copies inbox diagnostics with or without events and drops obsolete feedback on refresh", async () => {
    const i18n = createInstance();
    await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
    const snapshot = {
      run_id: "r",
      created_at: 1,
      completed_at: 2,
      status: "error",
      meta: {},
      events: [],
    };
    const read = vi
      .fn()
      .mockResolvedValueOnce({ ...snapshot, error: "First error" })
      .mockResolvedValueOnce({ ...snapshot, error: "Next error" })
      .mockResolvedValueOnce({
        ...snapshot,
        error: "Last error",
        events: [
          { at: 1, event: { role: "assistant", content: "Partial reply" } },
        ],
      })
      .mockResolvedValueOnce({ ...snapshot, error: "  " });
    const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(undefined);
    const view = render(
      <I18nextProvider i18n={i18n}>
        <InboxExecutionViewer
          target={{ kind: "inbox-run", agentId: "A", runId: "r" }}
          source={{ read }}
        />
      </I18nextProvider>,
    );
    try {
      await screen.findByText("First error");
      const copyButton = screen.getByRole("button", { name: "复制当前快照" });
      const refresh = screen.getByRole("button", { name: "刷新轨迹" });
      expect(copyButton).toBeEnabled();
      fireEvent.click(copyButton);
      await screen.findByText("已复制当前快照");
      expect(copy).toHaveBeenLastCalledWith("First error", copyOwner);
      fireEvent.click(refresh);
      await screen.findByText("Next error");
      expect(screen.queryByText("已复制当前快照")).toBeNull();
      fireEvent.click(screen.getByText(zh.chat.composer.stopDetails));
      const detail = screen.getByRole("region", {
        name: zh.chat.composer.stopDetails,
      });
      expect(detail).toHaveTextContent("Next error");
      expect(detail).not.toHaveAttribute("tabindex");
      fireEvent.click(refresh);
      await screen.findByText("Partial reply");
      fireEvent.click(copyButton);
      await screen.findByText("已复制当前快照");
      expect(copy).toHaveBeenLastCalledWith(
        "Partial reply\n\nLast error",
        copyOwner,
      );
      fireEvent.click(refresh);
      await waitFor(() => expect(copyButton).toBeDisabled());
      expect(screen.queryByText(zh.chat.composer.stopDetails)).toBeNull();
      expect(screen.getByText(zh.conversationViewer.emptyTrace)).toBeVisible();
      expect(read).toHaveBeenCalledTimes(4);
    } finally {
      view.unmount();
      copy.mockRestore();
    }
  });

  it("separates a failed trace fetch from a timed out execution and keeps the last snapshot on retry", async () => {
    const i18n = createInstance();
    await i18n.init({
      lng: "zh",
      resources: { zh: { translation: zh }, en: { translation: en } },
    });
    const trace: InboxTrace = {
      run_id: "r",
      created_at: 1000,
      completed_at: 1074,
      status: "timeout",
      meta: {},
      events: [
        { at: 5, event: { role: "assistant", content: "Snapshot text" } },
      ],
      error: "Diagnostic detail",
    };
    const read = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(trace)
      .mockImplementationOnce(() => {
        throw new Error("offline");
      })
      .mockResolvedValueOnce({
        ...trace,
        status: "success",
        error: undefined,
        completed_at: 1002,
      });
    const view = render(
      <I18nextProvider i18n={i18n}>
        <InboxExecutionViewer
          target={{ kind: "inbox-run", agentId: "owner", runId: "r" }}
          source={{ read }}
        />
      </I18nextProvider>,
    );
    try {
      expect(await screen.findByRole("alert")).toHaveTextContent(
        zh.conversationViewer.traceUnavailable,
      );
      expect(screen.queryByText(/读取中|已有快照/)).toBeNull();
      const refresh = screen.getByRole("button", { name: "刷新轨迹" });
      fireEvent.click(refresh);
      await screen.findByText("Snapshot text");
      expect(screen.getByText(/执行轨迹快照 · 执行超时/)).toBeVisible();
      expect(screen.getByTitle("服务端耗时")).toHaveTextContent("1分 14秒");
      expect(screen.getByRole("article")).not.toHaveTextContent("1分");
      expect(screen.getByText("Diagnostic detail")).not.toBeVisible();
      fireEvent.click(screen.getByText(zh.chat.composer.stopDetails));
      expect(screen.getByText("Diagnostic detail")).toBeVisible();
      fireEvent.click(refresh);
      expect(await screen.findByRole("alert")).toHaveTextContent(
        zh.conversationViewer.traceError,
      );
      expect(screen.getByText("Snapshot text")).toBeVisible();
      await act(async () => {
        await i18n.changeLanguage("en");
      });
      expect(screen.getByText(/Timed out/)).toBeVisible();
      fireEvent.click(refresh);
      await screen.findByText("2.0 s");
      expect(screen.queryByText("Diagnostic detail")).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(read).toHaveBeenCalledTimes(4);
    } finally {
      view.unmount();
    }
  });

  it("reads inbox runs with explicit ownership, ignores old responses and retains a readable snapshot on a mismatched refresh", async () => {
    let resolve!: (response: Response) => void;
    const stale = new Promise<Response>((done) => {
      resolve = done;
    });
    const trace: InboxTrace = {
      run_id: "new/run",
      created_at: 1,
      completed_at: null,
      status: "running",
      meta: {},
      events: [
        { at: 1, event: { role: "assistant", content: "Inbox snapshot" } },
      ],
    };
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockReturnValueOnce(stale)
      .mockResolvedValueOnce(Response.json(trace))
      .mockResolvedValueOnce(Response.json({ ...trace, run_id: "wrong" }));
    const view = render(
      <InboxExecutionViewer
        target={{ kind: "inbox-run", agentId: "old", runId: "old" }}
      />,
    );
    const signal = fetch.mock.calls[0][1]?.signal;
    view.rerender(
      <InboxExecutionViewer
        target={{ kind: "inbox-run", agentId: "owner", runId: "new/run" }}
      />,
    );
    try {
      await screen.findByText("Inbox snapshot");
      expect(signal?.aborted).toBe(true);
      expect(String(fetch.mock.calls[1][0])).toContain(
        "/console/inbox/traces/new%2Frun",
      );
      expect(
        new Headers(fetch.mock.calls[1][1]?.headers).get("X-Agent-Id"),
      ).toBe("owner");
      expect(fetch.mock.calls[1][1]?.method ?? "GET").toBe("GET");
      await act(async () =>
        resolve(
          Response.json({
            ...trace,
            run_id: "old",
            events: [
              { at: 1, event: { role: "assistant", content: "Stale inbox" } },
            ],
          }),
        ),
      );
      expect(screen.queryByText("Stale inbox")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "刷新轨迹" }));
      await screen.findByRole("alert");
      expect(screen.getByText("Inbox snapshot")).toBeInTheDocument();
      expect(screen.queryByRole("textbox")).toBeNull();
      expect(
        screen.queryByRole("button", { name: /发送|停止|批准/ }),
      ).toBeNull();
    } finally {
      view.unmount();
      fetch.mockRestore();
    }
  });
  it("keeps inbox runs separate from chats and other runs even when tool, turn and raw IDs coincide", () => {
    const sources = [
      scope,
      {
        kind: "inbox-run" as const,
        agentId: scope.agentId,
        runId: scope.chatId,
      },
      {
        kind: "inbox-run" as const,
        agentId: scope.agentId,
        runId: "second-run",
      },
    ];
    const records: ExecutionRecord[] = sources.flatMap((source, index) => [
      {
        scope: source,
        key: `call-${index}`,
        message: {
          role: "assistant",
          type: "function_call",
          content: [
            {
              type: "data",
              data: { call_id: "same", name: "lookup", arguments: {} },
            },
          ],
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 0,
            },
          },
        },
      },
      {
        scope: source,
        key: `result-${index}`,
        message: {
          role: "assistant",
          type: "function_call_output",
          content: [
            {
              type: "data",
              data: {
                call_id: "same",
                name: "lookup",
                output: `output-${index}`,
                state: "success",
              },
            },
          ],
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 1,
            },
          },
        },
      },
    ]);
    expect(
      projectExecutionEntries(records).map((entry) =>
        entry.records.map((record) => record.key),
      ),
    ).toEqual([
      ["call-0", "result-0"],
      ["call-1", "result-1"],
      ["call-2", "result-2"],
    ]);
    expect(projectProcessGroups(records)).toHaveLength(3);
    const unpersistedTurns = records.slice(0, 2).map((record, index) => ({
      ...record,
      message: {
        ...record.message,
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: `different-${index}`,
            ordinal: 0,
          },
        },
      },
    }));
    expect(projectExecutionEntries(unpersistedTurns)).toHaveLength(2);
    expect(
      new Set(sources.map((source) => executionTurnTimingKey(source, "turn")))
        .size,
    ).toBe(3);
    const view = render(<ExecutionViewer records={records} />);
    expect(view.container.querySelectorAll("details > summary")).toHaveLength(
      3,
    );
    expect(screen.getAllByText(/执行过程/)).toHaveLength(2);
    expect(screen.queryByRole("textbox")).toBeNull();
  });
  it("does not suggest older history after exhausting pages without the selected turn", async () => {
    const readPage = async (
      _scope: unknown,
      _signal: AbortSignal,
      before?: string,
    ): Promise<ChatMessagePage> => ({
      messages: [
        {
          id: before ?? "latest",
          role: "assistant",
          content: "Different turn",
          metadata: {
            qwenpaw_transcript_position: { turn_id: "other", ordinal: 0 },
          },
        },
      ],
      has_more: !before,
      next_before: before ? undefined : "older",
      snapshot: "snapshot",
    });
    const view = render(
      <ReadOnlyConversationViewer
        target={{ ...scope, turnId: "wanted" }}
        source={{ readPage }}
      />,
    );
    try {
      const older = { name: "加载更早历史" };
      fireEvent.click(await screen.findByRole("button", older));
      await waitFor(() =>
        expect(screen.queryByRole("button", older)).toBeNull(),
      );
      expect(screen.getByText("当前历史窗口未包含指定执行。")).toBeVisible();
      expect(screen.queryByText("Different turn")).toBeNull();
    } finally {
      view.unmount();
    }
  });

  it("loads an explicit target through a read-only source, filters known turns and paginates without exposing commands", async () => {
    const readPage = vi
      .fn()
      .mockResolvedValueOnce({
        messages: [
          {
            id: "other",
            role: "assistant",
            content: "Different turn",
            metadata: {
              qwenpaw_transcript_position: { turn_id: "other", ordinal: 0 },
            },
          },
          {
            id: "target",
            role: "assistant",
            content: "Selected execution",
            metadata: {
              qwenpaw_transcript_position: { turn_id: "wanted", ordinal: 1 },
            },
          },
        ],
        has_more: true,
        next_before: "older",
        snapshot: "snapshot",
      })
      .mockResolvedValueOnce({
        messages: [
          {
            id: "older",
            role: "user",
            content: "Selected request",
            metadata: {
              qwenpaw_transcript_position: { turn_id: "wanted", ordinal: 0 },
            },
          },
        ],
        has_more: false,
        snapshot: "snapshot",
      });
    const view = render(
      <ReadOnlyConversationViewer
        target={{ ...scope, turnId: "wanted" }}
        source={{ readPage }}
      />,
    );
    try {
      await screen.findByText("Selected execution");
      expect(screen.queryByText("Different turn")).toBeNull();
      expect(readPage).toHaveBeenCalledWith(
        scope,
        expect.any(AbortSignal),
        undefined,
      );
      expect(screen.queryByRole("textbox")).toBeNull();
      expect(
        screen.queryByRole("button", { name: /发送|停止|批准|分叉/ }),
      ).toBeNull();
      const older = screen.getByRole("button", { name: "加载更早历史" });
      older.focus();
      fireEvent.click(older);
      expect(older).toHaveAttribute("aria-disabled", "true");
      expect(older).toBeEnabled();
      fireEvent.click(older);
      await screen.findByText("Selected request");
      expect(readPage).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("button", { name: "刷新历史" })).toHaveFocus();
      expect(readPage).toHaveBeenLastCalledWith(
        scope,
        expect.any(AbortSignal),
        "older",
      );
    } finally {
      view.unmount();
    }
  });

  it("cancels the old target and rejects late history, explicitly downgrading missing turn associations", async () => {
    let resolve!: (page: ChatMessagePage) => void;
    const stale = new Promise<ChatMessagePage>((done) => {
      resolve = done;
    });
    const readPage = vi
      .fn()
      .mockReturnValueOnce(stale)
      .mockResolvedValueOnce({
        messages: [
          { id: "new", role: "assistant", content: "New agent history" },
        ],
        has_more: false,
      });
    const source = { readPage };
    const view = render(
      <ReadOnlyConversationViewer target={scope} source={source} />,
    );
    const signal = readPage.mock.calls[0][1] as AbortSignal;
    view.rerender(
      <ReadOnlyConversationViewer
        target={{
          agentId: "different",
          chatId: scope.chatId,
          turnId: "unknown-turn",
        }}
        source={source}
      />,
    );
    try {
      await screen.findByText("New agent history");
      expect(signal.aborted).toBe(true);
      expect(
        screen.getByText("当前历史缺少执行关联，暂展示会话级历史快照"),
      ).toBeInTheDocument();
      await act(async () =>
        resolve({
          messages: [
            { id: "late", role: "assistant", content: "Old agent history" },
          ],
          has_more: false,
        }),
      );
      expect(screen.queryByText("Old agent history")).toBeNull();
      expect(readPage).toHaveBeenLastCalledWith(
        { agentId: "different", chatId: scope.chatId },
        expect.any(AbortSignal),
        undefined,
      );
    } finally {
      view.unmount();
    }
  });
  it("shows timing on collapsed traces, never on individual text messages", () => {
    const records = readHistoryRecords(
      scope,
      [
        { id: "text", role: "assistant", type: "message", content: "Answer" },
        { id: "tool", role: "tool", name: "search", content: "tool output" },
      ],
      "one",
    );
    render(
      <ExecutionViewer
        records={records}
        timingByMessage={{
          [records[0].key]: { durationMs: 9000, source: "server" },
          [records[1].key]: { durationMs: 1250, source: "server" },
        }}
      />,
    );
    expect(screen.getByText("Answer")).toBeInTheDocument();
    expect(screen.getByText("1.3 s")).toBeInTheDocument();
    expect(screen.queryByText("9.0 s")).not.toBeInTheDocument();
    expect(screen.queryByText("tool output")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /send|stop|fork|发送|停止|分叉/i }),
    ).not.toBeInTheDocument();
  });

  it("preserves manual expansion during record updates and retains unknown content", async () => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "tool",
          role: "tool",
          name: "search",
          content: [{ type: "future", payload: "kept" }],
        },
      ],
      "one",
    );
    const view = render(<ExecutionViewer records={records} />);
    const details = screen.getByText("search").closest("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    await waitFor(() => expect(screen.getByText(/kept/)).toBeInTheDocument());
    view.rerender(
      <ExecutionViewer records={records.map((record) => ({ ...record }))} />,
    );
    expect(details.open).toBe(true);
    expect(screen.queryByTitle("服务端耗时")).not.toBeInTheDocument();
  });
});

it.each([
  ["Command failed with exit code 2.\n[stderr]\nusage", {}, "failed"],
  ["example: Command failed with exit code 2.", {}, "unknown"],
  ["Command failed with exit code 2.", { exit_code: 0 }, "completed"],
  ["ok", { exit_code: 7 }, "failed"],
  ["ok", { state: "cancelled" }, "interrupted"],
  ["ok", {}, "unknown"],
] as const)("reads legacy command evidence %s %j", (text, fields, expected) => {
  const result = toolRecord("r", "plugin_call_output", "cmd");
  Object.assign(result.content[0].data, {
    name: "execute_shell_command",
    state: "running",
    output: JSON.stringify([{ type: "text", text }]),
    ...fields,
  });
  const records = readHistoryRecords(scope, [result], "page");
  expect(toolExecutionStatus(projectExecutionEntries(records)[0].tool!)).toBe(
    expected,
  );
});

it("keeps paired tool evidence across out-of-order delivery and history reload", () => {
  const call = toolRecord("a", "plugin_call", "cmd");
  const result = toolRecord("b", "plugin_call_output", "cmd");
  Object.assign(call.content[0].data, { name: "execute_shell_command" });
  Object.assign(result.content[0].data, {
    name: "execute_shell_command",
    state: "running",
    output: [{ type: "text", text: "Command failed with exit code 2." }],
  });
  for (const source of ["live", "page"] as const) {
    const records = readHistoryRecords(
      scope,
      source === "live" ? [result, call] : [call, result],
      source,
    );
    const entries = projectExecutionEntries(records);
    expect(entries).toHaveLength(1);
    expect(toolExecutionStatus(entries[0].tool!)).toBe("failed");
  }
  const partial = readHistoryRecords(
    scope,
    [{ ...result, status: "in_progress" }],
    "live",
  );
  expect(toolExecutionStatus(projectExecutionEntries(partial)[0].tool!)).toBe(
    "running",
  );
});

it("shows distinct safe tool summaries inside the interactive turn", async () => {
  const i18n = createInstance();
  await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
  const inputs = [
    ["execute_shell_command", { command: "uname -a" }],
    ["execute_shell_command", { command: "curl --token topsecret" }],
    ["grep_search", { pattern: "needle" }],
    ["write_file", { file_path: "demo.txt", content: "one\ntwo" }],
  ] as const;
  const records = readHistoryRecords(
    scope,
    inputs.flatMap(([name, args], i) =>
      ["plugin_call", "plugin_call_output"].map((type, j) => ({
        ...toolRecord(String(i) + j, type, String(i)),
        content: [
          {
            type: "data",
            data: {
              name,
              call_id: String(i),
              ...(j ? { output: "ok" } : { arguments: JSON.stringify(args) }),
            },
          },
        ],
        metadata: {
          qwenpaw_transcript_position: { turn_id: "t", ordinal: i * 2 + j },
        },
      })),
    ),
    "page",
  );
  const preview = vi.fn();
  const view = render(
    <I18nextProvider i18n={i18n}>
      <ConversationTimeline records={records} onPreviewToolFile={preview} />
    </I18nextProvider>,
  );
  const outer = view.container.querySelector("details")!;
  openDisclosure(outer);
  expect(await screen.findByText(/uname -a/)).toBeVisible();
  expect(outer).not.toHaveTextContent("topsecret");
  expect(outer).toHaveTextContent("needle");
  expect(outer).toHaveTextContent("2行");
  fireEvent.click(screen.getByRole("button", { name: /demo.txt.*预览/ }));
  expect(preview).toHaveBeenCalledWith("demo.txt", expect.any(HTMLElement));
  expect(outer.open).toBe(true);
  expect(outer.querySelector("details[open]")).toBeNull();
});

function toolRecord(
  id: string,
  type: string,
  callId: string,
  extra: Record<string, unknown> = {},
) {
  return {
    id,
    role: type.endsWith("_output") ? "tool" : "assistant",
    type,
    status: "completed",
    content: [
      {
        type: "data",
        data: {
          call_id: callId,
          name: "search",
          ...(type.endsWith("_output")
            ? { output: "result" }
            : { arguments: "query" }),
        },
      },
    ],
    ...extra,
  };
}
it.each(["main", "readonly"])(
  "keeps prose and attention steps outside consecutive successes in %s",
  async (surface) => {
    const steps = ["first", "second", "running", "third", "failed", "last"];
    const records = readHistoryRecords(
      scope,
      steps
        .flatMap((name) => {
          const input = toolRecord(`${name}-call`, "plugin_call", name, {
            content: [{ type: "data", data: { call_id: name, name } }],
          });
          const output = toolRecord(
            `${name}-result`,
            "plugin_call_output",
            name,
            {
              status:
                name === "running"
                  ? "in_progress"
                  : name === "failed"
                  ? "failed"
                  : "completed",
              content: [
                {
                  type: "data",
                  data: { call_id: name, name, output: `${name} output` },
                },
              ],
            },
          );
          return name === "third"
            ? [
                {
                  id: "prose",
                  role: "assistant",
                  content: "Progress is readable",
                },
                input,
                output,
              ]
            : [input, output];
        })
        .map((message, ordinal) => ({
          ...message,
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "one",
              turn_seq: 1,
              ordinal,
            },
          },
        })),
      "one",
    );
    const Viewer = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(
      <Viewer
        records={records}
        timingByTurn={{
          [executionTurnTimingKey(scope, "one")]: {
            source: "server",
            durationMs: 4200,
          },
        }}
      />,
    );
    const prose = screen.getByText("Progress is readable");
    expect(prose).toBeVisible();
    expect(prose.closest("details")).toBeNull();
    if (surface === "main") {
      const process = view.container.querySelector("details")!;
      expect(
        view.container.querySelectorAll("details:not(details details)"),
      ).toHaveLength(1);
      expect(process.querySelector("summary")).not.toHaveTextContent("4.2 s");
      openDisclosure(process);
      expect(
        [...process.querySelectorAll(":scope details > summary")].map(
          (step) => step.textContent,
        ),
      ).toEqual(steps);
      expect(
        within(process).getByText("running").closest("summary"),
      ).toHaveAttribute("data-status", "running");
      expect(
        within(process).getByText("failed").closest("summary"),
      ).toHaveAttribute("data-status", "failed");
      return;
    }
    for (const state of ["running", "failed"]) {
      const summary = screen.getByText(state).closest("summary");
      expect(summary).toHaveAttribute("data-status", state);
      const marker = summary?.querySelector("svg.lucide-chevron-right");
      expect(marker).toHaveAttribute("aria-hidden", "true");
    }
    const success = view.container.querySelector("details")!;
    expect(success.open).toBe(false);
    const successSummary = success.querySelector("summary");
    expect(successSummary).toHaveTextContent(/^执行完成 · 4\.2 s$/);
    const marker = successSummary?.querySelector("svg.lucide-chevron-right");
    expect(marker).toHaveAttribute("aria-hidden", "true");
    success.open = true;
    fireEvent(success, new Event("toggle"));
    await screen.findByText("first");
    expect(
      [...success.querySelectorAll("summary[data-status=completed]")].map(
        (step) => step.querySelector("[title]")?.getAttribute("title"),
      ),
    ).toEqual(["first", "second"]);
  },
);

it("remembers a reopened tool when its result joins an open success group", async () => {
  const records = readHistoryRecords(
    scope,
    [
      toolRecord("first", "plugin_call_output", "first"),
      toolRecord("second-call", "plugin_call", "second"),
      toolRecord("second-output", "plugin_call_output", "second", {
        status: "in_progress",
      }),
    ].map((message, ordinal) => ({
      ...message,
      metadata: { qwenpaw_transcript_position: { turn_id: "one", ordinal } },
    })),
    "one",
  );
  const view = render(<ExecutionViewer records={records} />);
  const [success, running] = view.container.querySelectorAll("details");
  success.open = true;
  fireEvent(success, new Event("toggle"));
  running.open = true;
  fireEvent(running, new Event("toggle"));
  await screen.findByText("query");
  const inner = running.querySelector("details")!;
  inner.open = false;
  fireEvent(inner, new Event("toggle"));
  inner.open = true;
  fireEvent(inner, new Event("toggle"));
  view.rerender(
    <ExecutionViewer
      records={records.map((record, index) =>
        index === 2
          ? { ...record, message: { ...record.message, status: "completed" } }
          : record,
      )}
    />,
  );
  expect(view.container.querySelector("details")).toBe(success);
  expect(success.open).toBe(true);
  const next = success.querySelectorAll("details")[1];
  expect(next.querySelector("summary")).toHaveAttribute(
    "data-status",
    "completed",
  );
  expect(next.open).toBe(true);
});

it("only joins adjacent successful steps with the same verified turn", () => {
  const records = readHistoryRecords(
    scope,
    ["one", "one", undefined, undefined, "two", "three", "three"].map(
      (turn_id, ordinal) =>
        toolRecord(
          `result-${ordinal}`,
          "plugin_call_output",
          `tool-${ordinal}`,
          {
            metadata: turn_id
              ? { qwenpaw_transcript_position: { turn_id, ordinal } }
              : undefined,
          },
        ),
    ),
    "page",
  );
  expect(
    projectProcessGroups(records).map((group) => group.entries.length),
  ).toEqual([2, 1, 1, 1, 2]);
});

it.each([
  [{ response_id: "r", message_id: "m", status: "completed" }, {}, "unknown"],
  [{ provider_item_id: "item" }, {}, "unknown"],
  [{ provider_item_id: "item" }, { state: "interrupted" }, "interrupted"],
  [{ provider_item_id: "item" }, { state: "success" }, "completed"],
  [{ provider_item_id: "item" }, { is_error: false }, "completed"],
] as const)(
  "does not infer tool success from third-party history delivery: %j %j",
  (origin, data, expected) => {
    const result = toolRecord("r", "plugin_call_output", "call", {
      role: "assistant",
      metadata: { metadata: { third_party_backend: "codex", ...origin } },
    });
    Object.assign(result.content[0].data, data);
    const records = readHistoryRecords(scope, [result], "page");
    expect(toolExecutionStatus(projectExecutionEntries(records)[0].tool!)).toBe(
      expected,
    );
  },
);

it("accepts server tool timing only for a terminal harness result", () => {
  const result = toolRecord("r", "plugin_call_output", "call");
  const data = result.content[0].data;
  Object.assign(data, { duration_ms: 340 });
  const timing = () =>
    toolResultTiming(readHistoryRecords(scope, [result], "page")[0]);
  expect(timing()).toBeUndefined();
  Object.assign(data, { provider_type: "commandExecution" });
  result.status = "in_progress";
  expect(timing()).toBeUndefined();
  result.status = "completed";
  expect(timing()).toEqual({ source: "server", durationMs: 340 });
  Object.assign(data, { duration_ms: 0 });
  expect(timing()).toEqual({ source: "server", durationMs: 0 });
  Object.assign(data, { duration_ms: Number.MAX_SAFE_INTEGER + 1 });
  expect(timing()).toBeUndefined();
});

it.each([
  { data: { state: "failed" }, expected: "failed" },
  { data: { is_error: true, permission_denied: true }, expected: "failed" },
  { data: { is_error: true }, expected: "failed" },
  { data: { is_error: false }, expected: "completed" },
  {
    data: { provider_type: "commandExecution", status: "declined" },
    expected: "failed",
  },
  {
    data: {
      provider_type: "commandExecution",
      status: "completed",
      duration_ms: 2300,
    },
    expected: "completed",
  },
  {
    data: {
      provider_type: "commandExecution",
      status: "failed",
      duration_ms: 2300,
    },
    expected: "failed",
  },
  {
    data: {
      provider_type: "commandExecution",
      status: "interrupted",
      duration_ms: -5,
    },
    expected: "interrupted",
  },
  {
    data: {
      provider_type: "commandExecution",
      status: "completed",
      duration_ms: "2300",
    },
    expected: "completed",
  },
  {
    data: { output: { is_error: true, status: "failed", duration_ms: 2300 } },
    expected: "completed",
  },
])(
  "uses harness tool evidence inside completed envelopes: $data",
  async ({ data, expected }) => {
    const result = toolRecord("r", "plugin_call_output", "call");
    Object.assign(result.content[0].data, data);
    const records = readHistoryRecords(
      scope,
      [toolRecord("c", "plugin_call", "call"), result],
      "page",
    );
    const view = render(
      <ExecutionViewer
        records={records}
        timingByMessage={{
          [records[1].key]: { source: "local-observation", durationMs: 800 },
        }}
      />,
    );
    try {
      const process = view.container.querySelector("details")!;
      const summaryStatus = process.querySelector("summary");
      if (expected === "completed")
        expect(summaryStatus).not.toHaveAttribute("data-status");
      else expect(summaryStatus).toHaveAttribute("data-status", expected);
      expect(process.querySelector("summary")).not.toHaveTextContent("2.3 s");
      process.open = true;
      fireEvent(process, new Event("toggle"));
      await waitFor(() =>
        expect(process.querySelector("details")).not.toBeNull(),
      );
      const summary = process
        .querySelector("details")
        ?.querySelector("summary");
      expect(summary).toHaveAttribute("data-status", expected);
      expect(summary).toHaveTextContent(
        "duration_ms" in data && data.duration_ms === 2300
          ? "2.3 s"
          : "已观察 0.8 s",
      );
    } finally {
      view.unmount();
    }
  },
);

it("pairs matching tool identities, preserves scope and does not infer success from delivered arguments", () => {
  const records = readHistoryRecords(
    scope,
    [
      toolRecord("call", "plugin_call", "id"),
      toolRecord("result", "plugin_call_output", "id"),
    ],
    "one",
  );
  const entries = projectExecutionEntries(records);
  expect(entries).toHaveLength(1);
  expect(entries[0].records).toEqual(records);
  expect(toolExecutionStatus(entries[0].tool!)).toBe("completed");
  for (const state of ["cancelled", "canceled"]) {
    expect(
      toolExecutionStatus({ ...entries[0].tool!, resultData: { state } }),
    ).toBe("interrupted");
  }
  expect(
    toolExecutionStatus({
      ...entries[0].tool!,
      resultData: { state: "denied" },
    }),
  ).toBe("failed");
  expect(
    toolExecutionStatus({
      ...entries[0].tool!,
      resultData: { state: "interrupted" },
    }),
  ).toBe("interrupted");
  expect(
    toolExecutionStatus(projectExecutionEntries(records.slice(0, 1))[0].tool!),
  ).toBe("unknown");
  const other = readHistoryRecords(
    { ...scope, agentId: "other" },
    [toolRecord("other", "plugin_call_output", "id")],
    "other",
  );
  expect(projectExecutionEntries([records[0], ...other])).toHaveLength(2);
  expect(
    projectExecutionEntries([...records, { ...records[0], key: "duplicate" }]),
  ).toHaveLength(3);
  const turns = readHistoryRecords(
    scope,
    [
      toolRecord("call", "plugin_call", "id"),
      { id: "user", role: "user", content: "next turn" },
      toolRecord("result", "plugin_call_output", "id"),
    ],
    "turns",
  );
  expect(projectExecutionEntries(turns)).toHaveLength(3);
  const withSteer = readHistoryRecords(
    scope,
    [
      toolRecord("call", "plugin_call", "id"),
      {
        id: "steer",
        role: "user",
        content: "continue",
        metadata: { input_kind: "steer" },
      },
      toolRecord("result", "plugin_call_output", "id"),
    ],
    "steer",
  );
  expect(
    projectExecutionEntries(withSteer).filter((entry) => entry.tool),
  ).toHaveLength(1);
  expect(projectExecutionEntries(withSteer)[0].records).toHaveLength(2);
});
it("renders paired input/output in one read-only collapsed card and retains expansion on streamed updates", async () => {
  const records = readHistoryRecords(
    scope,
    [
      toolRecord("call", "plugin_call", "id"),
      toolRecord("result", "plugin_call_output", "id", {
        status: "in_progress",
      }),
    ],
    "one",
  );
  const view = render(
    <ExecutionViewer
      records={records}
      timingByMessage={{
        [records[1].key]: { durationMs: 1500, source: "server" },
      }}
    />,
  );
  expect(view.container.querySelectorAll("details")).toHaveLength(1);
  expect(screen.queryByText("1.5 s")).toBeNull();
  expect(screen.queryByText("query")).toBeNull();
  const details = view.container.querySelector("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  await waitFor(() => expect(screen.getByText("query")).toBeInTheDocument());
  expect(screen.getByText("result")).toBeInTheDocument();
  expect(screen.getByText("1.5 s")).toBeVisible();
  const completed = records.map((record) => ({
    ...record,
    message: { ...record.message, status: "completed" },
  }));
  view.rerender(<ExecutionViewer records={completed} />);
  expect(details.open).toBe(true);
  expect(screen.queryByRole("button")).toBeNull();
});

it("renders typed media and protects local URL construction without changing remote URLs", () => {
  const preview = vi
    .spyOn(chatApi, "filePreviewUrl")
    .mockImplementation(
      (path) =>
        `/api/files/preview/${path.replace(/^\/+/, "")}?token=test-token`,
    );
  try {
    const view = render(
      <MessageContent
        content={[
          {
            type: "image",
            image_url: "C:\\media\\photo #1.png",
            filename: "photo",
          },
          {
            type: "audio",
            data: "https://example.com/voice.mp3",
            filename: "voice",
          },
          { type: "video", video_url: "/media/movie.mp4", filename: "movie" },
          { type: "file", file_url: "/media/report.pdf", filename: "report" },
          {
            type: "file",
            file_url: "javascript:alert(1)",
            filename: "blocked",
          },
          { type: "future", payload: "preserved" },
        ]}
      />,
    );
    expect(
      screen.getByRole("img", { name: "photo" }).getAttribute("src"),
    ).toContain("C%3A/media/photo%20%231.png");
    expect(view.container.querySelector("audio")).toHaveAttribute(
      "src",
      "https://example.com/voice.mp3",
    );
    expect(view.container.querySelector("video")).toHaveAttribute("controls");
    expect(screen.getByRole("link", { name: "report" })).toHaveAttribute(
      "download",
      "report",
    );
    expect(screen.queryByRole("link", { name: "blocked" })).toBeNull();
    expect(screen.getByText(/preserved/)).toBeInTheDocument();
    expect(preview).not.toHaveBeenCalledWith(
      expect.stringContaining("example.com"),
    );
  } finally {
    preview.mockRestore();
  }
});
it("keeps local media names readable without changing the stored path", () => {
  const prefix = "ebfcc3a572c64e8eaed445da6b65785d_";
  const name = "音频 #1 %20.wav";
  const stored = prefix + name;
  const view = render(
    <MessageContent
      content={[
        { type: "audio", audio_url: "C:\\workspace\\media\\" + stored },
        { type: "image", image_url: "/work/media/" + prefix + "photo.png" },
        {
          type: "video",
          video_url: "/work/media/" + prefix + "demo.mp4",
          filename: "clip.mp4",
        },
        { type: "file", file_url: "/docs/" + stored },
        {
          type: "audio",
          audio_url:
            "https://example.org/media/" + prefix + "voice.wav?token=abc",
        },
      ]}
    />,
  );
  const audio = screen.getByLabelText(name, { selector: "audio" });
  expect(audio.getAttribute("src")).toContain(encodeURIComponent(stored));
  expect(screen.getByRole("img", { name: "photo.png" })).toBeInTheDocument();
  expect(
    screen.getByLabelText("clip.mp4", { selector: "video" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: stored })).toBeInTheDocument();
  expect(
    screen.getByLabelText(prefix + "voice.wav", { selector: "audio" }),
  ).toBeInTheDocument();
  fireEvent.error(audio);
  expect(screen.getByRole("link", { name })).toHaveAttribute("download", name);
  expect(view.container.querySelectorAll("audio")).toHaveLength(1);
});

it("uses readable names for empty or malformed attachment metadata", () => {
  const stored = "ebfcc3a572c64e8eaed445da6b65785d_voice.wav";
  const open = vi.fn();
  render(
    <MessageContent
      user
      onOpenFile={open}
      content={[
        { type: "audio", audio_url: "/media/" + stored, filename: "" },
        { type: "video", video_url: "/media/v.mp4", fileName: "clip.mp4" },
        {
          type: "image",
          image_url: "/media/i.png",
          filename: " ",
          file_name: "photo.png",
        },
        {
          type: "file",
          file_id: "/media/f.txt",
          file_name: {},
          fileName: "report.txt",
        },
      ]}
    />,
  );
  const audio = screen.getByLabelText("voice.wav", { selector: "audio" });
  expect(audio.getAttribute("src")).toContain(stored);
  fireEvent.error(audio);
  expect(screen.getByRole("link", { name: "voice.wav" })).toHaveAttribute(
    "download",
    "voice.wav",
  );
  expect(
    screen.getByLabelText("clip.mp4", { selector: "video" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "photo.png" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "report.txt" }));
  expect(open).toHaveBeenCalledWith(
    expect.objectContaining({ name: "report.txt", path: "/media/f.txt" }),
    expect.any(HTMLElement),
  );
});

it("opens historical file_id attachments while respecting explicit URLs and invalid paths", () => {
  const open = vi.fn();
  const path = "/media/old #1.txt";
  render(
    <MessageContent
      user
      onOpenFile={open}
      content={[
        { type: "file", file_id: path, fileName: "notes.txt" },
        { type: "file", file_url: "", file_id: "/media/empty.txt" },
        {
          type: "file",
          file_url: "/media/current.txt",
          file_id: "/media/old.txt",
        },
        { type: "file", file_id: "../blocked.txt" },
        {
          type: "file",
          file_url: "javascript:bad",
          file_id: "/media/other.txt",
        },
        { type: "audio", audio_url: "", data: "https://example.org/track.mp3" },
      ]}
    />,
  );
  const link = screen.getByRole("link", { name: "notes.txt" });
  expect(link).toHaveAttribute("download", "notes.txt");
  fireEvent.click(link);
  expect(open).toHaveBeenCalledExactlyOnceWith(
    {
      path,
      name: "notes.txt",
      url: expect.stringContaining("media/old%20%231.txt"),
    },
    link,
  );
  expect(screen.getByRole("link", { name: "empty.txt" })).toBeVisible();
  expect(screen.getByRole("link", { name: "current.txt" })).toBeVisible();
  expect(
    screen.getByLabelText("track.mp3", { selector: "audio" }),
  ).toHaveAttribute("src", "https://example.org/track.mp3");
  expect(screen.getAllByRole("link")).toHaveLength(4);
});

it("keeps malformed local paths isolated from text and valid Unicode attachments", () => {
  render(
    <MessageContent
      user
      content={[
        { type: "text", text: "Still readable" },
        { type: "audio", audio_url: "/media/\ud800.wav", filename: "bad.wav" },
        { type: "file", file_url: "/media/🎵.txt" },
      ]}
    />,
  );
  expect(screen.getByText("Still readable")).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("bad.wav");
  expect(screen.getByRole("link")).toHaveTextContent("🎵.txt");
  expect(screen.getByRole("link").getAttribute("href")).toContain(
    encodeURIComponent("🎵.txt"),
  );
});

it.each([true, false])(
  "tracks each attachment across reordering and replacement (user=%s)",
  (user) => {
    const one = { type: "audio", audio_url: "/media/one.wav" };
    const two = { type: "audio", audio_url: "/media/two.wav" };
    const row = (...content: (typeof one)[]) => (
      <MessageContent user={user} content={content} />
    );
    const view = render(row(one, two));
    const player = screen.getByLabelText("one.wav", { selector: "audio" });
    fireEvent.error(screen.getByLabelText("two.wav", { selector: "audio" }));
    view.rerender(row({ ...two }, { ...one }));
    expect(screen.getByLabelText("one.wav", { selector: "audio" })).toBe(
      player,
    );
    expect(
      screen.getByRole("button", { name: /(?:重试|retry) two\.wav/i }),
    ).toBeVisible();
    view.rerender(row(one));
    view.rerender(row(one, two));
    expect(
      screen.getByLabelText("two.wav", { selector: "audio" }),
    ).toBeVisible();
  },
);

it("keeps independent duplicate players when inserting another attachment", () => {
  const audio = { type: "audio", audio_url: "/media/one.wav" };
  const view = render(<MessageContent user content={[audio, audio]} />);
  const [first, second] = view.container.querySelectorAll("audio");
  fireEvent.error(second);
  view.rerender(
    <MessageContent
      user
      content={[{ type: "file", file_url: "/media/data.csv" }, audio, audio]}
    />,
  );
  expect(view.container.querySelectorAll("audio")).toHaveLength(1);
  expect(view.container.querySelector("audio")).toBe(first);
  expect(
    screen.getByRole("button", { name: /(?:重试|retry) one\.wav/i }),
  ).toBeVisible();
});

it("keeps full names and keyboard actions on a user recording through preview errors", () => {
  const name = "2026_12_16_项目里程碑讨论记录_上午第一场会议录音.wav";
  const view = render(
    <MessageContent
      user
      content={[
        { type: "audio", audio_url: "/media/voice.wav", filename: name },
      ]}
    />,
  );
  const link = screen.getByRole("link", { name });
  const download = screen.getByRole("button", { name: /会议录音.wav/ });
  expect(link).toHaveAttribute("title", name);
  expect(link).toHaveAttribute("download", name);
  expect(download.getAttribute("title")).toMatch(/下载|download/i);
  download.focus();
  fireEvent.error(view.container.querySelector("audio")!);
  expect(download).toHaveFocus();
  expect(link).toBeVisible();
});

it("identifies individual downloads and retries in a mixed attachment message", () => {
  const view = render(
    <MessageContent
      user
      content={[
        { type: "audio", audio_url: "https://example.org/notes.wav" },
        { type: "video", video_url: "https://example.org/sample.mp4" },
      ]}
    />,
  );
  fireEvent.error(view.container.querySelector("audio")!);
  fireEvent.error(view.container.querySelector("video")!);
  for (const file of ["notes.wav", "sample.mp4"]) {
    const group = screen.getByRole("figure", { name: file });
    const download = within(group).getByRole("button", {
      name: (label) => /下载|download/i.test(label) && label.endsWith(file),
    });
    expect(download).toBeEnabled();
  }
  const retryVideo = () =>
    screen.getByRole("button", { name: /(?:重试|retry) sample\.mp4/i });
  retryVideo().focus();
  fireEvent.click(retryVideo());
  const video = view.container.querySelector("video")!;
  expect(video).toHaveFocus();
  fireEvent.error(video);
  expect(retryVideo()).toHaveFocus();
  expect(view.container.querySelector("audio")).toBeNull();
  const retryAudio = screen.getByRole("button", {
    name: /(?:重试|retry) notes\.wav/i,
  });
  fireEvent.click(retryVideo());
  retryAudio.focus();
  fireEvent.error(view.container.querySelector("video")!);
  expect(retryAudio).toHaveFocus();
});

it("returns focus between image preview and retry without stealing it from another attachment", () => {
  render(
    <MessageContent
      user
      content={[
        { type: "image", image_url: "/media/chart.png" },
        { type: "file", file_url: "/media/data.csv" },
      ]}
    />,
  );
  const image = () => screen.getByRole("img", { name: "chart.png" });
  const preview = () =>
    screen.getByRole("button", { name: /(?:预览|preview) chart\.png/i });
  const retry = () =>
    screen.getByRole("button", { name: /(?:重试|retry) chart\.png/i });
  preview().focus();
  fireEvent.error(image());
  expect(retry()).toHaveFocus();
  fireEvent.click(retry());
  expect(preview()).toHaveFocus();
  const file = screen.getByRole("link", { name: "data.csv" });
  file.focus();
  fireEvent.error(image());
  expect(file).toHaveFocus();
});

it("reports media failure and supports retry and a changed source", () => {
  const view = render(
    <MessageContent
      content={{
        type: "video",
        video_url: "https://example.com/one.mp4",
        filename: "movie",
      }}
    />,
  );
  fireEvent.error(view.container.querySelector("video")!);
  expect(view.container.querySelector("video")).toBeNull();
  expect(screen.getByRole("button", { name: /下载|download/i })).toBeEnabled();
  expect(screen.getByRole("link", { name: "movie" })).toHaveAttribute(
    "href",
    "https://example.com/one.mp4",
  );
  fireEvent.click(screen.getByRole("button", { name: /重试|retry/i }));
  expect(view.container.querySelector("video")).toBeInTheDocument();
  fireEvent.error(view.container.querySelector("video")!);
  view.rerender(
    <MessageContent
      content={{
        type: "video",
        video_url: "https://example.com/two.mp4",
        filename: "movie",
      }}
    />,
  );
  expect(view.container.querySelector("video")).toHaveAttribute(
    "src",
    "https://example.com/two.mp4",
  );
});

it("keeps file preview, size and download recovery inside the separate user attachment", async () => {
  const name = "weekly_readership_breakdown_2026-12-15.csv";
  const url = "https://example.com/data.csv";
  const download = vi
    .spyOn(downloads, "downloadFileFromUrl")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce();
  const open = vi.fn();
  const view = render(
    <MessageContent
      user
      onOpenFile={open}
      content={[
        { type: "text", text: "Summarize the report" },
        { type: "file", file_url: url, filename: name, file_size: 8192 },
      ]}
    />,
  );
  try {
    const figure = screen.getByRole("figure", { name });
    expect(figure.closest("[data-user-attachments]")).not.toBeNull();
    expect(figure).not.toHaveTextContent("Summarize the report");
    const file = within(figure);
    expect(file.getByText("8 KB")).toBeVisible();
    const link = file.getByRole("link", { name });
    fireEvent.click(link);
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({ url, name }),
      link,
    );
    const button = file.getByRole("button", {
      name: (label) => label.endsWith(name),
    });
    fireEvent.click(button);
    await file.findByRole("alert");
    expect(button).toHaveAttribute("aria-busy", "false");
    fireEvent.click(button);
    await waitFor(() => expect(download).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "false"));
    expect(download).toHaveBeenLastCalledWith(url, name);
    expect(file.queryByRole("alert")).toBeNull();
    expect(open).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    download.mockRestore();
  }
});

it("uses the shared desktop/browser downloader without adding credentials to external media", async () => {
  const i18n = createInstance();
  await i18n.init({
    lng: "zh",
    resources: { zh: { translation: zh }, en: { translation: en } },
  });
  const downloader = vi
    .spyOn(downloads, "downloadFileFromUrl")
    .mockResolvedValue();
  try {
    render(
      <I18nextProvider i18n={i18n}>
        <MessageContent
          content={{
            type: "audio",
            data: "https://example.com/voice.mp3",
            filename: "voice.mp3",
          }}
        />
      </I18nextProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /下载|download/i }));
    await waitFor(() =>
      expect(downloadFileFromUrl).toHaveBeenCalledExactlyOnceWith(
        "https://example.com/voice.mp3",
        "voice.mp3",
      ),
    );
    const button = screen.getByRole("button", { name: /下载|download/i });
    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "false"));
    button.focus();
    downloader.mockRejectedValueOnce(new downloads.DownloadCancelledError());
    fireEvent.click(button);
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAttribute("aria-busy", "true");
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "false"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    downloader.mockRejectedValueOnce(new Error("Download failed"));
    fireEvent.click(button);
    await screen.findByRole("alert");
    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "false"));
    expect(screen.getByRole("alert")).toHaveTextContent(
      zh.files.downloadFailed,
    );
    await act(async () => {
      await i18n.changeLanguage("en");
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      en.files.downloadFailed,
    );
    expect(button).toHaveAccessibleName("Download voice.mp3");
    downloader.mockResolvedValueOnce();
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "false"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(downloader).toHaveBeenCalledTimes(4);
    expect(button).toHaveFocus();
  } finally {
    downloader.mockRestore();
  }
});

it.each(["retry", "focus", "pointer", "escape", "click"])(
  "keeps a pending message reference scoped to the reader's latest action (%s)",
  async (action) => {
    const open = vi.fn();
    let finish!: (response: Response) => void;
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementationOnce(
        () =>
          new Promise<Response>((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValueOnce(Response.json({ project_dir: "/next" }));
    const records = readHistoryRecords(
      scope,
      [
        { id: "one", role: "user", content: "src/first.ts:2" },
        { id: "two", role: "user", content: "src/second.ts:7" },
      ],
      "page",
    );
    const view = render(
      <ExecutionViewer records={records} onOpenFile={open} />,
    );
    try {
      const first = screen.getByRole("button", { name: "first.ts · 2" });
      const second = screen.getByRole("button", { name: "second.ts · 7" });
      first.focus();
      fireEvent.click(first);
      await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
      const signal = fetcher.mock.calls[0][1]?.signal;
      if (action === "retry") {
        expect(first).toBeEnabled();
        expect(first).toHaveAttribute("aria-disabled", "true");
        expect(first).toHaveAttribute("aria-busy", "true");
        fireEvent.click(first);
        await act(async () => finish(Response.json({}, { status: 404 })));
        await screen.findByRole("alert");
        expect(first).toHaveFocus();
        expect(first).not.toHaveAttribute("aria-disabled");
        expect(fetcher).toHaveBeenCalledOnce();
        fireEvent.click(first);
        await waitFor(() => expect(open).toHaveBeenCalledOnce());
        expect(screen.queryByRole("alert")).toBeNull();
        return;
      }
      if (action === "focus") act(() => second.focus());
      else if (action === "pointer") fireEvent.pointerDown(second);
      else if (action === "click") fireEvent.click(second);
      else fireEvent.keyDown(first, { key: "Escape" });
      expect(signal?.aborted).toBe(true);
      expect(first).toHaveAttribute("aria-busy", "false");
      if (action !== "click") fireEvent.click(second);
      await waitFor(() => expect(open).toHaveBeenCalledOnce());
      expect(open).toHaveBeenCalledWith(
        scope,
        expect.objectContaining({ path: "/next/src/second.ts" }),
        second,
      );
      await act(async () => finish(Response.json({ project_dir: "/stale" })));
      expect(open).toHaveBeenCalledOnce();
      expect(screen.queryByRole("alert")).toBeNull();
    } finally {
      view.unmount();
      fetcher.mockRestore();
    }
  },
);

it("passes file preview intent with the owning conversation and never dispatches a global event", async () => {
  const open = vi.fn();
  const globalEvent = vi.spyOn(window, "dispatchEvent");
  const fetcher = vi.spyOn(globalThis, "fetch");
  try {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "attachment",
          role: "user",
          content: [
            {
              type: "text",
              text: '/skills @ "/project/work notes/a.ts" please',
            },
            {
              type: "file",
              file_url: "https://example.com/report.pdf",
              filename: "report.pdf",
            },
          ],
        },
      ],
      "one",
    );
    const view = render(
      <ExecutionViewer records={records} onOpenFile={open} />,
    );
    const link = screen.getByRole("link", { name: "report.pdf" });
    fireEvent.click(link);
    expect(open).toHaveBeenCalledWith(
      scope,
      {
        url: "https://example.com/report.pdf",
        path: "https://example.com/report.pdf",
        name: "report.pdf",
      },
      link,
    );
    const reference = screen.getByRole("button", { name: /^a\.ts$/ });
    expect(reference.parentElement).toHaveTextContent("/skills a.ts please");
    expect(reference).toHaveAttribute(
      "title",
      expect.stringContaining("/project/work notes/a.ts"),
    );
    expect(view.container).not.toHaveTextContent("/project/work notes/a.ts");
    expect(open).toHaveBeenCalledTimes(1);
    fireEvent.click(reference);
    await waitFor(() => expect(open).toHaveBeenCalledTimes(2));
    expect(open).toHaveBeenLastCalledWith(
      scope,
      {
        path: "/project/work notes/a.ts",
        name: "a.ts",
        url: expect.stringContaining(
          "/files/preview/project/work%20notes/a.ts",
        ),
      },
      reference,
    );
    expect(
      screen.queryByRole("dialog", { name: /引用详情/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /保存|删除|发送/ }),
    ).not.toBeInTheDocument();
    expect(fetcher).not.toHaveBeenCalled();
    let resolveOld!: (response: Response) => void;
    fetcher
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveOld = resolve;
          }),
      )
      .mockResolvedValue(Response.json({ project_dir: "/other-project" }));
    const relative = (owner: typeof scope) =>
      readHistoryRecords(
        owner,
        [{ id: "relative", role: "user", content: "src/app.ts:2-4" }],
        "relative",
      );
    view.rerender(
      <ExecutionViewer records={relative(scope)} onOpenFile={open} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "app.ts · 2–4" }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    const options = fetcher.mock.calls[0][1]!;
    expect(new Headers(options.headers).get("X-Agent-Id")).toBe(scope.agentId);
    expect(new Headers(options.headers).get("X-Chat-Id")).toBe(scope.chatId);
    const nextScope = { agentId: "other-agent", chatId: "other-chat" };
    view.rerender(
      <ExecutionViewer records={relative(nextScope)} onOpenFile={open} />,
    );
    expect(options.signal?.aborted).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "app.ts · 2–4" }));
    await waitFor(() => expect(open).toHaveBeenCalledTimes(3));
    expect(open).toHaveBeenLastCalledWith(
      nextScope,
      expect.objectContaining({ path: "/other-project/src/app.ts" }),
      expect.any(HTMLElement),
    );
    await act(async () =>
      resolveOld(Response.json({ project_dir: "/obsolete" })),
    );
    expect(open).toHaveBeenCalledTimes(3);
    fetcher.mockRejectedValueOnce(new Error("offline"));
    fireEvent.click(screen.getByRole("button", { name: "app.ts · 2–4" }));
    await screen.findByRole("alert");
    const retry = screen.getByRole("button", { name: "app.ts · 2–4" });
    expect(retry).not.toBeDisabled();
    expect(open).toHaveBeenCalledTimes(3);
    fetcher.mockResolvedValueOnce(
      Response.json({ project_dir: "/other-project" }),
    );
    fireEvent.click(retry);
    await waitFor(() => expect(open).toHaveBeenCalledTimes(4));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const requestsBeforeInbox = fetcher.mock.calls.length;
    view.rerender(
      <ExecutionViewer
        records={relative(scope).map((record) => ({
          ...record,
          scope: {
            kind: "inbox-run" as const,
            agentId: "inbox-agent",
            runId: "run",
          },
        }))}
        onOpenFile={open}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "app.ts · 2–4" }));
    await screen.findByRole("alert");
    expect(fetcher).toHaveBeenCalledTimes(requestsBeforeInbox);
    expect(open).toHaveBeenCalledTimes(4);
    expect(globalEvent).not.toHaveBeenCalled();
  } finally {
    globalEvent.mockRestore();
    fetcher.mockRestore();
  }
});

it("labels observed timing on tool summaries after opening the process without assigning text durations", async () => {
  const records = readHistoryRecords(
    scope,
    [
      toolRecord("result", "plugin_call_output", "id"),
      {
        id: "answer",
        role: "assistant",
        type: "message",
        content: "Final answer",
      },
    ],
    "one",
  );
  const view = render(
    <ExecutionViewer
      records={records}
      timingByMessage={{
        [records[0].key]: { durationMs: 1250, source: "local-observation" },
        [records[1].key]: { durationMs: 9000, source: "local-observation" },
      }}
    />,
  );
  expect(screen.queryByText("已观察 1.3 s")).toBeNull();
  const process = view.container.querySelector("details")!;
  process.open = true;
  fireEvent(process, new Event("toggle"));
  await waitFor(() => expect(screen.getByText("已观察 1.3 s")).toBeVisible());
  expect(screen.queryByText(/9.0 s/)).toBeNull();
});

it.each([
  {
    language: "zh",
    reasoning: "思考过程",
    failure: "执行失败",
    observed: "已观察 1.3 s",
    title: "本次连接观察耗时",
  },
  {
    language: "en",
    reasoning: "Reasoning",
    failure: "Failed",
    observed: "Observed 1.3 s",
    title: "Duration observed during this connection",
  },
  {
    language: "zh",
    reasoning: "思考过程",
    failure: "已取消",
    observed: "已观察 1.3 s",
    title: "本次连接观察耗时",
    cancelled: true,
  },
  {
    language: "en",
    reasoning: "Reasoning",
    failure: "Cancelled",
    observed: "Observed 1.3 s",
    title: "Duration observed during this connection",
    cancelled: true,
  },
  {
    language: "ja",
    reasoning: "思考過程",
    failure: "失敗",
    observed: "計測時間 1.3 s",
    title: "今回の接続中に計測した時間",
  },
  {
    language: "pt-BR",
    reasoning: "Raciocínio",
    failure: "Falha",
    observed: "Observado 1.3 s",
    title: "Duração observada nesta conexão",
  },
  {
    language: "ru",
    reasoning: "Рассуждение",
    failure: "Ошибка",
    observed: "Под наблюдением 1.3 s",
    title: "Время наблюдения за текущее подключение",
  },
  {
    language: "id",
    reasoning: "Penalaran",
    failure: "Gagal",
    observed: "Teramati 1.3 s",
    title: "Durasi yang diamati selama koneksi ini",
  },
  {
    language: "vi",
    reasoning: "Suy luận",
    failure: "Thất bại",
    observed: "Đã ghi nhận 1.3 s",
    title: "Thời gian ghi nhận trong kết nối này",
  },
])(
  "localizes collapsed processes in $language while keeping answers and failures visible",
  async ({ language, reasoning, failure, observed, title, cancelled }) => {
    const i18n = createInstance();
    await i18n.init({
      lng: language,
      fallbackLng: false,
      resources: {
        en: { translation: en },
        zh: { translation: zh },
        ja: { translation: ja },
        id: { translation: id },
        ru: { translation: ru },
        "pt-BR": { translation: ptBR },
        vi: { translation: viLocale },
      },
    });
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "reasoning",
          name: "assistant",
          role: "assistant",
          type: "reasoning",
          status: "completed",
          content: "hidden reasoning",
        },
        toolRecord("call", "plugin_call", "id"),
        toolRecord("result", "plugin_call_output", "id", {
          status: cancelled ? "completed" : "failed",
          ...(cancelled && {
            content: [
              {
                type: "data",
                status: "cancelled",
                data: {
                  call_id: "id",
                  name: "search",
                  output: "",
                  state: "cancelled",
                },
              },
            ],
          }),
        }),
        {
          id: "answer",
          role: "assistant",
          type: "message",
          content: "Visible final answer",
        },
      ],
      "one",
    );
    const view = render(
      <I18nextProvider i18n={i18n}>
        <ExecutionViewer
          records={records}
          timingByMessage={{
            [records[2].key]: { durationMs: 1250, source: "local-observation" },
          }}
        />
      </I18nextProvider>,
    );
    const [process, tool] = view.container.querySelectorAll("details");
    expect(tool.querySelector("summary")).toHaveTextContent(failure);
    expect(tool.querySelector("summary")).not.toHaveTextContent(reasoning);
    expect(screen.queryByText(observed)).toBeNull();
    expect(screen.getByText("Visible final answer")).toBeVisible();
    expect(screen.queryByText("hidden reasoning")).toBeNull();
    expect(screen.queryByText("query")).toBeNull();
    process.open = true;
    fireEvent(process, new Event("toggle"));
    await waitFor(() => expect(screen.getByText(reasoning)).toBeVisible());
    expect(tool.open).toBe(false);
    tool.open = true;
    fireEvent(tool, new Event("toggle"));
    expect(await screen.findByText(observed)).toHaveAttribute("title", title);
    expect(screen.getByText("Visible final answer")).toBeVisible();
    expect(screen.getByText("query")).toBeVisible();
  },
);
it.each(["main", "readonly"])(
  "retains a closed tool and its focus when its call is backfilled in %s",
  async (surface) => {
    const records = readHistoryRecords(
      scope,
      [
        toolRecord("call", "plugin_call", "id"),
        toolRecord("result", "plugin_call_output", "id"),
      ],
      "one",
    );
    const Viewer = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const timing = {
      [records[0].key]: { durationMs: 2100, source: "server" as const },
    };
    const view = render(
      <Viewer records={records.slice(1)} timingByMessage={timing} />,
    );
    const group = openDisclosure(view.container.querySelector("details")!);
    if (surface === "main") openDisclosure(group.querySelector("details")!);
    await screen.findByText("result");
    const tool = group.querySelector("details")!;
    const summary = tool.querySelector("summary")!;
    tool.open = false;
    fireEvent(tool, new Event("toggle"));
    await waitFor(() => expect(screen.queryByText("result")).toBeNull());
    summary.focus();
    expect(summary).toHaveFocus();
    view.rerender(<Viewer records={records} timingByMessage={timing} />);
    expect(view.container.querySelector("details")).toBe(group);
    expect(group.querySelector("details")).toBe(tool);
    expect(summary).toHaveFocus();
    if (surface === "readonly") expect(summary).toHaveTextContent("2.1 s");
    else expect(summary).not.toHaveTextContent("2.1 s");
    expect(tool.open).toBe(false);
    openDisclosure(tool);
    if (surface === "main")
      expect(within(tool).getByText("2.1 s")).toBeVisible();
    await screen.findByText("query");
    expect(screen.getByText("result")).toBeVisible();
  },
);

it.each(["main", "readonly"])(
  "keeps the open execution when earlier progress receives turn metadata in %s",
  async (surface) => {
    const metadata = {
      qwenpaw_transcript_position: { turn_id: "one", turn_seq: 1, ordinal: 1 },
    };
    const records = readHistoryRecords(
      scope,
      [
        { id: "progress", role: "assistant", content: "Earlier update" },
        toolRecord("call", "plugin_call", "id", { metadata }),
        {
          id: "final",
          role: "assistant",
          content: "Final answer",
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "one",
              turn_seq: 1,
              ordinal: 2,
            },
          },
        },
      ],
      "one",
    );
    const Viewer = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(<Viewer records={records} />);
    const group = openDisclosure(view.container.querySelector("details")!);
    if (surface === "main") openDisclosure(group.querySelector("details")!);
    await screen.findByText("query");
    const enriched = records.map((record, index) =>
      index
        ? record
        : {
            ...record,
            message: {
              ...record.message,
              metadata: {
                qwenpaw_transcript_position: {
                  turn_id: "one",
                  turn_seq: 1,
                  ordinal: 0,
                },
              },
            },
          },
    );
    view.rerender(<Viewer records={enriched} />);
    expect(view.container.querySelector("details")).toBe(group);
    expect(group.open).toBe(true);
    const progress = screen.getByText("Earlier update");
    if (surface === "main") expect(group).toContainElement(progress);
    else expect(group).not.toContainElement(progress);
    expect(progress).toBeVisible();
    expect(group).not.toContainElement(screen.getByText("Final answer"));
    expect(screen.getByText("query")).toBeVisible();
  },
);

it("preserves group and nested tool expansion through earlier-page insertion and streaming updates", async () => {
  const records = readHistoryRecords(
    scope,
    [
      toolRecord("call", "plugin_call", "id"),
      toolRecord("result", "plugin_call_output", "id"),
    ],
    "one",
  );
  const view = render(<ExecutionViewer records={records} />);
  const group = view.container.querySelector("details")!;
  group.open = true;
  fireEvent(group, new Event("toggle"));
  await screen.findByText("query");
  const tool = group.querySelector("details")!;
  expect(tool.open).toBe(true);
  group.open = false;
  fireEvent(group, new Event("toggle"));
  await waitFor(() => expect(group.open).toBe(false));
  const earlier = readHistoryRecords(
    scope,
    [
      {
        id: "earlier",
        role: "assistant",
        type: "reasoning",
        status: "completed",
        content: "earlier reasoning",
      },
    ],
    "earlier",
  );
  view.rerender(
    <ExecutionViewer
      records={[...earlier, ...records.map((record) => ({ ...record }))]}
    />,
  );
  const [, retained] = [...view.container.querySelectorAll("details")].filter(
    (detail) => !detail.parentElement?.closest("details"),
  );
  expect(retained).toBe(group);
  expect(group.open).toBe(false);
  expect(tool.isConnected).toBe(true);
  expect(tool.open).toBe(true);
  group.open = true;
  fireEvent(group, new Event("toggle"));
  await waitFor(() => expect(screen.getByText("query")).toBeVisible());
});

it("updates an observed duration in the collapsed summary and releases its timer on completion and unmount", async () => {
  const i18n = createInstance();
  await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
  vi.useFakeTimers();
  let time = 100;
  const clock = vi.spyOn(performance, "now").mockImplementation(() => time);
  const records = readHistoryRecords(
    scope,
    [{ id: "running", role: "tool", name: "search", content: "result" }],
    "one",
  );
  const key = records[0].key;
  const timing = {
    durationMs: 0,
    observingSinceMs: 100,
    source: "local-observation" as const,
  };
  const view = render(
    <ExecutionViewer records={records} timingByMessage={{ [key]: timing }} />,
    {
      wrapper: ({ children }) => (
        <I18nextProvider i18n={i18n}>{children}</I18nextProvider>
      ),
    },
  );
  try {
    expect(screen.getByText("观察中 0.0 s")).toBeVisible();
    time = 1350;
    act(() => vi.advanceTimersByTime(250));
    expect(screen.getByText("观察中 1.3 s")).toBeVisible();
    view.rerender(
      <ExecutionViewer
        records={records}
        timingByMessage={{
          [key]: { durationMs: 1400, source: "local-observation" },
        }}
      />,
    );
    expect(screen.getByText("已观察 1.4 s")).toBeVisible();
    expect(vi.getTimerCount()).toBe(0);
    view.rerender(
      <ExecutionViewer
        records={records}
        timingByMessage={{
          [key]: { durationMs: 534_000, source: "server" },
        }}
      />,
    );
    expect(screen.getByText("8分 54秒")).toBeVisible();
    expect(screen.queryByText(/已观察/)).toBeNull();
    view.rerender(
      <ExecutionViewer records={records} timingByMessage={{ [key]: timing }} />,
    );
    expect(vi.getTimerCount()).toBe(1);
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    view.unmount();
    clock.mockRestore();
    vi.useRealTimers();
  }
});

it.each(["main", "readonly"])(
  "preserves GFM table semantics, alignment and inline code in %s",
  async (surface) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "table",
          role: "assistant",
          content: [
            "## Report",
            "",
            "| File | Count |",
            "| :--- | ---: |",
            "| `main.ts` | 42 |",
            "",
            "> Explanation",
          ].join("\n"),
        },
      ],
      "page",
    );
    const View = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(<View records={records} />);
    try {
      const table = await screen.findByRole("table");
      expect(
        screen.getByRole("heading", { name: "Report", level: 2 }),
      ).toBeVisible();
      expect(
        within(table).getByRole("columnheader", { name: "Count" }),
      ).toHaveStyle({ textAlign: "right" });
      expect(within(table).getByRole("cell", { name: "42" })).toHaveStyle({
        textAlign: "right",
      });
      expect(within(table).getByText("main.ts").tagName).toBe("CODE");
      expect(
        screen.getByText("Explanation").closest("blockquote"),
      ).toBeVisible();
      expect(table.parentElement).not.toContainElement(
        screen.getByText("Explanation"),
      );
    } finally {
      view.unmount();
    }
  },
);

it("makes only overflowing tables and equations keyboard stops and releases their observers", async () => {
  const i18n = createInstance();
  await i18n.init({ lng: "en", resources: { en: { translation: en } } });
  const observers = new Map<
    Element,
    { update: () => void; disconnect: ReturnType<typeof vi.fn> }
  >();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      update: () => void;
      constructor(update: () => void) {
        this.update = update;
      }
      disconnect = vi.fn();
      observe(target: Element) {
        observers.set(target, this);
      }
      unobserve() {}
    },
  );
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "wide",
        role: "assistant",
        content:
          "$$\nx^2\n$$\n\n| File | Count |\n| --- | ---: |\n| [report](#report) | 42 |",
      },
    ],
    "page",
  );
  const view = render(
    <I18nextProvider i18n={i18n}>
      <ExecutionViewer records={records} />
    </I18nextProvider>,
  );
  try {
    const table = await screen.findByRole("table");
    const area = table.parentElement!;
    const observer = observers.get(table)!;
    expect(observer).toBe(observers.get(area));
    expect(area).not.toHaveAttribute("tabindex");
    Object.defineProperty(area, "clientWidth", {
      value: 300,
      configurable: true,
    });
    Object.defineProperty(area, "scrollWidth", { value: 900 });
    act(() => observer.update());
    expect(screen.getByRole("group", { name: en.chat.scrollableTable })).toBe(
      area,
    );
    expect(area.tabIndex).toBe(0);
    expect(area.parentElement).toHaveAttribute("data-edges", "end");
    fireEvent.scroll(area, { target: { scrollLeft: 200 } });
    expect(area.parentElement).toHaveAttribute("data-edges", "both");
    fireEvent.scroll(area, { target: { scrollLeft: 599.75 } });
    expect(area.parentElement).toHaveAttribute("data-edges", "start");
    expect(within(table).getByRole("link", { name: "report" })).toBeVisible();
    Object.defineProperty(area, "clientWidth", { value: 900 });
    act(() => observer.update());
    expect(area).not.toHaveAttribute("tabindex");
    expect(area).not.toHaveAttribute("aria-label");
    expect(area.parentElement).toHaveAttribute("data-edges", "");
    await waitFor(() =>
      expect(view.container.querySelector(".katex-display")).toBeTruthy(),
    );
    const formula =
      view.container.querySelector(".katex-display")!.parentElement!;
    const mathViewport = formula.parentElement!;
    const mathObserver = observers.get(formula)!;
    expect(mathObserver).toBeDefined();
    expect(observers.get(mathViewport)).toBe(mathObserver);
    expect(mathViewport).not.toHaveAttribute("tabindex");
    Object.defineProperty(mathViewport, "clientWidth", {
      value: 220,
      configurable: true,
    });
    Object.defineProperty(mathViewport, "scrollWidth", { value: 510 });
    act(() => mathObserver.update());
    expect(mathViewport.tabIndex).toBe(0);
    expect(mathViewport).toHaveAccessibleName(en.chat.scrollableFormula);
    expect(mathViewport.parentElement).toHaveAttribute("data-edges", "end");
    fireEvent.scroll(mathViewport, { target: { scrollLeft: 290 } });
    expect(mathViewport.parentElement).toHaveAttribute("data-edges", "start");
    Object.defineProperty(mathViewport, "clientWidth", { value: 510 });
    act(() => mathObserver.update());
    expect(mathViewport).not.toHaveAttribute("tabindex");
    expect(mathViewport).not.toHaveAttribute("aria-label");
    view.unmount();
    expect(mathObserver.disconnect).toHaveBeenCalledOnce();
    expect(observer.disconnect).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    vi.unstubAllGlobals();
  }
});

it.each(["main", "readonly"])(
  "reports a rejected code copy and retries with the full source in %s",
  async (surface) => {
    const i18n = createInstance();
    await i18n.init({ lng: "en", resources: { en: { translation: en } } });
    const copy = vi
      .spyOn(clipboard, "copyText")
      .mockRejectedValueOnce(new Error("denied"))
      .mockResolvedValue(undefined);
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "copy-test",
          role: "assistant",
          content: "```js\nconst x = 5;\n```",
        },
      ],
      "page",
    );
    const view = render(
      <I18nextProvider i18n={i18n}>
        {surface === "main" ? (
          <ConversationTimeline records={records} />
        ) : (
          <ExecutionViewer records={records} />
        )}
      </I18nextProvider>,
    );
    try {
      await act(async () => {
        await vi.dynamicImportSettled();
      });
      await waitFor(() =>
        expect(
          view.container.querySelector(".qwenpaw-code-block header"),
        ).toBeTruthy(),
      );
      const header = within(
        view.container.querySelector<HTMLElement>(
          ".qwenpaw-code-block header",
        )!,
      );
      fireEvent.click(header.getByRole("button", { name: en.common.copy }));
      const retry = await header.findByRole("button", {
        name: en.common.copyFailed,
      });
      expect(copy).toHaveBeenCalledWith("const x = 5;", copyOwner);
      fireEvent.click(retry);
      expect(
        await header.findByRole("button", { name: en.common.copied }),
      ).toBeVisible();
      expect(copy).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
      copy.mockRestore();
    }
  },
);
it("ignores duplicate clicks and an obsolete copy result during streaming", async () => {
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const copy = vi
    .spyOn(clipboard, "copyText")
    .mockReturnValueOnce(pending)
    .mockRejectedValueOnce(new Error("denied"));
  const i18n = createInstance();
  await i18n.init({ lng: "en", resources: { en: { translation: en } } });
  const control = (source: string) => (
    <I18nextProvider i18n={i18n}>
      <CodeCopyButton source={source} />
    </I18nextProvider>
  );
  const view = render(control("first"));
  try {
    const button = screen.getByRole("button", { name: en.common.copy });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(copy).toHaveBeenCalledTimes(1);
    view.rerender(control("next"));
    expect(copy.mock.calls[0][1]?.signal.aborted).toBe(true);
    fireEvent.click(button);
    await screen.findByRole("button", { name: en.common.copyFailed });
    expect(copy).toHaveBeenLastCalledWith("next", copyOwner);
    await act(async () => finish());
    expect(button).toHaveAccessibleName(en.common.copyFailed);
  } finally {
    view.unmount();
    copy.mockRestore();
  }
});

it("retains standard code copy and download controls in a read-only viewer", async () => {
  const records = readHistoryRecords(
    scope,
    [{ id: "code", role: "assistant", content: "```python\nprint(1)\n```" }],
    "page",
  );
  const view = render(<ExecutionViewer records={records} />);
  expect(
    await screen.findByRole("button", { name: /copy|复制/i }),
  ).toBeInTheDocument();
  expect(view.container.querySelector(".qwenpaw-code-block")).toHaveAttribute(
    "data-language",
    "python",
  );
  expect(
    screen.getByRole("button", { name: /download|下载/i }),
  ).toBeInTheDocument();
});

it.each(["main", "readonly"])(
  "keeps the shell step independent of reasoning and stable as output arrives in %s",
  async (surface) => {
    const i18n = createInstance();
    await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "thought",
          role: "assistant",
          type: "reasoning",
          status: "completed",
          content: "thinking",
        },
        toolRecord("call", "function_call", "shell", {
          status: "in_progress",
          content: [
            {
              type: "data",
              data: {
                name: "execute_shell_command",
                call_id: "shell",
                arguments: JSON.stringify({
                  title: "检查目录",
                  command: "private argument",
                }),
              },
            },
          ],
        }),
      ],
      "page",
    );
    const Viewer = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(
      <I18nextProvider i18n={i18n}>
        <Viewer records={records} />
      </I18nextProvider>,
    );
    const [reasoning, outer] =
      view.container.querySelectorAll<HTMLDetailsElement>(
        "details:not(details details)",
      );
    if (surface === "readonly") {
      expect(reasoning.querySelector("summary")).toHaveTextContent(
        /^执行完成$/,
      );
      expect(outer.querySelector("summary")).toHaveTextContent("执行 检查目录");
    } else {
      expect(reasoning.querySelector("details > summary")).toBeDefined();
      expect(outer.querySelector("summary")).not.toHaveTextContent("检查目录");
    }
    expect(outer.open).toBe(false);
    outer.open = true;
    fireEvent(outer, new Event("toggle"));
    await waitFor(() => expect(outer.querySelector("details")).not.toBeNull());
    const step = outer.querySelector("details")!;
    step.open = false;
    fireEvent(step, new Event("toggle"));
    expect(step.parentElement?.closest("details")).toBe(outer);
    expect(step.querySelector("details")).toBeNull();
    if (surface === "main")
      expect(step.querySelector("summary")).toHaveAttribute(
        "data-status",
        "unknown",
      );
    else
      expect(step.querySelector("summary")).toHaveTextContent("执行结果待确认");
    const running = readHistoryRecords(
      scope,
      [
        toolRecord("output", "function_call_output", "shell", {
          status: "in_progress",
          content: [
            {
              type: "data",
              data: {
                name: "execute_shell_command",
                call_id: "shell",
                state: "running",
                output: "",
              },
            },
          ],
        }),
      ],
      "live",
    );
    view.rerender(
      <I18nextProvider i18n={i18n}>
        <Viewer records={[...records, ...running]} />
      </I18nextProvider>,
    );
    expect(outer.open).toBe(true);
    expect(outer).toContainElement(step);
    if (surface === "main")
      expect(step.querySelector("summary")).toHaveAttribute(
        "data-status",
        "running",
      );
    else expect(step.querySelector("summary")).toHaveTextContent("执行中");
    expect(outer).not.toHaveTextContent("private argument");
    expect(outer.querySelector("svg.lucide-check")).toBeNull();
  },
);

it.each(["main", "readonly"])(
  "shows safe tool labels and omits duration and step count for invalid timing in %s",
  async (surface) => {
    const i18n = createInstance();
    await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
    const inputs: [string, unknown][] = [
      ["read_file", JSON.stringify({ file_path: "C:\\private\\notes.md" })],
      ["edit_file", { path: "/private/index.ts" }],
      ["execute_shell_command", { command: "hidden argument" }],
      ["read_file", '{"file_path":'],
      ["custom_tool", {}],
    ];
    const records = readHistoryRecords(
      scope,
      inputs.flatMap(([name, args], index) =>
        ["plugin_call", "plugin_call_output"].map((type, offset) => ({
          ...toolRecord(`${index}-${offset}`, type, String(index)),
          content: [
            {
              type: "data",
              data: {
                name,
                call_id: String(index),
                ...(offset ? { output: "ok" } : { arguments: args }),
              },
            },
          ],
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: index * 2 + offset,
            },
          },
        })),
      ),
      "page",
    );
    const View = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(
      <I18nextProvider i18n={i18n}>
        <View
          records={records}
          timingByTurn={{
            [executionTurnTimingKey(scope, "turn")]: {
              source: "server",
              durationMs: NaN,
            },
          }}
          timingByMessage={{
            [records[0].key]: { source: "server", durationMs: 2500 },
          }}
        />
      </I18nextProvider>,
    );
    const process = view.container.querySelector("details")!;
    expect(process.querySelector("summary")).toHaveTextContent(
      surface === "main" ? /^状态未知$/ : /^执行完成$/,
    );
    expect(process).not.toHaveTextContent("用时");
    openDisclosure(process);
    const fileLabel = await screen.findByText("阅读 notes.md");
    expect(fileLabel).toBeVisible();
    expect(fileLabel).toHaveAttribute("title", "阅读 notes.md (read_file)");
    expect(screen.getByText("custom_tool")).toHaveAttribute(
      "title",
      "custom_tool",
    );
    expect(screen.getByText("编辑 index.ts")).toBeVisible();
    expect(screen.getByText("已执行命令")).toBeVisible();
    expect(screen.getByText("阅读 文件")).toBeVisible();
    expect(screen.getByText("custom_tool")).toBeVisible();
    expect(process).not.toHaveTextContent(/private|hidden argument/);
    if (surface === "main") {
      const tool = fileLabel.closest("details")!;
      expect(tool.querySelector("summary")).not.toHaveTextContent("2.5 s");
      openDisclosure(tool);
      expect(within(tool).getByText("2.5 s")).toBeVisible();
    } else
      expect(screen.getByText("2.5 s").closest("summary")).toHaveTextContent(
        "阅读 notes.md",
      );
    view.unmount();
  },
);

it.each([
  ["zh", "用时", "已观察", "观察中"],
  ["en", "Elapsed", "Observed", "Observing"],
])(
  "uses one timing prefix per turn in %s",
  async (lng, elapsed, observed, observing) => {
    const i18n = createInstance();
    await i18n.init({
      lng,
      resources: { zh: { translation: zh }, en: { translation: en } },
    });
    const records = readHistoryRecords(
      scope,
      [
        {
          ...toolRecord("result", "plugin_call_output", "one"),
          metadata: {
            qwenpaw_transcript_position: { turn_id: "one", ordinal: 1 },
          },
        },
      ],
      "live",
    );
    const key = executionTurnTimingKey(scope, "one");
    for (const [timing, prefix] of [
      [{ source: "server", durationMs: 2000 }, elapsed],
      [{ source: "local-observation", durationMs: 2000 }, observed],
      [
        {
          source: "local-observation",
          durationMs: 0,
          observingSinceMs: performance.now(),
        },
        observing,
      ],
    ] as const) {
      const view = render(
        <I18nextProvider i18n={i18n}>
          <ExecutionViewer records={records} timingByTurn={{ [key]: timing }} />
        </I18nextProvider>,
      );
      expect(view.container.querySelector("summary")?.textContent).toMatch(
        new RegExp(
          `^${lng === "zh" ? "执行完成" : "Completed"}${
            prefix === observing
              ? "$"
              : ` · ${prefix === elapsed ? "" : prefix + " "}[0-9]`
          }`,
        ),
      );
      view.unmount();
    }
  },
);

it.each(["main", "readonly"])(
  "shows the turn duration once across an inline image in %s",
  (surface) => {
    const position = (ordinal: number) => ({
      qwenpaw_transcript_position: { turn_id: "one", turn_seq: 1, ordinal },
      qwenpaw_turn_state: { status: "completed" },
    });
    const records = readHistoryRecords(
      scope,
      [
        {
          ...toolRecord("first", "plugin_call_output", "a"),
          metadata: position(1),
        },
        {
          id: "chart",
          role: "assistant",
          content: [{ type: "image", image_url: "/media/chart.png" }],
          metadata: position(2),
        },
        {
          ...toolRecord("second", "plugin_call_output", "b"),
          metadata: position(3),
        },
        {
          id: "answer",
          role: "assistant",
          content: "Final answer",
          metadata: position(4),
        },
      ],
      "page",
    );
    const View = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(
      <View
        records={records}
        timingByTurn={{
          [executionTurnTimingKey(scope, "one")]: {
            durationMs: 5200,
            source: "server",
          },
        }}
      />,
    );
    const summaries = view.container.querySelectorAll(
      "details:not(details details) > summary",
    );
    expect(summaries).toHaveLength(surface === "main" ? 1 : 2);
    expect(summaries[0]).toHaveTextContent("5.2 s");
    if (surface === "readonly") {
      expect(summaries[1]).not.toHaveTextContent("5.2 s");
      expect(summaries[1]).toHaveTextContent(/^执行完成$/);
      expect(
        summaries[1].querySelector("svg.lucide-circle-check"),
      ).toBeInTheDocument();
    } else {
      const summary = summaries[0];
      expect(summary).toHaveTextContent("执行完成 · 5.2 s");
      expect(summary.querySelectorAll("svg")).toHaveLength(1);
      expect(summary.querySelector("svg.lucide-chevron-right")).toBeVisible();
      const process = summary.closest("details")!;
      openDisclosure(process);
      expect(summary.querySelectorAll("svg")).toHaveLength(1);
      expect(process.querySelector("details summary svg")).toBeVisible();
    }
    expect(view.container.querySelector("img")).toBeVisible();
    expect(screen.getByText("Final answer")).toBeVisible();
  },
);

it("shows whole-turn duration only in process summaries, including live turn identities without turn_seq", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        ...toolRecord("result-one", "plugin_call_output", "one"),
        metadata: {
          qwenpaw_transcript_position: { turn_id: "one", ordinal: 1 },
        },
      },
      {
        ...toolRecord("result-two", "plugin_call_output", "two"),
        metadata: {
          qwenpaw_transcript_position: { turn_id: "two", ordinal: 1 },
        },
      },
      {
        id: "text",
        role: "assistant",
        content: "Plain answer",
        metadata: {
          qwenpaw_transcript_position: { turn_id: "text-only", ordinal: 1 },
        },
      },
    ],
    "live",
  );
  const view = render(
    <ExecutionViewer
      records={records}
      timingByTurn={{
        [JSON.stringify([scope.agentId, scope.chatId, "one"])]: {
          durationMs: 2000,
          source: "server",
        },
        [JSON.stringify([scope.agentId, scope.chatId, "two"])]: {
          durationMs: 6000,
          source: "server",
        },
        [JSON.stringify([scope.agentId, scope.chatId, "text-only"])]: {
          durationMs: 9000,
          source: "server",
        },
        [JSON.stringify(["another-agent", scope.chatId, "one"])]: {
          durationMs: 8000,
          source: "server",
        },
      }}
    />,
  );
  expect(view.container.querySelectorAll("details")).toHaveLength(2);
  expect(screen.getByText("2.0 s").closest("summary")).toBeVisible();
  expect(screen.getByText("6.0 s").closest("summary")).toBeVisible();
  expect(screen.queryByText("9.0 s")).toBeNull();
  expect(screen.queryByText("8.0 s")).toBeNull();
  expect(screen.getByText("Plain answer")).toBeVisible();
});

it("shows nested execution notices without turning them into interactive commands", async () => {
  const i18n = createInstance();
  await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
  const event = {
    type: "model_fallback",
    from_provider_id: "first-provider",
    from_model_id: "first-model",
    to_provider_id: "second-provider",
    to_model_id: "second-model",
    reason_kind: "capacity",
  };
  const view = render(
    <I18nextProvider i18n={i18n}>
      <ExecutionViewer
        records={readHistoryRecords(
          scope,
          [
            {
              id: "notice",
              role: "assistant",
              content: "The answer remains readable",
              metadata: {
                metadata: {
                  qwenpaw_model_fallbacks: [event, event, { type: "invalid" }],
                  qwenpaw_media_omitted: { count: 2, reason: "provider limit" },
                },
              },
            },
          ],
          "test",
        )}
      />
    </I18nextProvider>,
  );
  expect(screen.getByText("The answer remains readable")).toBeVisible();
  const notice = view.container.querySelector("aside")!;
  expect(notice.querySelectorAll("p")).toHaveLength(2);
  expect(notice).toHaveTextContent("second-model");
  expect(notice).toHaveTextContent("provider limit");
  expect(notice.querySelector("button")).toBeNull();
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
    const view = render(<ExecutionViewer records={records} />);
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

it.each([
  { name: "main chat", View: ConversationTimeline },
  { name: "read-only viewer", View: ExecutionViewer },
])(
  "shows turn outcomes once in $name without rewriting completed steps",
  async ({ View }) => {
    const i18n = createInstance();
    await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
    const metadata = (turn: string, ordinal: number, status: string) => ({
      qwenpaw_transcript_position: { turn_id: turn, turn_seq: 1, ordinal },
      qwenpaw_turn_state: { status },
    });
    const records = [
      ...readHistoryRecords(
        scope,
        [
          {
            id: "request",
            role: "user",
            content: "Cancel this turn",
            metadata: metadata("shared", 0, "canceled"),
          },
          {
            id: "thought",
            role: "assistant",
            type: "reasoning",
            status: "completed",
            content: "Completed thinking",
            metadata: metadata("shared", 1, "canceled"),
          },
          {
            id: "partial",
            role: "assistant",
            type: "message",
            status: "completed",
            content: "Partial answer",
            metadata: metadata("shared", 2, "canceled"),
          },
          {
            id: "no-output",
            role: "user",
            content: "Failed before any output",
            metadata: metadata("empty", 0, "failed"),
          },
        ],
        "outcomes",
      ),
      ...readHistoryRecords(
        { agentId: "other", chatId: "chat" },
        [
          {
            id: "normal",
            role: "assistant",
            type: "message",
            status: "completed",
            content: "Other agent's answer",
            metadata: metadata("shared", 0, "completed"),
          },
          {
            id: "text-only-canceled",
            role: "assistant",
            type: "message",
            status: "completed",
            content: "Canceled without process cards or a turn identity",
            metadata: { qwenpaw_turn_state: { status: "canceled" } },
          },
          {
            id: "ordinary",
            role: "assistant",
            type: "message",
            status: "failed",
            content: "Message failure without a turn result",
          },
        ],
        "outcomes",
      ),
    ];
    const original = JSON.stringify(records);
    const view = render(
      <I18nextProvider i18n={i18n}>
        <View records={records} />
      </I18nextProvider>,
    );
    try {
      const main = View === ConversationTimeline;
      expect(screen.getAllByText("本轮已取消")).toHaveLength(main ? 1 : 2);
      expect(screen.getAllByText("本轮执行失败")).toHaveLength(1);
      const process = view.container.querySelector("details")!;
      expect(process.querySelector("summary")).not.toHaveTextContent(
        "执行失败",
      );
      if (main)
        expect(process.querySelector("summary")).toHaveTextContent("已取消");
      openDisclosure(process);
      const marker = main
        ? await within(process).findByRole("img", { name: "已完成" })
        : await within(process).findByText("已完成");
      expect(marker).toBeVisible();
      const completedStep = marker.closest("summary")!;
      expect(completedStep).toHaveAccessibleName(/已完成/);
      expect(completedStep.querySelector("svg.lucide-check")).toBeNull();
      expect(screen.getByText("Partial answer")).toBeVisible();
      expect(screen.getByText("Failed before any output")).toBeVisible();
      expect(screen.getByText("Other agent's answer")).toBeVisible();
      expect(JSON.stringify(records)).toBe(original);
    } finally {
      view.unmount();
    }
  },
);

it("translates read-only controls and copy feedback without restarting either reader", async () => {
  const i18n = createInstance();
  await i18n.init({
    lng: "en",
    resources: { en: { translation: en }, zh: { translation: zh } },
  });
  const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(undefined);
  const readPage = vi.fn().mockResolvedValue({
    messages: [{ id: "message", role: "assistant", content: "Child history" }],
    has_more: false,
  });
  const read = vi.fn().mockResolvedValue({
    run_id: "run",
    created_at: 1,
    completed_at: 2,
    status: "completed",
    meta: {},
    events: [{ at: 1, event: { role: "assistant", content: "Inbox history" } }],
  });
  const view = render(
    <I18nextProvider i18n={i18n}>
      <ReadOnlyConversationViewer target={scope} source={{ readPage }} />
      <InboxExecutionViewer
        target={{ kind: "inbox-run", agentId: "owner", runId: "run" }}
        source={{ read }}
      />
    </I18nextProvider>,
  );
  try {
    await screen.findByText("Child history");
    await screen.findByText("Inbox history");
    expect(
      screen.getByRole("button", { name: "Refresh history" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Refresh trace" })).toBeVisible();
    const inbox = screen.getByRole("region", {
      name: "Read-only inbox execution trace",
    });
    fireEvent.click(
      within(inbox).getByRole("button", { name: "Copy current snapshot" }),
    );
    await within(inbox).findByText("Current snapshot copied");
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
    expect(screen.getByRole("button", { name: "刷新历史" })).toBeVisible();
    expect(screen.getByRole("button", { name: "刷新轨迹" })).toBeVisible();
    expect(screen.getByText("已复制当前快照")).toBeVisible();
    expect(screen.queryByText("Current snapshot copied")).toBeNull();
    expect(readPage).toHaveBeenCalledOnce();
    expect(read).toHaveBeenCalledOnce();
    expect(read.mock.calls[0][0]).toEqual({
      kind: "inbox-run",
      agentId: "owner",
      runId: "run",
    });
    expect(readPage.mock.calls[0][0]).toEqual(scope);
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(
      screen.queryByRole("button", {
        name: /发送|停止|批准|send|stop|approve/i,
      }),
    ).toBeNull();
  } finally {
    view.unmount();
    copy.mockRestore();
  }
});

it.each(["completed", "failed", "canceled", "running"])(
  "attributes durable %s state only to records in the same source and turn",
  (status) => {
    const metadata = (turn: string) => ({
      qwenpaw_transcript_position: { turn_id: turn, turn_seq: 1, ordinal: 0 },
    });
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "user",
          role: "user",
          content: "request",
          metadata: { ...metadata("turn"), qwenpaw_turn_state: { status } },
        },
        {
          id: "tool",
          role: "assistant",
          type: "function_call",
          status: "completed",
          content: [],
          metadata: {
            ...metadata("turn"),
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 1,
            },
          },
        },
        {
          id: "other",
          role: "assistant",
          type: "function_call",
          status: "completed",
          content: [],
          metadata: metadata("other-turn"),
        },
      ],
      "history",
    );
    const foreign = readHistoryRecords(
      { ...scope, chatId: "foreign" },
      [
        {
          id: "foreign",
          role: "assistant",
          status: "completed",
          content: [],
          metadata: metadata("turn"),
        },
      ],
      "history",
    );
    const ended = projectEndedRecordKeys([...records, ...foreign]);
    expect(ended.has(records[0].key)).toBe(status !== "running");
    expect(ended.has(records[1].key)).toBe(status !== "running");
    expect(ended.has(records[2].key)).toBe(false);
    expect(ended.has(foreign[0].key)).toBe(false);
  },
);

it("preserves a wrapped document's original name for preview and download", async () => {
  const name = "monthly_report__2026_01_v3.pdf";
  const url = "https://example.com/report.pdf";
  const open = vi.fn();
  const download = vi
    .spyOn(downloads, "downloadFileFromUrl")
    .mockResolvedValue(undefined);
  const view = render(
    <MessageContent
      onOpenFile={open}
      content={[{ type: "file", file_url: url, file_name: name }]}
    />,
  );
  try {
    const link = screen.getByRole("link", { name });
    expect(link.textContent).toBe(name);
    expect(link.querySelector("wbr")).not.toBeNull();
    expect(link).toHaveAttribute("download", name);
    fireEvent.click(link);
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({ url, name }),
      link,
    );
    const button = screen.getByRole("button", {
      name: (label) => label.endsWith(name),
    });
    fireEvent.click(button);
    await waitFor(() =>
      expect(download).toHaveBeenCalledExactlyOnceWith(url, name),
    );
  } finally {
    view.unmount();
    download.mockRestore();
  }
});

it.each([
  [0, "0 B"],
  [2048, "2 KB"],
  [1536, "1.5 KB"],
  [undefined, null],
  [-1, null],
  [Number.NaN, null],
  [Number.POSITIVE_INFINITY, null],
] as const)(
  "renders only reliable file size %s in the default preview",
  (size, label) => {
    const view = render(
      <MessageContent
        content={[
          {
            type: "file",
            file_url: "https://example.com/file.txt",
            file_name: "file.txt",
            file_size: size,
          },
        ]}
      />,
    );
    try {
      const caption = view.container.querySelector("figcaption")!;
      if (label) expect(caption).toHaveTextContent(label);
      else
        expect(caption.textContent).not.toMatch(
          /(?:NaN|Infinity|\d)\s*(?:B|KB|MB)/,
        );
      expect(screen.getByRole("link", { name: "file.txt" })).toHaveAttribute(
        "href",
        "https://example.com/file.txt",
      );
    } finally {
      view.unmount();
    }
  },
);

it.each(["main", "readonly"])(
  "separates user attachments from text in %s",
  async (surface) => {
    const video = { type: "video", video_url: "https://example.com/movie.mp4" };
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "u",
          role: "user",
          content: [
            video,
            { type: "text", text: "Describe this" },
            { type: "image", image_url: "https://example.com/image.png" },
            { type: "audio", audio_url: "https://example.com/sound.wav" },
            { type: "file", file_url: "https://example.com/note.pdf" },
          ],
        },
        {
          id: "u2",
          role: "user",
          content: [{ type: "text", text: "  " }, video],
        },
        {
          id: "a",
          role: "assistant",
          content: [video, { type: "text", text: "Done" }],
        },
      ],
      "mixed",
    );
    const view = render(
      surface === "main" ? (
        <ConversationTimeline records={records} />
      ) : (
        <ExecutionViewer records={records} />
      ),
    );
    const text = await screen.findByText("Describe this");
    const [first, second] = view.container.querySelectorAll(
      'article[data-role="user"]',
    );
    const bubble = first.querySelector("[data-user-text]");
    expect(bubble).toContainElement(text);
    const media = first.querySelector<HTMLDivElement>(
      "[data-user-attachments]",
    )!;
    expect(bubble).not.toContainElement(media);
    expect(media.querySelectorAll("figure")).toHaveLength(4);
    expect(media.querySelector("video")).toHaveAttribute("controls");
    expect(second.querySelector("[data-user-text]")).toBeNull();
    expect(second.querySelector("[data-user-attachments] video")).toBeVisible();
    expect(
      view.container.querySelector(
        'article[data-role="assistant"] [data-user-attachments]',
      ),
    ).toBeNull();
  },
);

it("does not offer retry or download for invalid media addresses", () => {
  render(
    <MessageContent
      user
      content={[
        {
          type: "video",
          video_url: "javascript:invalid",
          filename: "unsafe.mp4",
        },
      ]}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("unsafe.mp4");
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

it.each(["Enter", " "])(
  "opens the attachment preview with %j and returns focus after Escape",
  async (key) => {
    const host = render(
      <ConfigProvider theme={{ token: { motion: false } }} prefixCls="qwenpaw">
        <MessageContent
          user
          content={{
            type: "image",
            image_url: "https://example.com/photo.png",
            filename: "photo.png",
          }}
        />
      </ConfigProvider>,
    );
    try {
      const trigger = screen.getByRole("button", {
        name: /(?:preview|预览) photo\.png/i,
      });
      expect(trigger).toHaveAttribute("aria-haspopup", "dialog");
      expect(trigger.tabIndex).toBe(0);
      trigger.focus();
      fireEvent.keyDown(trigger, { key: "ArrowDown" });
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(fireEvent.keyDown(trigger, { key })).toBe(false);
      const dialog = await screen.findByRole("dialog");
      await waitFor(() =>
        expect(
          within(dialog).getByRole("img", { name: "photo.png" }),
        ).toBeVisible(),
      );
      fireEvent.keyDown(dialog, { key: "Escape", keyCode: 27 });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(trigger).toHaveFocus();
    } finally {
      host.unmount();
    }
  },
);

it.each([
  ["audio", "audio/mpeg", "audio.mp3"],
  ["audio", "audio/wav", "audio.wav"],
  ["image", "image/jpeg", "image.jpg"],
  ["video", "video/mp4", "video.mp4"],
  ["video", "video/unknown", "video"],
])("keeps a usable download name for unnamed %s (%s)", (type, mime, name) => {
  const source = { type: "base64", media_type: mime, data: "AAAA" };
  const view = render(<MessageContent user content={{ type, source }} />);
  const link = screen.getByRole("link", { name });
  expect(link).toHaveAttribute("href", `data:${mime};base64,AAAA`);
  expect(link).toHaveAttribute("download", name);
  fireEvent.error(view.container.querySelector("audio,video,img")!);
  expect(screen.getByRole("link", { name })).toHaveAttribute("download", name);
  expect(screen.getByRole("status")).toBeInTheDocument();
});

it.each([
  {
    block: { type: "audio", format: "wav", data: "UklGRg==" },
    url: "data:audio/wav;base64,UklGRg==",
    name: "recording.wav",
  },
  {
    block: { type: "video", video_url: "data:video/mp4;base64,AAAA" },
    url: "data:video/mp4;base64,AAAA",
    name: "clip.mp4",
  },
  {
    block: {
      type: "image",
      source: { type: "base64", media_type: "image/png", data: "iVBORw==" },
    },
    url: "data:image/png;base64,iVBORw==",
    name: "image.png",
  },
])(
  "downloads an inline attachment locally, including after a preview error ($name)",
  async ({ block, url, name }) => {
    const downloader = vi
      .spyOn(downloads, "downloadFileFromUrl")
      .mockResolvedValue();
    const view = render(
      <MessageContent user content={{ ...block, filename: name }} />,
    );
    try {
      const figure = screen.getByRole("figure", { name });
      const link = within(figure).getByRole("link", { name });
      expect(link).toHaveAttribute("href", url);
      expect(link).toHaveAttribute("download", name);
      const click = vi.fn((event: Event) => event.preventDefault());
      link.addEventListener("click", click);
      const button = within(figure).getByRole("button", {
        name: /下载|download/i,
      });
      button.focus();
      fireEvent.click(button);
      expect(click).toHaveBeenCalledTimes(1);
      expect(button).toHaveFocus();
      fireEvent.error(figure.querySelector("audio,video,img")!);
      fireEvent.click(button);
      expect(click).toHaveBeenCalledTimes(2);
      expect(downloader).not.toHaveBeenCalled();
      expect(within(figure).queryByRole("alert")).toBeNull();
    } finally {
      view.unmount();
      downloader.mockRestore();
    }
  },
);

it.each([ConversationTimeline, ExecutionViewer])(
  "shows failed and retrying steps independently in one turn (%#)",
  async (View) => {
    const i18n = createInstance();
    await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
    const rows = (status: string) =>
      readHistoryRecords(
        scope,
        [
          {
            id: "failed",
            type: "message",
            role: "assistant",
            status: "failed",
            error: { code: "FAILED", message: "First attempt failed" },
            content: "Intermediate text",
          },
          toolRecord("one", "function_call_output", "one", {
            status: "failed",
          }),
          toolRecord("two", "function_call_output", "two", { status }),
          {
            id: "step",
            type: "reasoning",
            role: "assistant",
            status,
            content: "Details",
          },
          {
            id: "final",
            type: "message",
            role: "assistant",
            status: "completed",
            content: "Final answer",
          },
        ].map((row, ordinal) => ({
          ...row,
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "mixed",
              turn_seq: 1,
              ordinal,
            },
          },
        })),
        "mixed",
      );
    const page = (status: string) => (
      <I18nextProvider i18n={i18n}>
        <View records={rows(status)} />
      </I18nextProvider>
    );
    const view = render(page("in_progress"));
    const main = View === ConversationTimeline;
    const container = main
      ? openDisclosure(view.container.querySelector("details")!)
      : view.container;
    const [failure, retry, reasoning] = container.querySelectorAll("details");
    const summary = retry.querySelector("summary")!;
    const expectMarker = (
      trace: HTMLDetailsElement,
      state: string,
      label: string,
    ) => {
      const step = trace.querySelector("summary")!;
      if (main)
        expect(within(step).getByRole("img", { name: label })).toHaveAttribute(
          "data-state",
          state,
        );
      else expect(step).toHaveTextContent(label);
    };
    expectMarker(failure, "failed", zh.chat.toolStatus.failed);
    expectMarker(retry, "running", zh.chat.toolStatus.running);
    expectMarker(reasoning, "running", zh.chat.toolStatus.running);
    if (main) {
      const heading = reasoning.querySelector("summary")!;
      expect(heading.querySelector(".lucide-dot")).toBeNull();
      expect(heading.querySelector(".lucide-lightbulb")).toHaveAttribute(
        "data-state",
        "running",
      );
      expect(summary.querySelector(".lucide-dot")).toBeInTheDocument();
    }
    expect(screen.getByRole("alert")).toHaveTextContent("First attempt failed");
    expect(screen.getByText("Intermediate text")).toBeVisible();
    expect(screen.getByText("Final answer")).toBeVisible();
    retry.open = true;
    fireEvent(retry, new Event("toggle"));
    await waitFor(() =>
      expect(within(retry).getByText("result")).toBeVisible(),
    );
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    summary.focus();
    view.rerender(page("unknown"));
    expectMarker(failure, "failed", zh.chat.toolStatus.failed);
    expectMarker(
      retry,
      "unknown",
      main ? zh.chat.toolStatus.unknown : zh.chat.executionSummary.unknown,
    );
    view.rerender(page("completed"));
    expect(retry.open).toBe(true);
    expect(summary).toHaveFocus();
    if (main) expectMarker(retry, "completed", zh.chat.toolStatus.completed);
    else expect(summary).not.toHaveTextContent(zh.chat.toolStatus.running);
    expectMarker(failure, "failed", zh.chat.toolStatus.failed);
    expect(screen.getByText("Final answer")).toBeVisible();
  },
);

it("formats only the expanded tool arguments and refreshes them when the input changes", async () => {
  const read = vi.fn(() => "first payload");
  const argument = {
    get content() {
      return read();
    },
  };
  const records = (value: object): ExecutionRecord[] =>
    [value, argument].flatMap((args, index) =>
      ["function_call", "function_call_output"].map((type, offset) => ({
        key: `${type}${index}`,
        scope,
        message: {
          role: offset ? "tool" : "assistant",
          type,
          status: "completed",
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "one",
              ordinal: index * 2 + offset,
            },
          },
          content: [
            {
              type: "data",
              data: {
                call_id: "id" + index,
                name: "sample" + index,
                ...(offset ? { output: "ok" } : { arguments: args }),
              },
            },
          ],
        },
      })),
    );
  const initial = records(argument);
  const view = render(<ExecutionViewer records={initial} />);
  read.mockClear();
  const expand = (element: HTMLDetailsElement) => {
    element.open = true;
    fireEvent(element, new Event("toggle"));
  };
  expand(view.container.querySelector("details")!);
  await screen.findByText("sample0");
  expect(read).not.toHaveBeenCalled();
  expand(view.container.querySelector("details details")!);
  await screen.findByText(/first payload/);
  expect(read).toHaveBeenCalledOnce();
  view.rerender(<ExecutionViewer records={[...initial]} />);
  expect(read).toHaveBeenCalledOnce();
  view.rerender(
    <ExecutionViewer records={records({ content: "changed payload" })} />,
  );
  expect(await screen.findByText(/changed payload/)).toBeVisible();
  expect(screen.queryByText(/first payload/)).toBeNull();
});

it.each(["tool", "reasoning"])(
  "offers keyboard scrolling only while %s details overflow and disconnects on collapse",
  async (kind) => {
    const observers = new Map<
      Element,
      { measure: () => void; disconnect: ReturnType<typeof vi.fn> }
    >();
    vi.stubGlobal(
      "ResizeObserver",
      class {
        measure: () => void;
        constructor(measure: () => void) {
          this.measure = measure;
        }
        observe(element: Element) {
          observers.set(element, this);
        }
        disconnect = vi.fn();
      },
    );
    const records = readHistoryRecords(
      scope,
      kind === "reasoning"
        ? [
            {
              id: "thought",
              role: "assistant",
              type: "reasoning",
              content: [{ type: "text", text: "checking sources" }],
            },
          ]
        : [
            toolRecord("call", "function_call", "probe"),
            toolRecord("result", "function_call_output", "probe"),
          ],
      "page",
    );
    const view = render(<ExecutionViewer records={records} />);
    try {
      const outer = view.container.querySelector("details")!;
      outer.open = true;
      fireEvent(outer, new Event("toggle"));
      if (kind === "reasoning") {
        const reasoning = await waitFor(() => {
          const inner = outer.querySelector("details");
          expect(inner).not.toBeNull();
          return inner!;
        });
        reasoning.open = true;
        fireEvent(reasoning, new Event("toggle"));
      }
      const text = await screen.findByText(
        kind === "reasoning" ? "checking sources" : "query",
      );
      const area = text.closest("section")!;
      expect(area).not.toBeNull();
      const observer = observers.get(area)!;
      expect(observer).toBeDefined();
      expect(observer).toBe(observers.get(area.firstElementChild!));
      expect(area).not.toHaveAttribute("tabindex");
      Object.defineProperty(area, "scrollHeight", { value: 500 });
      Object.defineProperty(area, "clientHeight", {
        value: 180,
        configurable: true,
      });
      act(() => observer.measure());
      expect(area.tabIndex).toBe(0);
      expect(area).toHaveAccessibleName();
      area.focus();
      area.scrollTop = 320;
      Object.defineProperty(area, "clientHeight", {
        value: 100,
        configurable: true,
      });
      act(() => observer.measure());
      expect(area.scrollTop).toBe(400);
      area.scrollTop = 215;
      Object.defineProperty(area, "clientHeight", {
        value: 80,
        configurable: true,
      });
      act(() => observer.measure());
      expect(area.scrollTop).toBe(215);
      Object.defineProperty(area, "clientHeight", { value: 500 });
      act(() => observer.measure());
      expect(area).not.toHaveAttribute("tabindex");
      Object.defineProperty(area, "scrollWidth", { value: 540 });
      Object.defineProperty(area, "clientWidth", { value: 260 });
      act(() => observer.measure());
      expect(area.tabIndex).toBe(0);
      const inner = area.closest("details")!;
      inner.open = false;
      fireEvent(inner, new Event("toggle"));
      expect(observer.disconnect).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
      vi.unstubAllGlobals();
    }
  },
);

it.each([
  ["failed", "failed"],
  ["rejected", "failed"],
  ["cancelled", "interrupted"],
  ["canceled", "interrupted"],
])(
  "keeps an explicit %s call visible without a result in the process and tool summaries",
  async (status, expected) => {
    const records = readHistoryRecords(
      scope,
      [
        toolRecord("c", "function_call", "call", { status }),
        { role: "assistant", content: "Final answer", status: "completed" },
      ],
      "page",
    );
    const view = render(<ConversationTimeline records={records} />);
    try {
      const process = view.container.querySelector("details")!;
      expect(process.querySelector("summary [data-state]")).toHaveAttribute(
        "data-state",
        "unknown",
      );
      expect(screen.getByText("Final answer")).toBeVisible();
      openDisclosure(process);
      expect(process.querySelector(":scope details > summary")).toHaveAttribute(
        "data-status",
        expected === "interrupted" ? "cancelled" : expected,
      );
      const result = readHistoryRecords(
        scope,
        [toolRecord("r", "function_call_output", "call")],
        "result",
      );
      view.rerender(
        <ConversationTimeline
          records={[...records.slice(0, 1), ...result, records[1]]}
        />,
      );
      expect(
        process.querySelector("details")?.querySelector("summary"),
      ).toHaveAttribute("data-status", "completed");
      expect(process.querySelector("summary [data-status]")).toBeNull();
    } finally {
      view.unmount();
    }
  },
);

it.each(["main", "readonly"])(
  "keeps ambiguous and unidentified tool events independent in %s",
  async (surface) => {
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "think",
          role: "assistant",
          type: "reasoning",
          content: "Initial plan",
        },
        { id: "note", role: "assistant", content: "Intermediate status" },
        toolRecord("first", "function_call", "repeated"),
        toolRecord("second", "function_call", "repeated"),
        toolRecord("result", "function_call_output", "repeated"),
        { id: "note2", role: "assistant", content: "Still working" },
        toolRecord("in", "mcp_tool_call", ""),
        toolRecord("out", "mcp_tool_call_output", "", {
          content: [
            {
              type: "data",
              data: {
                name: "lookup",
                output: "Unpaired output",
                state: "error",
              },
            },
          ],
        }),
        { id: "answer", role: "assistant", content: "Final answer" },
      ].map((message, ordinal) => ({
        ...message,
        metadata: {
          qwenpaw_transcript_position: { turn_id: "one", turn_seq: 1, ordinal },
        },
      })),
      "history",
    );
    const renderTool = vi.fn();
    const view = render(
      surface === "main" ? (
        <ConversationTimeline records={records} />
      ) : (
        <ExecutionViewer records={records} renderTool={renderTool} />
      ),
    );
    try {
      const outer =
        surface === "main"
          ? (view.container.querySelector(
              "details[data-turn-process]",
            ) as HTMLDetailsElement)
          : view.container
              .querySelector('summary[data-status="failed"]')!
              .closest("details")!;
      expect(
        view.container.querySelectorAll("details:not(details details)"),
      ).toHaveLength(surface === "main" ? 1 : 6);
      expect(outer.querySelector("summary")).toBeVisible();
      expect(screen.getByText("Final answer").closest("details")).toBeNull();
      openDisclosure(outer);
      const prose = [
        screen.getByText("Intermediate status"),
        screen.getByText("Still working"),
      ];
      for (const note of prose) {
        expect(note).toBeVisible();
        if (surface === "main") expect(outer).toContainElement(note);
        else expect(note.closest("details")).toBeNull();
      }
      expect(outer.querySelectorAll("details")).toHaveLength(
        surface === "main" ? 6 : 1,
      );
      const failed = outer
        .querySelector(':scope details > summary[data-status="failed"]')!
        .closest("details")!;
      expect(failed.querySelector("summary")).toHaveAttribute(
        "data-status",
        "failed",
      );
      failed.open = true;
      fireEvent(failed, new Event("toggle"));
      expect(await within(failed).findByText(/Unpaired output/)).toBeVisible();
      expect(
        within(failed).getByRole("region", { name: /lookup/ }),
      ).toHaveTextContent("Unpaired output");
      expect(failed).not.toHaveTextContent("query");
      expect(renderTool).not.toHaveBeenCalled();
      expect(
        projectExecutionEntries(records).every((entry) => !entry.tool),
      ).toBe(true);
    } finally {
      view.unmount();
    }
  },
);

it("does not use whitespace as a tool pairing identity", () => {
  const records = readHistoryRecords(
    scope,
    [
      toolRecord("first", "plugin_call", " "),
      toolRecord("second", "plugin_call_output", " "),
    ],
    "blank",
  );
  expect(
    projectExecutionEntries(records).map((entry) => entry.records.length),
  ).toEqual([1, 1]);
});

it("excludes internal inbox hints and completion envelopes from display and copy without losing attachments or turn boundaries", async () => {
  const target = { kind: "inbox-run" as const, agentId: "A", runId: "r" };
  const events = [
    {
      role: "user",
      content: [
        { type: "text", text: "Question" },
        { type: "hint", hint: "hidden hint" },
        { type: "file", file_url: "/media/notes.txt" },
      ],
    },
    {
      role: "assistant",
      content: [
        { type: "tool_use", id: "same", name: "lookup", input: "first" },
      ],
    },
    { role: "user", content: [{ type: "hint", hint: "hidden boundary" }] },
    {
      role: "tool",
      content: [
        { type: "tool_result", id: "same", name: "lookup", output: "second" },
      ],
    },
    {
      role: "assistant",
      content: [
        { type: "hint", hint: "hidden reminder" },
        { type: "text", text: "Answer" },
      ],
    },
    {
      role: "assistant",
      type: "response_completed",
      content: "hidden envelope",
    },
  ].map((event, at) => ({ event, at }));
  const trace = {
    run_id: "r",
    status: "success",
    created_at: 1,
    completed_at: 5,
    meta: {},
    events,
  };
  const baseline = structuredClone(trace);
  const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(undefined);
  const view = render(
    <InboxExecutionViewer
      target={target}
      source={{ read: async () => trace }}
    />,
  );
  try {
    await screen.findByText("Answer");
    expect(screen.queryByText(/hidden envelope/)).toBeNull();
    const users = view.container.querySelectorAll('article[data-role="user"]');
    expect(users).toHaveLength(1);
    expect(
      within(users[0] as HTMLElement).getByRole("link", { name: "notes.txt" }),
    ).toBeVisible();
    const records = projectInboxTrace(target, trace);
    expect(records).toHaveLength(4);
    expect(
      projectExecutionEntries(records).map((entry) => entry.records.length),
    ).toEqual([1, 1, 1, 1]);
    expect(projectProcessGroups(records).map((group) => group.process)).toEqual(
      [false, true, true, false],
    );
    fireEvent.click(screen.getByRole("button", { name: "复制当前快照" }));
    await screen.findByText("已复制当前快照");
    const text = copy.mock.calls[0][0];
    expect(text).not.toMatch(/hidden/);
    for (const visible of [
      "Question",
      "notes.txt",
      "first",
      "second",
      "Answer",
    ])
      expect(text).toContain(visible);
    expect(trace).toEqual(baseline);
  } finally {
    view.unmount();
    copy.mockRestore();
  }
});

it("keeps user headline literals but omits assistant scroll markers from a read-only history copy", async () => {
  const records = readHistoryRecords(
    scope,
    [
      { role: "user", content: "⟦user literal⟧" },
      { role: "assistant", content: "⟦internal label⟧\nVisible reply" },
      {
        role: "assistant",
        content: [
          { type: "text", text: "<!-- ⟦hidden heading⟧ -->\nFinal reply" },
        ],
      },
    ],
    "history",
  );
  const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(undefined);
  const view = render(<ReadOnlyExecutionContent records={records} />);
  try {
    fireEvent.click(screen.getByRole("button", { name: "复制当前快照" }));
    await screen.findByText("已复制当前快照");
    expect(copy).toHaveBeenCalledWith(
      "⟦user literal⟧\n\nVisible reply\n\nFinal reply",
      copyOwner,
    );
  } finally {
    view.unmount();
    copy.mockRestore();
  }
});

it("reopens a long rich tool result without retaining its DOM or serving stale text", async () => {
  const viewer = (title: string) => {
    const result = toolRecord("r", "function_call_output", "call");
    Object.assign(result.content[0].data, {
      output: "**" + title + "**\n\n" + "Log line\n".repeat(1000),
    });
    return (
      <ExecutionViewer
        records={readHistoryRecords(
          scope,
          [toolRecord("c", "function_call", "call"), result],
          "page",
        )}
      />
    );
  };
  const view = render(viewer("Original"));
  const toggle = (details: HTMLDetailsElement, open: boolean) => {
    details.open = open;
    fireEvent(details, new Event("toggle"));
  };
  try {
    toggle(view.container.querySelector("details")!, true);
    const title = await screen.findByText("Original");
    expect(title.tagName).toBe("STRONG");
    const step = title.closest("details")!;
    toggle(step, false);
    await waitFor(() => expect(title).not.toBeInTheDocument());
    toggle(step, true);
    expect((await screen.findByText("Original")).tagName).toBe("STRONG");
    view.rerender(viewer("Updated"));
    expect((await screen.findByText("Updated")).tagName).toBe("STRONG");
    expect(screen.queryByText("Original")).toBeNull();
  } finally {
    view.unmount();
  }
});

it("renders long plain tool logs verbatim and keeps rich output in the same tool", async () => {
  const lines = Array.from(
    { length: 1000 },
    (_, index) => "结果行 " + index + " | completed",
  ).join("\n");
  const stamped = lines.replace(/^/gm, "[2026-12-16 07:00:00] INFO ");
  const rich = "Log entry\n".repeat(450);
  const result = toolRecord("r", "function_call_output", "call");
  Object.assign(result.content[0].data, {
    output: [
      { type: "text", text: lines },
      { type: "text", text: stamped },
      { type: "text", text: "[2026-12-16 07:00:00] INFO **retry**" },
      { type: "text", text: "[2026-12-16 07:00:00](/report)" },
      { type: "text", text: rich + "\nnew paragraph" },
      { type: "text", text: rich + "**warning**" },
      { type: "text", text: rich + "https://example.org/trace" },
      { type: "text", text: rich + "\n1. retained list" },
      { type: "text", text: rich + "\n|column|\n|---|\n|value|" },
      {
        type: "text",
        text: rich + "\n\u0060\u0060\u0060txt\ncode\n\u0060\u0060\u0060",
      },
      { type: "audio", audio_url: "https://example.org/sample.wav" },
    ],
  });
  const records = readHistoryRecords(
    scope,
    [toolRecord("c", "function_call", "call"), result],
    "page",
  );
  const view = render(<ExecutionViewer records={records} />);
  try {
    const process = view.container.querySelector("details")!;
    process.open = true;
    fireEvent(process, new Event("toggle"));
    const output = await screen.findByRole("region", { name: "工具输出" });
    const input = screen.getByRole("region", { name: "工具输入" });
    for (const area of [input, output]) {
      const label = area.getAttribute("aria-label")!;
      const caption = screen.getByText(label);
      expect(caption).toBeVisible();
      expect(caption.nextElementSibling).toBe(area);
      expect(area).not.toHaveTextContent(label);
    }
    expect(output.querySelector("pre")?.textContent === lines).toBe(true);
    expect(output.querySelectorAll("pre")[1]?.textContent === stamped).toBe(
      true,
    );
    await waitFor(() =>
      expect(within(output).getByText("warning").tagName).toBe("STRONG"),
    );
    expect(within(output).getByText("new paragraph").tagName).toBe("P");
    expect(within(output).getByText("retry").tagName).toBe("STRONG");
    expect(
      within(output).getByRole("link", { name: "2026-12-16 07:00:00" }),
    ).toHaveAttribute("href", "/report");
    expect(
      within(output)
        .getByRole("link", { name: "https://example.org/trace" })
        .getAttribute("href"),
    ).toBe("https://example.org/trace");
    expect(output.querySelector("ol")).toHaveTextContent("retained list");
    expect(output.querySelector("table")).toHaveTextContent("value");
    expect(output.querySelector("code")).toHaveTextContent("code");
    expect(output.querySelector("audio")).toHaveAttribute("controls");
  } finally {
    view.unmount();
  }
});

it.each([
  [false, false],
  [true, false],
  [false, true],
  [true, true],
] as const)(
  "keeps a selected log range across appends (backward=%s, timestamps=%s)",
  async (backward, stamped) => {
    const prefix = stamped ? "[2026-12-16 07:00:00] " : "";
    const log = (rows: number) =>
      Array.from(
        { length: rows },
        (_, i) => prefix + "Line " + i + " | completed",
      ).join("\n");
    const viewer = (rows: number, suffix = "") => {
      const result = toolRecord("r", "function_call_output", "call");
      Object.assign(result.content[0].data, { output: log(rows) + suffix });
      return (
        <ExecutionViewer
          records={readHistoryRecords(
            scope,
            [toolRecord("c", "function_call", "call"), result],
            "page",
          )}
        />
      );
    };
    const view = render(viewer(160));
    const selection = document.getSelection()!;
    try {
      const process = view.container.querySelector("details")!;
      process.open = true;
      fireEvent(process, new Event("toggle"));
      const output = await screen.findByRole("region", { name: "工具输出" });
      await waitFor(() => expect(output.querySelector("p,pre")).toBeTruthy());
      const text = output.querySelector("p,pre")!.firstChild!;
      expect(text.textContent).toContain("Line 159");
      selection.setBaseAndExtent(
        text,
        prefix.length + (backward ? 6 : 0),
        text,
        prefix.length + (backward ? 0 : 6),
      );
      expect(selection.toString()).toBe("Line 0");
      if (stamped) {
        for (const tail of ["[", "[2026-12-16 07:", prefix.trimEnd()]) {
          view.rerender(viewer(160, "\n" + tail));
          expect(output.querySelector("pre")?.firstChild).toBe(text);
          expect(selection.toString()).toBe("Line 0");
        }
      }
      for (const rows of [300, 500]) {
        view.rerender(viewer(rows));
        expect(output.textContent).toContain("Line " + (rows - 1));
        expect(output.closest("details")).toHaveAttribute("open");
        expect(output.closest("[data-quote-response]")).toBeNull();
        expect(selection.toString()).toBe("Line 0");
        expect(selection.anchorOffset).toBe(prefix.length + (backward ? 6 : 0));
      }
    } finally {
      selection.removeAllRanges();
      view.unmount();
    }
  },
);

it.each(["main", "readonly"])(
  "keeps steer and final text visible when a tool returns after the extra input in %s",
  async (surface) => {
    const i18n = createInstance();
    await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
    const records = readHistoryRecords(
      scope,
      [
        toolRecord("call", "function_call", "id"),
        { id: "extra", role: "user", content: "Also include totals" },
        toolRecord("result", "function_call_output", "id"),
        {
          id: "reason",
          role: "assistant",
          type: "reasoning",
          content: "working",
        },
        { id: "answer", role: "assistant", content: "Final total" },
      ].map((message, ordinal) => ({
        ...message,
        status: "completed",
        metadata: {
          ...(message.id === "extra" ? { input_kind: "steer" } : {}),
          qwenpaw_transcript_position: { turn_id: "one", turn_seq: 1, ordinal },
          qwenpaw_turn_state: { status: "completed" },
        },
      })),
      "one",
    );
    const timingByTurn = {
      [executionTurnTimingKey(records[0].scope, "one")]: {
        source: "server" as const,
        durationMs: 534000,
      },
    };
    const View = surface === "main" ? ConversationTimeline : ExecutionViewer;
    const view = render(
      <I18nextProvider i18n={i18n}>
        <View records={records} timingByTurn={timingByTurn} />
      </I18nextProvider>,
    );
    const extra = screen.getByText("Also include totals");
    expect(extra).toBeVisible();
    expect(extra.closest("article")).toHaveAttribute("data-role", "user");
    expect(extra.closest("details")).toBeNull();
    expect(screen.getByText("Final total")).toBeVisible();
    expect(screen.queryByText("working")).toBeNull();
    expect(
      view.container.querySelectorAll("details:not(details details)"),
    ).toHaveLength(surface === "main" ? 1 : 2);
    expect(screen.getAllByText(/8分 54秒/)).toHaveLength(1);
    view.unmount();
  },
);
