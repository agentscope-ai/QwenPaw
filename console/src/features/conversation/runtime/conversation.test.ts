import { describe, expect, it, vi } from "vitest";
import { projectConversationRows } from "../domain/conversationRows";
import { readHistoryRecords } from "../domain/history";
import { conversationCopyText } from "../domain/copyText";
import { createConversationActivation } from "./activation";
import { createConversationRuntime } from "./conversation";
import type { ExecutionTransport } from "../transport/execution";
import type { ChatMessagePage, Message } from "../../../api/types/chat";
import * as apiRequest from "../../../api/request";
import { createToolCardOwner } from "../components/plugins/toolControlOwner";
import { conversationActivity } from "../../conversation-host/activityGate";

const session = {
  agentId: "agent",
  chatId: "chat",
  runtimeSessionId: "runtime",
  userId: "user",
  channel: "console",
};
const frame = (event: unknown) => `data: ${JSON.stringify(event)}\n\n`;
const response = () =>
  new Response(
    frame({ object: "response", id: "run", status: "in_progress" }) +
      frame({
        object: "message",
        id: "answer",
        role: "assistant",
        content: [{ type: "text", text: "answer" }],
      }) +
      frame({ object: "response", id: "run", status: "completed" }),
  );
const page = (messages: Message[]): ChatMessagePage => ({
  messages,
  has_more: false,
});
function createTransport(): ExecutionTransport {
  return {
    send: vi.fn().mockImplementation(async () => response()),
    resume: vi.fn().mockImplementation(async () => response()),
    stop: vi.fn().mockResolvedValue({ stopped: true }),
    status: vi.fn().mockResolvedValue({ status: "idle" }),
  };
}

function setup() {
  const readPage = vi.fn().mockResolvedValue(page([]));
  const execution = createTransport();
  const runtime = createConversationRuntime(session, {
    history: { readPage },
    execution,
  });
  return { runtime, readPage, execution };
}

describe("unified conversation runtime", () => {
  it("routes a revocable fork check by chat ID even when a sibling shares the runtime session", async () => {
    const { runtime } = setup();
    const activation = createConversationActivation(
      { kind: "chat", session },
      { createRuntime: () => runtime },
    );
    const reply = (chatId: string) =>
      projectConversationRows(
        readHistoryRecords(
          { ...session, chatId },
          [
            {
              role: "assistant",
              id: "answer",
              content: "answer",
              metadata: {
                qwenpaw_transcript_position: {
                  turn_id: "turn",
                  turn_seq: 1,
                  ordinal: 0,
                },
              },
            },
          ],
          "page",
        ),
      )[0];
    const request = vi
      .spyOn(apiRequest, "request")
      .mockResolvedValue({ can_fork: true });
    try {
      expect(() => activation.checkFork(reply("sibling"))).toThrow(
        "Conversation changed",
      );
      expect(request).not.toHaveBeenCalled();
      const trigger = new AbortController();
      const result = activation.checkFork(
        reply(session.chatId),
        trigger.signal,
      );
      trigger.abort();
      await expect(result).rejects.toMatchObject({ name: "AbortError" });
      expect(request).toHaveBeenCalledExactlyOnceWith(
        "/chats/chat/fork-capability?turn_id=turn",
        {
          headers: { "X-Agent-Id": "agent" },
          signal: expect.objectContaining({ aborted: true }),
        },
      );
    } finally {
      activation.dispose();
      request.mockRestore();
    }
  });
  it.each(["different tool", "different turn", "different history name"])(
    "withdraws ambiguous background ownership on %s without sending a command",
    async (conflict) => {
      const { runtime, readPage } = setup();
      const owner = createToolCardOwner(
        runtime.toolControl,
        runtime.backgroundTasks,
      );
      const call = (turn: string, name: string): Message => ({
        id: turn,
        role: "assistant",
        type: "function_call",
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: turn,
            turn_seq: 1,
            ordinal: 1,
          },
        },
        content: [{ type: "data", data: { call_id: "shared", name } }],
      });
      const info = {
        tool_call_id: "shared",
        agent_id: session.agentId,
        session_id: session.runtimeSessionId,
        tool_name: conflict === "different tool" ? "lookup" : "shell",
        started_at: 1,
        status: "offloaded",
        elapsed: 2,
      };
      const request = vi
        .spyOn(apiRequest, "request")
        .mockResolvedValue({ items: [info], total: 1 });
      try {
        readPage.mockResolvedValue(page([call("first", "shell")]));
        await runtime.read.refresh();
        await runtime.backgroundTasks.refresh();
        if (conflict === "different tool") {
          expect(runtime.backgroundTasks.getSnapshot()).toMatchObject({
            tasks: [],
            unassignedCount: 1,
          });
        } else {
          expect(owner.hasBackgroundTask("shared")).toBe(true);
          let finish!: (value: unknown) => void;
          request.mockReturnValueOnce(
            new Promise((resolve) => {
              finish = resolve;
            }),
          );
          const output = runtime.backgroundTasks.openOutput("shared");
          expect(runtime.backgroundTasks.getSnapshot().output?.phase).toBe(
            "loading",
          );
          readPage.mockResolvedValue(
            page([
              conflict === "different turn"
                ? call("second", "shell")
                : call("first", "lookup"),
            ]),
          );
          await runtime.read.refresh();
          expect(owner.hasBackgroundTask("shared")).toBe(false);
          expect(runtime.backgroundTasks.getSnapshot().output).toBeUndefined();
          expect(runtime.backgroundTasks.getSwitchState()).toBe("unknown");
          finish(info);
          await output;
          expect(runtime.backgroundTasks.getSnapshot().output).toBeUndefined();
          readPage.mockResolvedValue(page([call("first", "shell")]));
          await runtime.read.refresh();
          await runtime.backgroundTasks.refresh();
          expect(runtime.backgroundTasks.getSnapshot().tasks[0].available).toBe(
            false,
          );
          expect(runtime.backgroundTasks.getSwitchState()).toBe("unknown");
        }
        request.mockResolvedValue(info);
        await expect(owner.api.cancel("runtime", "shared")).rejects.toThrow();
        await expect(owner.api.offload("runtime", "shared")).rejects.toThrow();
        expect(
          request.mock.calls.every(([, options]) => options?.method !== "POST"),
        ).toBe(true);
      } finally {
        runtime.dispose();
        request.mockRestore();
      }
    },
  );

  it("invalidates a previously empty tool list on failure only for chats with tool evidence", async () => {
    const { runtime, readPage } = setup();
    const tasks = runtime.backgroundTasks;
    const request = vi
      .spyOn(apiRequest, "request")
      .mockResolvedValue({ items: [] });
    try {
      await runtime.read.refresh();
      request.mockRejectedValueOnce(new Error("offline"));
      await tasks.refresh();
      expect(tasks.getSwitchState()).toBeUndefined();
      readPage.mockResolvedValue(
        page([
          {
            id: "first",
            role: "assistant",
            type: "function_call",
            content: [
              { type: "data", data: { call_id: "first", name: "shell" } },
            ],
          },
        ]),
      );
      await runtime.read.refresh();
      await tasks.refresh();
      expect(tasks.getSwitchState()).toBeUndefined();
      request.mockRejectedValueOnce(new Error("offline"));
      await tasks.refresh();
      expect(tasks.getSwitchState()).toBe("unknown");
      let finish!: (value: unknown) => void;
      request.mockReturnValueOnce(
        new Promise((resolve) => {
          finish = resolve;
        }),
      );
      const refresh = tasks.refresh();
      expect(tasks.getSwitchState()).toBe("unknown");
      tasks.setObserving(false);
      finish({ items: [] });
      await refresh;
      expect(tasks.getSwitchState()).toBe("unknown");
      tasks.setObserving(true);
      await tasks.refresh();
      expect(tasks.getSwitchState()).toBeUndefined();
      expect(tasks.getSnapshot().error).toBeUndefined();
    } finally {
      runtime.dispose();
      request.mockRestore();
    }
  });

  it("checks newly observed tools before declaring the background idle", async () => {
    const { runtime, readPage } = setup();
    const { backgroundTasks: tasks } = runtime;
    const request = vi
      .spyOn(apiRequest, "request")
      .mockResolvedValue({ items: [] });
    const call = (id: string): Message => ({
      id,
      role: "assistant",
      type: "function_call",
      content: [{ type: "data", data: { call_id: id, name: "shell" } }],
    });
    try {
      await runtime.read.refresh();
      expect(tasks.getSwitchState()).toBeUndefined();
      let finish!: (value: unknown) => void;
      request.mockReturnValueOnce(
        new Promise((done) => {
          finish = done;
        }),
      );
      const older = tasks.refresh();
      readPage.mockResolvedValue(page([call("first")]));
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().records).toHaveLength(1);
      expect(tasks.getSwitchState()).toBe("checking");
      finish({ items: [] });
      await older;
      expect(tasks.getSwitchState()).toBe("checking");
      request.mockRejectedValueOnce(new Error("offline"));
      await tasks.refresh();
      expect(tasks.getSwitchState()).toBe("unknown");
      await tasks.refresh();
      expect(tasks.getSwitchState()).toBeUndefined();
      await runtime.read.refresh();
      expect(tasks.getSwitchState()).toBeUndefined();
      readPage.mockResolvedValue(page([call("first"), call("second")]));
      await runtime.read.refresh();
      expect(tasks.getSwitchState()).toBe("checking");
    } finally {
      runtime.dispose();
      request.mockRestore();
    }
  });

  it("discovers only chat-owned background tools on demand without delaying history or exposing commands through read", async () => {
    const { runtime, readPage, execution } = setup();
    const owner = createToolCardOwner(
      runtime.toolControl,
      runtime.backgroundTasks,
    );
    const task = {
      tool_call_id: "owned",
      chat_id: "chat",
      instance_id: "run",
      started_at: 20,
      tool_name: "shell",
      agent_id: "agent",
      session_id: "runtime",
      status: "offloaded",
      elapsed: 2,
      offload_remaining: null,
      kill_remaining: null,
    };
    const request = vi.spyOn(apiRequest, "request").mockResolvedValue({
      items: [task, { ...task, tool_call_id: "other-chat" }],
      total: 2,
    });
    readPage.mockResolvedValue(
      page([
        {
          id: "tool-message",
          role: "assistant",
          type: "function_call",
          content: [
            { type: "data", data: { call_id: "owned", name: "shell" } },
          ],
        },
      ]),
    );
    try {
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().records).toHaveLength(1);
      expect(request).not.toHaveBeenCalled();
      expect(runtime.read).not.toHaveProperty("backgroundTasks");
      expect(runtime.read).not.toHaveProperty("toolControl");
      await expect(owner.api.getInfo("wrong-runtime", "owned")).rejects.toThrow(
        "does not belong",
      );
      await expect(owner.api.cancel("runtime", "other-chat")).rejects.toThrow(
        "does not belong",
      );
      expect(request).not.toHaveBeenCalled();
      const permit = conversationActivity.tryFreeze(session);
      expect(permit).not.toBeNull();
      try {
        await expect(
          owner.api.cancel("runtime", "owned"),
        ).rejects.toMatchObject({ name: "AbortError" });
        expect(request).not.toHaveBeenCalled();
      } finally {
        permit?.release();
      }
      await runtime.backgroundTasks.refresh();
      expect(runtime.backgroundTasks.getSnapshot()).toMatchObject({
        tasks: [{ info: task }],
        unassignedCount: 1,
      });
      expect(runtime.backgroundTasks.getSnapshot().tasks).toHaveLength(1);
      expect(owner.hasBackgroundTask("owned")).toBe(true);
      expect(owner.hasBackgroundTask("other-chat")).toBe(false);
      readPage.mockResolvedValue(page([]));
      await runtime.read.refresh();
      await runtime.backgroundTasks.refresh();
      expect(runtime.backgroundTasks.getSnapshot().tasks[0].available).toBe(
        true,
      );
      request.mockResolvedValueOnce(task);
      await expect(owner.api.getInfo("runtime", "owned")).resolves.toEqual(
        task,
      );
      expect(request).toHaveBeenLastCalledWith(
        "/tool-calls/runtime/owned?chat_id=chat&instance_id=run",
        expect.objectContaining({
          headers: { "X-Agent-Id": "agent" },
          signal: runtime.toolControl.signal,
        }),
      );
      owner.registerBackgroundTask({
        sessionId: "runtime",
        toolCallId: "owned",
        toolName: "shell",
      });
      await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(4));
      request.mockResolvedValueOnce({ ...task, started_at: 22 });
      await expect(owner.api.cancel("runtime", "owned")).rejects.toThrow();
      expect(owner.hasBackgroundTask("owned")).toBe(false);
      expect(runtime.backgroundTasks.getSwitchState()).toBe("unknown");
      await runtime.backgroundTasks.refresh();
      expect(runtime.backgroundTasks.getSnapshot().tasks[0].available).toBe(
        false,
      );
      expect(runtime.backgroundTasks.getSwitchState()).toBe("unknown");
      await expect(runtime.backgroundTasks.cancel("owned")).rejects.toThrow();
      expect(
        request.mock.calls.every(([, options]) => options?.method !== "POST"),
      ).toBe(true);
      expect(request).toHaveBeenCalledTimes(6);
      runtime.dispose();
      expect(runtime.toolControl.signal.aborted).toBe(true);
      expect(owner.hasBackgroundTask("owned")).toBe(false);
      await expect(owner.api.cancel("runtime", "owned")).rejects.toMatchObject({
        name: "AbortError",
      });
      await runtime.backgroundTasks.refresh();
      expect(request).toHaveBeenCalledTimes(6);
      expect(execution.stop).not.toHaveBeenCalled();
    } finally {
      runtime.dispose();
      request.mockRestore();
    }
  });
  it("keeps old-page reading separate from live output and restores it on return to latest", async () => {
    const { runtime, readPage, execution } = setup();
    readPage.mockImplementation(async (_scope, _signal, before?: string) => ({
      messages: [
        {
          id: before ?? "latest",
          role: "assistant",
          content: before ?? "latest",
        },
      ],
      has_more: true,
      next_before: String(Number(before ?? 0) + 1),
      snapshot: "same",
    }));
    await runtime.read.refresh();
    for (let i = 0; i < 3; i++) await runtime.read.loadOlder();
    const older = runtime.read.getSnapshot().records;
    const historyCalls = readPage.mock.calls.length;
    await runtime.submit({ input: [{ role: "user", content: "question" }] });
    expect(runtime.read.getSnapshot().history.hasNewer).toBe(true);
    expect(runtime.read.getSnapshot().records).toBe(older);
    expect(runtime.read.getSnapshot().navigationRecords).toHaveLength(1);
    expect(
      runtime.read.getSnapshot().navigationRecords[0].message.content,
    ).toBe("question");
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    expect(readPage).toHaveBeenCalledTimes(historyCalls);
    expect(execution.stop).not.toHaveBeenCalled();
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().history.hasNewer).toBe(false);
    expect(
      runtime.read.getSnapshot().records.some((r) => r.message.id === "answer"),
    ).toBe(true);
    runtime.dispose();
  });

  it("removes rejected input from the timeline and navigation without losing earlier turns", async () => {
    const { runtime, execution } = setup();
    await runtime.submit({ input: [{ role: "user", content: "first" }] });
    const previous = runtime.read.getSnapshot();
    const order: string[][] = [];
    const unsubscribe = runtime.read.subscribe(() => {
      const records = runtime.read.getSnapshot().records;
      if (records.length > 2)
        order.push(records.map((record) => record.message.role));
    });
    vi.mocked(execution.send).mockResolvedValueOnce(
      new Response(null, { status: 400 }),
    );
    await runtime.submit({ input: [{ role: "user", content: "rejected" }] });
    const current = runtime.read.getSnapshot();
    expect(current.execution.submission?.outcome).toBe("rejected");
    expect(current.records).toEqual(previous.records);
    expect(current.navigationRecords).toEqual(previous.navigationRecords);
    vi.mocked(execution.send).mockRejectedValueOnce(new Error("offline"));
    await runtime.submit({ input: [{ role: "user", content: "unconfirmed" }] });
    const unknown = runtime.read.getSnapshot();
    expect(unknown.execution.submission?.outcome).toBe("unknown");
    expect(
      unknown.navigationRecords.map((record) => record.message.content),
    ).toEqual(["first", "unconfirmed"]);
    unsubscribe();
    expect(order.length).toBeGreaterThan(0);
    for (const roles of order)
      expect(roles).toEqual(["user", "assistant", "user"]);
    runtime.dispose();
  });

  it("owns pending input, live output and reliable history confirmation behind one read snapshot", async () => {
    const { runtime, execution, readPage } = setup();
    readPage.mockImplementation(async () => {
      const sent = vi.mocked(execution.send).mock.calls[0][1] as {
        input: Message[];
      };
      return page([
        { ...sent.input[0], id: "persisted-user" },
        {
          id: "answer",
          role: "assistant",
          content: [{ type: "text", text: "persisted answer" }],
        },
      ]);
    });
    await runtime.submit({
      input: [{ role: "user", content: [{ type: "text", text: "question" }] }],
    });
    const snapshot = runtime.read.getSnapshot();
    expect(snapshot.records.map((item) => item.message.role)).toEqual([
      "user",
      "assistant",
    ]);
    expect(snapshot.records[1].message.content).toEqual([
      { type: "text", text: "persisted answer" },
    ]);
    expect(snapshot.execution.submission?.outcome).toBe("accepted");
    expect(Object.keys(runtime.read).sort()).toEqual([
      "cancelNavigation",
      "getSnapshot",
      "loadNewer",
      "loadOlder",
      "refresh",
      "returnToLatest",
      "seek",
      "subscribe",
    ]);
    runtime.dispose();
  });

  it("keeps confirmed answers and action targets through refresh failure and retry", async () => {
    const { runtime, execution, readPage } = setup();
    const persisted = (text: string) => {
      const sent = vi.mocked(execution.send).mock.calls[0][1] as {
        input: Message[];
      };
      return page([
        { ...sent.input[0], id: "persisted-user" },
        {
          id: "answer",
          role: "assistant",
          content: [{ type: "text", text }],
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "confirmed",
              turn_seq: 1,
              ordinal: 1,
            },
          },
        },
      ]);
    };
    readPage.mockImplementationOnce(async () => persisted("final answer"));
    await runtime.submit({
      input: [{ role: "user", content: [{ type: "text", text: "question" }] }],
    });
    const capture = () => {
      const snapshot = runtime.read.getSnapshot();
      const rows = projectConversationRows(snapshot.records);
      return {
        phase: snapshot.history.phase,
        count: rows.length,
        key: rows[1]?.key,
        turn: rows[1]?.turnId,
        text: rows[1] && conversationCopyText(rows[1]),
      };
    };
    const confirmed = capture();
    expect(confirmed).toMatchObject({
      phase: "ready",
      count: 2,
      turn: "confirmed",
      text: "final answer",
    });
    const seen: ReturnType<typeof capture>[] = [];
    const unsubscribe = runtime.read.subscribe(() => seen.push(capture()));
    readPage.mockRejectedValueOnce(new Error("offline"));
    await runtime.read.refresh();
    expect(capture()).toEqual({ ...confirmed, phase: "error" });
    readPage.mockResolvedValueOnce(persisted("updated answer"));
    await runtime.read.refresh();
    expect(capture()).toEqual({ ...confirmed, text: "updated answer" });
    expect(seen.some(({ phase }) => phase === "loading")).toBe(true);
    for (const state of seen) {
      expect(state).toEqual({
        ...confirmed,
        phase: state.phase,
        text: state.phase === "ready" ? "updated answer" : "final answer",
      });
    }
    expect(execution.send).toHaveBeenCalledOnce();
    unsubscribe();
    runtime.dispose();
  });

  it("keeps unmatched input and replay responses until history confirms each turn", async () => {
    const { runtime, execution, readPage } = setup();
    await runtime.submit({
      input: [{ role: "user", content: [{ type: "text", text: "question" }] }],
    });
    expect(
      runtime.read.getSnapshot().records.map((item) => item.message.role),
    ).toEqual(["user", "assistant"]);
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().records).toHaveLength(2);
    const answers: Message[] = [1, 2].map((number) => ({
      id: "answer",
      role: "assistant",
      content: [{ type: "text", text: `replayed-${number}` }],
      metadata: {
        qwenpaw_transcript_position: {
          turn_id: `turn-${number}`,
          ordinal: 1,
        },
      },
    }));
    vi.mocked(execution.resume).mockResolvedValueOnce(
      new Response(
        answers
          .map((answer, index) =>
            frame({
              object: "response",
              id: `response-${index}`,
              status: "completed",
              output: [answer],
            }),
          )
          .join("") + frame({ type: "replay_end" }),
      ),
    );
    await runtime.resume();
    const replayed = runtime.read.getSnapshot().records;
    expect(replayed.map((record) => record.message.content)).toEqual([
      [{ type: "text", text: "question" }],
      ...answers.map((answer) => answer.content),
    ]);
    expect(new Set(replayed.map((record) => record.key)).size).toBe(3);
    const persisted = answers.map((answer, index) => ({
      ...answer,
      content: [{ type: "text", text: `persisted-${index + 1}` }],
      metadata: {
        qwenpaw_transcript_position: {
          turn_id: `turn-${index + 1}`,
          turn_seq: index + 1,
          ordinal: 1,
        },
      },
    }));
    readPage.mockResolvedValue(
      page([{ ...replayed[0].message, id: "persisted-user" }, ...persisted]),
    );
    await runtime.read.refresh();
    const confirmed = runtime.read.getSnapshot().records;
    expect(confirmed.map((record) => record.message.content)).toEqual([
      replayed[0].message.content,
      ...persisted.map((answer) => answer.content),
    ]);
    expect(confirmed.map((record) => record.key)).toEqual(
      replayed.map((record) => record.key),
    );
    expect(execution.send).toHaveBeenCalledOnce();
    expect(execution.resume).toHaveBeenCalledOnce();
    runtime.dispose();
  });

  it.each(["running", "completed"])(
    "does not resolve a lost submission from two stored messages sharing its receipt (%s first)",
    async (first) => {
      const { runtime, execution, readPage } = setup();
      vi.mocked(execution.send).mockRejectedValue(new TypeError("offline"));
      const payload = { input: [{ role: "user", content: "question" }] };
      await runtime.submit(payload);
      const requestId =
        runtime.read.getSnapshot().execution.submission!.requestId;
      const stored = (id: string, status: string) => ({
        id,
        role: "user",
        content: "question",
        metadata: {
          metadata: {
            qwenpaw_client_message_id: requestId,
            qwenpaw_turn_state: { status },
          },
        },
      });
      readPage.mockResolvedValueOnce(
        page([
          stored("a", first),
          stored("b", first === "completed" ? "running" : "completed"),
        ]),
      );
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
        "unknown",
      );
      expect(await runtime.submit(payload)).toBe(false);
      readPage.mockResolvedValueOnce(page([stored("b", "completed")]));
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().execution).toMatchObject({
        submission: { outcome: "accepted" },
        tracking: "settled",
      });
      expect(execution.send).toHaveBeenCalledOnce();
      runtime.dispose();
    },
  );

  it("keeps submission blocked after a duplicate terminal interrupts an active response", async () => {
    const { runtime, execution } = setup();
    const payload = { input: [{ role: "user", content: "question" }] };
    const previous = frame({
      object: "response",
      id: "previous",
      status: "completed",
      sequence_number: 1,
    });
    const current = frame({
      object: "response",
      id: "current",
      status: "in_progress",
      sequence_number: 1,
    });
    vi.mocked(execution.send).mockResolvedValueOnce(
      new Response(previous + current + previous),
    );
    await runtime.submit(payload);
    expect(runtime.read.getSnapshot().execution.tracking).toBe("unresolved");
    expect(await runtime.submit(payload)).toBe(false);
    expect(execution.send).toHaveBeenCalledOnce();
    vi.mocked(execution.resume).mockResolvedValueOnce(
      new Response(
        current +
          frame({ type: "replay_end" }) +
          frame({
            object: "response",
            id: "current",
            status: "completed",
            sequence_number: 2,
          }),
      ),
    );
    await runtime.resume();
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    expect(execution.send).toHaveBeenCalledOnce();
    runtime.dispose();
  });

  it("does not inherit the previous turn's terminal state after losing the next send", async () => {
    const { runtime, execution, readPage } = setup();
    const payload = { input: [{ role: "user", content: "question" }] };
    await runtime.submit(payload);
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    vi.mocked(execution.send).mockRejectedValueOnce(new TypeError("offline"));
    await runtime.submit(payload);
    const requestId =
      runtime.read.getSnapshot().execution.submission!.requestId;
    const receipt = (status: string) =>
      page([
        {
          id: "second",
          role: "user",
          content: "question",
          metadata: {
            qwenpaw_client_message_id: requestId,
            qwenpaw_turn_state: { status },
          },
        },
      ]);
    readPage.mockResolvedValueOnce(receipt("running"));
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution).toMatchObject({
      submission: { outcome: "accepted" },
      tracking: "unresolved",
    });
    expect(await runtime.submit(payload)).toBe(false);
    readPage.mockResolvedValueOnce(receipt("completed"));
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    expect(execution.send).toHaveBeenCalledTimes(2);
    runtime.dispose();
  });

  it("requires terminal evidence across disjoint fragments of one stored submission", async () => {
    const { runtime, execution, readPage } = setup();
    vi.mocked(execution.send).mockRejectedValue(new TypeError("offline"));
    await runtime.submit({ input: [{ role: "user", content: "question" }] });
    const requestId =
      runtime.read.getSnapshot().execution.submission!.requestId;
    const fragments = (lastStatus: string) =>
      page(
        [0, 2].map((start) => ({
          id: "stored",
          role: "user",
          content: "part",
          metadata: {
            qwenpaw_client_message_id: requestId,
            qwenpaw_turn_state: {
              status: start === 0 ? "completed" : lastStatus,
            },
            qwenpaw_history_fragment: {
              content_start: start,
              content_end: start + 1,
              content_total: 3,
            },
          },
        })),
      );
    readPage.mockResolvedValueOnce(fragments("running"));
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution).toMatchObject({
      submission: { outcome: "accepted" },
      tracking: "unresolved",
    });
    readPage.mockResolvedValueOnce(fragments("completed"));
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    expect(execution.send).toHaveBeenCalledOnce();
    runtime.dispose();
  });

  it.each([
    ["same", "completed", false],
    ["other", "completed", true],
    ["same", "running", true],
  ] as const)(
    "checks a queued reconnect stop against the %s receipt in %s history",
    async (owner, status, shouldStop) => {
      const { runtime, execution, readPage } = setup();
      vi.mocked(execution.send).mockRejectedValueOnce(new TypeError("offline"));
      await runtime.submit({ input: [{ role: "user", content: "same text" }] });
      const id = runtime.read.getSnapshot().execution.submission!.requestId;
      let open!: (response: Response) => void;
      vi.mocked(execution.resume).mockReturnValueOnce(
        new Promise<Response>((resolve) => {
          open = resolve;
        }),
      );
      const resuming = runtime.resume();
      const stopping = runtime.stop();
      readPage.mockResolvedValue(
        page([
          {
            role: "user",
            id: "persisted",
            content: "same text",
            metadata: {
              qwenpaw_client_message_id: owner === "same" ? id : "unrelated",
              qwenpaw_turn_state: { status },
            },
          },
        ]),
      );
      await runtime.read.refresh();
      expect(execution.stop).not.toHaveBeenCalled();
      open(response());
      expect(await stopping).toBe(shouldStop);
      await resuming;
      expect(execution.stop).toHaveBeenCalledTimes(shouldStop ? 1 : 0);
      if (shouldStop)
        expect(execution.stop).toHaveBeenCalledWith(session, undefined, id);
      expect(execution.send).toHaveBeenCalledOnce();
      expect(execution.resume).toHaveBeenCalledOnce();
      expect(conversationActivity.getOperations(session)).toEqual([]);
      runtime.dispose();
    },
  );

  it("uses the outer receipt for both recovery and merging when nested metadata disagrees", async () => {
    const { runtime, execution, readPage } = setup();
    vi.mocked(execution.send).mockRejectedValue(new TypeError("network lost"));
    try {
      await runtime.submit({
        input: [
          { role: "user", content: [{ type: "text", text: "question" }] },
        ],
      });
      const requestId =
        runtime.read.getSnapshot().execution.submission!.requestId;
      const history = (outer: string, nested: string, status = "completed") =>
        page([
          {
            id: "stored-" + outer,
            role: "user",
            content: "question",
            metadata: {
              qwenpaw_client_message_id: outer,
              metadata: {
                qwenpaw_client_message_id: nested,
                qwenpaw_turn_state: { status: "completed" },
              },
              qwenpaw_turn_state: { status },
            },
          },
        ]);
      readPage.mockResolvedValueOnce(history("other", requestId));
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
        "unknown",
      );
      expect(runtime.read.getSnapshot().records).toHaveLength(2);
      readPage.mockResolvedValueOnce(history(requestId, "other", "running"));
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().execution).toMatchObject({
        submission: { outcome: "accepted" },
        tracking: "unresolved",
      });
      readPage.mockResolvedValueOnce(history(requestId, "other"));
      await runtime.read.refresh();
      expect(runtime.read.getSnapshot().execution).toMatchObject({
        submission: { outcome: "accepted" },
        tracking: "settled",
      });
      expect(runtime.read.getSnapshot().records).toHaveLength(1);
      expect(execution.send).toHaveBeenCalledOnce();
    } finally {
      runtime.dispose();
    }
  });

  it("resolves an unknown submission only from its persisted receipt and explicit turn state", async () => {
    const { runtime, execution, readPage } = setup();
    vi.mocked(execution.send).mockRejectedValue(new TypeError("network lost"));
    await runtime.submit({
      input: [{ role: "user", content: [{ type: "text", text: "question" }] }],
    });
    expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
      "unknown",
    );
    const requestId =
      runtime.read.getSnapshot().execution.submission!.requestId;
    readPage.mockResolvedValueOnce(
      page([
        {
          id: "other-user",
          role: "user",
          content: "question",
          metadata: {
            qwenpaw_client_message_id: "different-request",
            qwenpaw_turn_state: { status: "completed" },
          },
        },
      ]),
    );
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
      "unknown",
    );
    expect(runtime.read.getSnapshot().records).toHaveLength(2);
    expect(execution.send).toHaveBeenCalledTimes(1);
    readPage.mockResolvedValue(
      page([
        {
          id: "persisted-user",
          role: "user",
          content: "question",
          metadata: {
            qwenpaw_client_message_id: requestId,
            qwenpaw_turn_state: { status: "completed" },
          },
        },
      ]),
    );
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution).toMatchObject({
      submission: { outcome: "accepted" },
      tracking: "settled",
    });
    expect(runtime.read.getSnapshot().records).toHaveLength(1);
    expect(execution.send).toHaveBeenCalledTimes(1);
    runtime.dispose();
  });

  it("keeps the confirmed turn settled when the original stream later disconnects", async () => {
    const { runtime, execution, readPage } = setup();
    let source!: ReadableStreamDefaultController<Uint8Array>;
    vi.mocked(execution.send).mockResolvedValueOnce(
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            source = controller;
          },
        }),
      ),
    );
    const sending = runtime.submit({
      input: [{ role: "user", content: [{ type: "text", text: "question" }] }],
    });
    await vi.waitFor(() =>
      expect(runtime.read.getSnapshot().execution.tracking).toBe("active"),
    );
    const id = runtime.read.getSnapshot().execution.submission!.requestId;
    readPage.mockResolvedValue(
      page([
        {
          role: "user",
          id: "persisted-user",
          content: "question",
          metadata: {
            qwenpaw_client_message_id: id,
            qwenpaw_turn_state: { status: "completed" },
          },
        },
        { role: "assistant", id: "persisted-answer", content: "final answer" },
      ]),
    );
    await runtime.read.refresh();
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    source.error(new Error("offline"));
    await sending;
    expect(runtime.read.getSnapshot().execution.tracking).toBe("settled");
    expect(runtime.read.getSnapshot().execution.error).toBeUndefined();
    expect(
      runtime.read
        .getSnapshot()
        .records.map((record) => record.message.content),
    ).toEqual(["question", "final answer"]);
    expect(execution.send).toHaveBeenCalledOnce();
    runtime.dispose();
  });

  it("does not overwrite live output with a history request that began before the stream settled", async () => {
    const { runtime, execution, readPage } = setup();
    let source!: ReadableStreamDefaultController<Uint8Array>;
    vi.mocked(execution.send).mockResolvedValue(
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            source = controller;
          },
        }),
      ),
    );
    let resolveHistory!: (value: ChatMessagePage) => void;
    readPage.mockReturnValueOnce(
      new Promise<ChatMessagePage>((resolve) => {
        resolveHistory = resolve;
      }),
    );
    const refresh = runtime.read.refresh();
    const sending = runtime.submit({
      input: [{ role: "user", content: [{ type: "text", text: "question" }] }],
    });
    await Promise.resolve();
    await Promise.resolve();
    source.enqueue(
      new TextEncoder().encode(
        frame({
          object: "message",
          id: "answer",
          role: "assistant",
          content: [{ type: "text", text: "new output" }],
        }),
      ),
    );
    await vi.waitFor(() =>
      expect(
        runtime.read
          .getSnapshot()
          .records.some((item) =>
            JSON.stringify(item.message.content).includes("new output"),
          ),
      ).toBe(true),
    );
    resolveHistory(
      page([{ id: "answer", role: "assistant", content: "stale output" }]),
    );
    await refresh;
    expect(
      runtime.read
        .getSnapshot()
        .records.some((item) => item.message.content === "stale output"),
    ).toBe(false);
    source.close();
    await sending;
    runtime.dispose();
  });
});

it("keeps an unknown steer behind the same snapshot and blocks a new ordinary send until receipt verification", async () => {
  sessionStorage.clear();
  const send = vi.fn().mockResolvedValue(response());
  const steerStatus = vi.fn().mockResolvedValue({
    scope: "backend",
    turn_id: "turn",
    can_steer: true,
    needs_sync: true,
    receipts: [],
  });
  const runtime = createConversationRuntime(session, {
    history: { readPage: vi.fn().mockResolvedValue(page([])) },
    execution: {
      send,
      resume: vi.fn(),
      stop: vi.fn(),
      status: vi.fn().mockResolvedValue({ status: "idle" }),
    },
    steer: {
      status: steerStatus,
      submit: vi.fn().mockRejectedValue(new Error("network lost")),
    },
  });
  try {
    expect(
      await runtime.steer([{ type: "text", text: "additional instruction" }]),
    ).toEqual({ outcome: "unknown" });
    const pending = runtime.read.getSnapshot().steer.pending!;
    expect(
      await runtime.submit({ input: [{ role: "user", content: "next" }] }),
    ).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect(runtime.read).not.toHaveProperty("refreshSteer");
    steerStatus.mockResolvedValue({
      scope: "backend",
      turn_id: null,
      can_steer: false,
      needs_sync: false,
      receipts: [{ ...pending.receipt, status: "failed", revision: 1 }],
    });
    await runtime.refreshSteer();
    expect(runtime.read.getSnapshot().steer.pending).toBeUndefined();
    expect(
      await runtime.submit({ input: [{ role: "user", content: "next" }] }),
    ).toBe(true);
    expect(send).toHaveBeenCalledOnce();
  } finally {
    runtime.dispose();
    sessionStorage.clear();
  }
});

it("restores historical usage, accepts trailing usage and preserves it through stale history refresh", async () => {
  const { runtime, readPage, execution } = setup();
  const context = {
    estimated_tokens: 50,
    max_input_length: 100,
    context_usage_ratio: 50,
  };
  readPage.mockResolvedValue(
    page([
      {
        id: "previous",
        role: "assistant",
        content: "previous answer",
        metadata: {
          qwenpaw_turn_usage: {
            usage: { total_tokens: 20 },
            context_usage: context,
          },
        },
      },
    ]),
  );
  await runtime.read.refresh();
  expect(runtime.read.getSnapshot().usage?.usage?.total_tokens).toBe(20);
  vi.mocked(execution.send).mockResolvedValue(
    new Response(
      frame({ object: "response", id: "new", status: "completed" }) +
        frame({ type: "turn_usage", usage: { total_tokens: 42 } }) +
        frame({
          type: "turn_usage",
          context_usage: {
            ...context,
            estimated_tokens: 0,
            context_usage_ratio: 0,
          },
        }),
    ),
  );
  await runtime.submit({ input: [{ role: "user", content: "question" }] });
  expect(runtime.read.getSnapshot().usage).toEqual({
    usage: { total_tokens: 42 },
    context_usage: { ...context, estimated_tokens: 0, context_usage_ratio: 0 },
  });
  const other = setup();
  expect(other.runtime.read.getSnapshot().usage).toBeNull();
  other.runtime.dispose();
  runtime.dispose();
});

it("honors an explicit context reset in history and live output without reviving stale usage", async () => {
  const { runtime, readPage, execution } = setup();
  const old: Message = {
    id: "old-usage",
    role: "assistant",
    content: "old answer",
    metadata: {
      qwenpaw_turn_usage: {
        usage: { total_tokens: 100 },
        context_usage: {
          estimated_tokens: 80,
          max_input_length: 1000,
          context_usage_ratio: 8,
        },
      },
    },
  };
  const reset: Message = {
    id: "reset",
    role: "system",
    content: "Context reset",
    metadata: { metadata: { context_reset: true } },
  };
  readPage.mockResolvedValue(page([old, reset]));
  await runtime.read.refresh();
  expect(runtime.read.getSnapshot().usage).toEqual({
    usage: null,
    context_usage: {
      estimated_tokens: 0,
      max_input_length: 1000,
      context_usage_ratio: 0,
    },
  });
  readPage.mockResolvedValue(page([old]));
  await runtime.read.refresh();
  expect(runtime.read.getSnapshot().usage?.usage?.total_tokens).toBe(100);
  vi.mocked(execution.send).mockResolvedValue(
    new Response(
      frame({
        object: "response",
        id: "reset-run",
        status: "completed",
        output: [reset],
      }),
    ),
  );
  await runtime.submit({ input: [{ role: "user", content: "/new" }] });
  expect(runtime.read.getSnapshot().usage).toEqual({
    usage: null,
    context_usage: {
      estimated_tokens: 0,
      max_input_length: 1000,
      context_usage_ratio: 0,
    },
  });
  vi.mocked(execution.send).mockResolvedValue(
    new Response(
      frame({ object: "response", id: "next-run", status: "completed" }) +
        frame({
          type: "turn_usage",
          usage: { total_tokens: 5 },
          context_usage: {
            estimated_tokens: 10,
            max_input_length: 1000,
            context_usage_ratio: 1,
          },
        }),
    ),
  );
  await runtime.submit({ input: [{ role: "user", content: "next" }] });
  expect(runtime.read.getSnapshot().usage?.usage?.total_tokens).toBe(5);
  expect(
    runtime.read.getSnapshot().usage?.context_usage?.estimated_tokens,
  ).toBe(10);
  runtime.dispose();
});

it("locates the requested stored row after returning to latest despite a reused client receipt", async () => {
  const { runtime, readPage } = setup();
  readPage.mockResolvedValue(
    page(
      ["other", "target"].map((id) => ({
        id,
        role: "user",
        content: "same",
        metadata: { qwenpaw_client_message_id: "shared" },
      })),
    ),
  );
  const activation = createConversationActivation(
    { kind: "chat", session },
    { createRuntime: () => runtime },
  );
  try {
    const item = { key: "local", preview: "same", clientMessageId: "shared" };
    const key = await activation.locateLatest({ ...item, messageId: "target" });
    expect(key).toBe(runtime.read.getSnapshot().records[1].key);
    expect(await activation.locateLatest(item)).toBeUndefined();
  } finally {
    activation.dispose();
  }
});

it("isolates late replay across visits sharing one runtime session and reloads history on return", async () => {
  const execution = createTransport();
  const sibling = { ...session, chatId: "sibling" };
  const onControl = vi.fn();
  const visit = (target: typeof session, text: string) => {
    const owner = createConversationRuntime(target, {
      execution,
      onControl,
      history: {
        readPage: async () =>
          page([{ id: "shared", role: "user", content: text }]),
      },
    });
    return createConversationActivation(
      { kind: "chat", session: target },
      { createRuntime: () => owner },
    );
  };
  let respond!: (response: Response) => void;
  const delayed = new Promise<Response>((resolve) => {
    respond = resolve;
  });
  vi.mocked(execution.status).mockResolvedValueOnce({ status: "running" });
  vi.mocked(execution.resume).mockReturnValueOnce(delayed);
  const first = visit(session, "before leaving");
  const pending = first.start();
  await vi.waitFor(() => expect(execution.resume).toHaveBeenCalledOnce());
  const signal = vi.mocked(execution.resume).mock.calls[0][1];
  first.dispose();
  expect(signal.aborted).toBe(true);

  const other = visit(sibling, "other chat");
  const cancel = vi.fn();
  const late = new Response(
    new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(frame({ type: "rate_limited" })),
        );
      },
      cancel,
    }),
  );
  try {
    await other.start();
    respond(late);
    await pending;
    expect(cancel).toHaveBeenCalledOnce();
    expect(onControl).not.toHaveBeenCalled();
    expect(
      other.getSnapshot().conversation?.records.map((r) => r.message.content),
    ).toEqual(["other chat"]);
  } finally {
    other.dispose();
  }
  const returned = visit(session, "after returning");
  try {
    await returned.start();
    expect(
      returned
        .getSnapshot()
        .conversation?.records.map((r) => r.message.content),
    ).toEqual(["after returning"]);
    expect(execution.resume).toHaveBeenCalledOnce();
    expect(execution.send).not.toHaveBeenCalled();
    expect(execution.stop).not.toHaveBeenCalled();
    expect(conversationActivity.getOperations(session)).toEqual([]);
  } finally {
    returned.dispose();
  }
});

it.each(["before", "after"])(
  "retires page-owned steer receipts resolved %s returning to latest",
  async (when) => {
    const receipt = {
      turn_id: "older",
      client_message_id: "client",
      user_message_id: "additional",
      content: [{ type: "text", text: "older instruction" }],
      append_seq: 1,
      revision: 2,
      status: "applied",
    };
    const message = {
      id: receipt.user_message_id,
      role: "user",
      content: receipt.content,
      metadata: {
        input_kind: "steer",
        qwenpaw_transcript_position: { turn_id: "older", ordinal: 1 },
      },
    };
    const latest = {
      ...page([{ id: "latest", role: "assistant", content: "new answer" }]),
      snapshot: "snapshot",
      has_more: true,
      next_before: "older",
    };
    const older = {
      ...page([message]),
      snapshot: "snapshot",
      steer: {
        active_turn_id: null,
        needs_sync: false,
        receipts_by_turn: { older: [receipt] },
      },
    };
    const readPage = vi
      .fn()
      .mockResolvedValueOnce(latest)
      .mockResolvedValueOnce(older)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(latest);
    let finish!: () => void;
    const wait = new Promise<void>((resolve) => {
      finish = resolve;
    });
    const status = vi.fn(async () => {
      await wait;
      return {
        scope: "backend",
        turn_id: null,
        can_steer: false,
        needs_sync: false,
        receipts: [
          { ...receipt, message },
          {
            ...receipt,
            client_message_id: "different-page",
            user_message_id: "outside",
            message: { ...message, id: "outside" },
          },
        ],
      };
    });
    const runtime = createConversationRuntime(session, {
      history: { readPage },
      execution: createTransport(),
      steer: { status, submit: vi.fn() },
    });
    try {
      const { read } = runtime;
      await read.refresh();
      await read.loadOlder();
      await read.refresh();
      expect(read.getSnapshot().history.phase).toBe("error");
      expect(read.getSnapshot().steer.receipts).toHaveLength(1);
      const sync = runtime.refreshSteer();
      expect(status).toHaveBeenCalledWith(
        expect.anything(),
        expect.any(AbortSignal),
        "older",
      );
      if (when === "before") {
        finish();
        await sync;
        expect(read.getSnapshot().records.map((r) => r.message.id)).toEqual([
          "additional",
          "latest",
        ]);
      }
      await read.refresh();
      finish();
      await sync;
      expect(read.getSnapshot().records.map((r) => r.message.id)).toEqual([
        "latest",
      ]);
      expect(read.getSnapshot().steer.receipts).toEqual([]);
      expect(read.getSnapshot().steer.status?.receipts).toEqual([]);
    } finally {
      finish();
      runtime.dispose();
    }
  },
);

it.each(["offline", "idle"])(
  "ignores a pre-reconnect status response (%s) after a manual resume takes over",
  async (late) => {
    const { runtime, execution } = setup();
    const activation = createConversationActivation(
      { kind: "chat", session },
      { createRuntime: () => runtime },
    );
    let resolveStatus!: (status: { status: "idle" }) => void;
    let rejectStatus!: (error: Error) => void;
    const delayed = new Promise<{ status: "idle" }>((resolve, reject) => {
      resolveStatus = resolve;
      rejectStatus = reject;
    });
    vi.mocked(execution.status)
      .mockResolvedValueOnce({ status: "running" })
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce({ status: "running" });
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    vi.mocked(execution.resume)
      .mockRejectedValueOnce(new Error("connection lost"))
      .mockResolvedValueOnce(
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              stream = controller;
            },
          }),
        ),
      );
    try {
      await activation.start();
      expect(runtime.read.getSnapshot().execution.tracking).toBe("unresolved");
      await activation.refresh();
      expect(execution.status).toHaveBeenCalledTimes(2);
      const signal = vi.mocked(execution.status).mock.calls[1][1];
      const resumed = activation.resume();
      await vi.waitFor(() =>
        expect(runtime.read.getSnapshot().execution.connection).toBe(
          "connected",
        ),
      );
      if (late === "offline") rejectStatus(new Error("old read failed"));
      else resolveStatus({ status: "idle" });
      await delayed.catch(() => {});
      expect(runtime.read.getSnapshot().execution).toMatchObject({
        error: undefined,
        observation: "running",
        tracking: "active",
      });
      expect(signal.aborted).toBe(true);
      stream.enqueue(
        new TextEncoder().encode(
          frame({ object: "response", id: "resumed", status: "completed" }),
        ),
      );
      stream.close();
      await resumed;
      expect(execution.status).toHaveBeenCalledTimes(3);
      expect(runtime.read.getSnapshot().execution).toMatchObject({
        error: undefined,
        observation: "running",
        tracking: "settled",
        connection: "disconnected",
      });
      expect(execution.send).not.toHaveBeenCalled();
      expect(execution.stop).not.toHaveBeenCalled();
    } finally {
      activation.dispose();
    }
  },
);

it.each(["failed", "unknown"])(
  "binds the IM route and reports %s delivery",
  async (status) => {
    const execution = createTransport();
    vi.mocked(execution.status).mockResolvedValue({
      status: "idle",
      private_reply_id: "trusted",
    });
    vi.mocked(execution.send).mockResolvedValue(
      new Response(
        frame({ type: "private_reply", status }) +
          frame({ object: "response", status: "completed" }),
      ),
    );
    const runtime = createConversationRuntime(
      { ...session, channel: "feishu" },
      { execution, history: { readPage: async () => page([]) } },
    );
    try {
      await runtime.submit({
        input: [{ role: "user", content: [{ type: "text", text: "hello" }] }],
        private_reply_id: "wrong",
      });
      expect(vi.mocked(execution.send).mock.calls[0][1]).toMatchObject({
        private_reply_id: "trusted",
        private_reply_question: "hello",
      });
      expect(runtime.read.getSnapshot().privateReplyIssue).toBe(status);
    } finally {
      runtime.dispose();
    }
  },
);
