import { describe, expect, it } from "vitest";
import { createLiveProjection } from "./liveProjection";
import { readHistoryRecords } from "../domain/history";
import { reconcileConversationRecords } from "../domain/reconcile";

const scope = { agentId: "A", chatId: "chat" };
const header = { object: "response", id: "run", status: "in_progress" };
const message = {
  object: "message",
  id: "answer",
  role: "assistant",
  type: "message",
  content: [],
};

describe("live projection", () => {
  it("restores the current response's messages when interleaved responses reuse IDs", () => {
    const projection = createLiveProjection(scope);
    const connection = projection.begin(false);
    const first = { ...header, sequence_number: 1 };
    const second = { ...first, id: "second" };
    for (const response of [first, second]) {
      connection.accept(response);
      connection.accept({
        ...message,
        content: [{ type: "text", text: response.id }],
      });
    }
    connection.accept(first); // repeated frame must not redirect new messages
    connection.accept({ ...message, id: "extra" });
    connection.accept({ ...first, sequence_number: 2 });
    connection.accept({
      object: "content",
      msg_id: message.id,
      type: "text",
      index: 0,
      delta: true,
      text: " updated",
    });
    connection.accept({ ...first, status: "completed", sequence_number: 3 });
    const snapshot = projection.getSnapshot();
    const [a, b, extra] = snapshot.records;
    expect(a.message.content).toMatchObject([{ text: "run updated" }]);
    expect(b.message.content).toMatchObject([{ text: "second" }]);
    expect(snapshot.endedRecordKeys).toEqual(new Set([a.key]));
    connection.accept({ ...second, status: "completed", sequence_number: 2 });
    expect(projection.getSnapshot().endedRecordKeys).toEqual(
      new Set([a.key, b.key, extra.key]),
    );
  });

  it("keeps another response's tool observation when the current response ends", () => {
    let clock = 10;
    const projection = createLiveProjection(scope, () => clock);
    const connection = projection.begin(false);
    const tool = {
      ...message,
      role: "tool",
      type: "function_call_output",
      status: "in_progress",
    };
    connection.accept(header);
    connection.accept(tool);
    const first = projection.getSnapshot().records[0].key;
    const second = { ...header, id: "second" };
    connection.accept(second);
    connection.accept(tool);
    connection.accept({ ...second, status: "completed" });
    expect(projection.getSnapshot().timingByMessage).toEqual({
      [first]: {
        durationMs: 0,
        observingSinceMs: 10,
        source: "local-observation",
      },
    });
    clock = 510;
    connection.accept(header);
    connection.accept({ ...tool, status: "completed" });
    expect(projection.getSnapshot().timingByMessage[first].durationMs).toBe(
      500,
    );
  });

  it.each([true, false])(
    "preserves reused message IDs in separate replay responses and applies later deltas to their current owner (position: %s)",
    (positioned) => {
      const projection = createLiveProjection(scope);
      const replay = projection.begin(true);
      for (const number of [1, 2]) {
        replay.accept({
          object: "response",
          id: `response-${number}`,
          status: "completed",
          output: [
            {
              ...message,
              content: [{ type: "text", text: `answer-${number}` }],
              metadata: positioned
                ? {
                    qwenpaw_transcript_position: {
                      turn_id: `turn-${number}`,
                      turn_seq: number,
                      ordinal: 1,
                    },
                  }
                : undefined,
            },
          ],
        });
      }
      replay.accept({ type: "replay_end" });
      expect(
        projection
          .getSnapshot()
          .records.map((record) => record.message.content),
      ).toEqual([
        [{ type: "text", text: "answer-1" }],
        [{ type: "text", text: "answer-2" }],
      ]);
      replay.accept({
        object: "content",
        msg_id: message.id,
        index: 0,
        type: "text",
        delta: true,
        text: " continued",
      });
      expect(
        projection
          .getSnapshot()
          .records.map((record) => record.message.content),
      ).toEqual([
        [{ type: "text", text: "answer-1" }],
        [expect.objectContaining({ text: "answer-2 continued" })],
      ]);
      expect(
        new Set(projection.getSnapshot().records.map((record) => record.key))
          .size,
      ).toBe(2);
      replay.finish();
      projection.dispose();
    },
  );

  it.each(["completed", "failed", "canceled", "cancelled"])(
    "ends only messages belonging to an explicitly %s response",
    (status) => {
      const projection = createLiveProjection(scope);
      const connection = projection.begin(false);
      connection.accept(header);
      connection.accept({
        ...message,
        id: "tool-one",
        type: "function_call",
        status: "completed",
      });
      expect(projection.getSnapshot().endedRecordKeys.size).toBe(0);
      const first = projection.getSnapshot().records[0].key;
      connection.accept({
        ...header,
        status,
        created_at: "2026-12-10T23:59:50Z",
        completed_at: "2026-12-11T00:00:05Z",
        error: { message: "first response only" },
      });
      expect([...projection.getSnapshot().endedRecordKeys]).toEqual([first]);
      expect(projection.getSnapshot().completedAtByRecord[first]).toBe(
        "2026-12-11T00:00:05.000Z",
      );
      connection.accept({ ...header, id: "second" });
      expect(projection.getSnapshot().response).toEqual({
        ...header,
        id: "second",
      });
      connection.accept({
        ...message,
        id: "tool-two",
        type: "function_call",
        status: "completed",
      });
      const second = projection.getSnapshot().records[1].key;
      connection.finish();
      expect(
        projection.getSnapshot().completedAtByRecord[second],
      ).toBeUndefined();
      expect(projection.getSnapshot().endedRecordKeys.has(first)).toBe(true);
      expect(projection.getSnapshot().endedRecordKeys.has(second)).toBe(false);
      const replay = projection.begin(true);
      replay.accept({
        ...header,
        id: "second",
        status: "completed",
        completed_at: "2026-12-11T01:00:00Z",
        output: [{ ...message, id: "tool-two" }],
      });
      expect(projection.getSnapshot().endedRecordKeys.has(second)).toBe(false);
      expect(
        projection.getSnapshot().completedAtByRecord[second],
      ).toBeUndefined();
      replay.accept({ type: "replay_end" });
      expect(projection.getSnapshot().endedRecordKeys.has(second)).toBe(true);
      expect(projection.getSnapshot().completedAtByRecord[second]).toBe(
        "2026-12-11T01:00:00.000Z",
      );
      expect(projection.getSnapshot().completedAtByRecord[first]).toBe(
        "2026-12-11T00:00:05.000Z",
      );
      replay.finish();
    },
  );
  it("merges deltas by content index and deduplicates known response sequence numbers", () => {
    const projection = createLiveProjection(scope);
    const connection = projection.begin(false);
    connection.accept(header);
    connection.accept(message);
    const delta = {
      object: "content",
      msg_id: "answer",
      type: "text",
      delta: true,
      index: 0,
      text: "hello",
      sequence_number: 2,
    };
    connection.accept(delta);
    connection.accept(delta);
    connection.accept({
      ...delta,
      index: 1,
      text: "second",
      sequence_number: 3,
    });
    connection.accept({ ...delta, text: " world", sequence_number: 4 });
    expect(projection.getSnapshot().records[0].message.content).toMatchObject([
      { text: "hello world" },
      { text: "second" },
    ]);
    connection.accept({
      ...header,
      status: "failed",
      output: [],
      error: { message: "tool failed" },
    });
    expect(projection.getSnapshot().response).toMatchObject({
      status: "failed",
      error: { message: "tool failed" },
    });
    expect(projection.getSnapshot().response).not.toHaveProperty("output");
    expect(projection.getSnapshot().records[0].message.content).toMatchObject([
      { text: "hello world" },
      { text: "second" },
    ]);
  });

  it("retains visible output until a full materialized replay boundary and ignores obsolete connections", () => {
    const projection = createLiveProjection(scope);
    const old = projection.begin(false);
    old.accept({ ...message, content: [{ type: "text", text: "visible" }] });
    const replay = projection.begin(true);
    replay.accept({
      ...message,
      content: [{ type: "text", text: "replayed" }],
    });
    old.accept({ ...message, content: [{ type: "text", text: "stale" }] });
    expect(projection.getSnapshot().records[0].message.content).toMatchObject([
      { text: "visible" },
    ]);
    replay.accept({ type: "replay_end" });
    expect(projection.getSnapshot().records[0].message.content).toMatchObject([
      { text: "replayed" },
    ]);
  });

  it("keeps output when replay closes before its boundary", () => {
    const projection = createLiveProjection(scope);
    projection
      .begin(false)
      .accept({ ...message, content: [{ type: "text", text: "visible" }] });
    const replay = projection.begin(true);
    replay.accept({ ...message, content: [] });
    replay.finish();
    expect(projection.getSnapshot()).toMatchObject({
      needsReconcile: true,
      replaying: false,
    });
    expect(projection.getSnapshot().records[0].message.content).toMatchObject([
      { text: "visible" },
    ]);
  });

  it("joins streaming tool arguments and does not erase output on empty envelope updates", () => {
    const projection = createLiveProjection(scope);
    const connection = projection.begin(false);
    connection.accept({ ...message, type: "plugin_call" });
    const delta = {
      object: "content",
      msg_id: "answer",
      type: "data",
      index: 0,
      delta: true,
    };
    connection.accept({ ...delta, data: { arguments: '{"x":' } });
    connection.accept({ ...delta, data: { arguments: "1}" } });
    connection.accept({ ...message, type: "plugin_call", status: "completed" });
    expect(projection.getSnapshot().records[0].message.content).toMatchObject([
      { data: { arguments: '{"x":1}' } },
    ]);
  });
});

describe("history reconciliation", () => {
  it.each([false, true])(
    "retains both historical turns when a live alias lacks its turn (settled %s)",
    (settled) => {
      const live = readHistoryRecords(scope, [message], "live");
      const history = readHistoryRecords(
        scope,
        [1, 2].map((seq) => ({
          ...message,
          id: `stored-${seq}`,
          content: `answer ${seq}`,
          metadata: {
            original_id: message.id,
            qwenpaw_transcript_position: {
              turn_id: `turn-${seq}`,
              turn_seq: seq,
              ordinal: 1,
            },
          },
        })),
        "history",
      );
      expect(reconcileConversationRecords(history, live, settled)).toEqual({
        records: [...history, ...live],
        unconfirmed: live,
      });
    },
  );

  it.each(["assistant", "user"])(
    "rejects an alias with a conflicting role or user receipt (%s)",
    (role) => {
      const live = readHistoryRecords(
        scope,
        [
          {
            ...message,
            role: "user",
            metadata: { qwenpaw_client_message_id: "new" },
          },
        ],
        "live",
      );
      const history = readHistoryRecords(
        scope,
        [
          {
            ...message,
            id: "stored",
            role,
            metadata: {
              original_id: message.id,
              metadata: { qwenpaw_client_message_id: "old" },
            },
          },
        ],
        "history",
      );
      expect(reconcileConversationRecords(history, live, true)).toEqual({
        records: [...history, ...live],
        unconfirmed: live,
      });
    },
  );

  it("keeps one live answer across disjoint fragments of the same position", () => {
    const live = readHistoryRecords(scope, [message], "live");
    const history = readHistoryRecords(
      scope,
      [0, 2].map((start) => ({
        ...message,
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "one",
            turn_seq: 1,
            ordinal: 1,
          },
          qwenpaw_history_fragment: {
            content_start: start,
            content_end: start + 1,
            content_total: 3,
          },
        },
      })),
      "history",
    );
    expect(reconcileConversationRecords(history, live, true)).toEqual({
      records: live,
      unconfirmed: live,
    });
  });

  it("replaces only matched settled messages and preserves their visible keys", () => {
    const live = readHistoryRecords(
      scope,
      [{ ...message, content: "live" }],
      "live",
    );
    const history = readHistoryRecords(
      scope,
      [
        {
          ...message,
          content: "persisted",
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 1,
            },
          },
        },
      ],
      "history",
    );
    expect(
      reconcileConversationRecords(history, live, false).records[0].message
        .content,
    ).toBe("live");
    const settled = reconcileConversationRecords(history, live, true);
    expect(settled.records[0].message.content).toBe("persisted");
    expect(settled.records[0].key).toBe(live[0].key);
    expect(settled.unconfirmed).toEqual([]);
    const aliased = {
      ...live[0],
      message: {
        ...live[0].message,
        metadata: { original_id: live[0].message.id },
      },
    };
    expect(
      reconcileConversationRecords(history, [aliased], true).unconfirmed,
    ).toEqual([]);
    // Multiple identity keys are one candidate; duplicate occurrences are ambiguous.
    const duplicate = reconcileConversationRecords(
      history,
      [aliased, aliased],
      true,
    );
    expect(duplicate.records).toEqual([...history, aliased]);
    expect(duplicate.unconfirmed).toEqual([aliased]);
  });

  it("does not treat similar text, another scope, or a partial page as persistence confirmation", () => {
    const live = readHistoryRecords(
      scope,
      [{ ...message, content: "same" }],
      "live",
    );
    const other = readHistoryRecords(
      { ...scope, chatId: "other" },
      [{ ...message, content: "same" }],
      "history",
    );
    expect(
      reconcileConversationRecords(other, live, true).records,
    ).toHaveLength(2);
    const otherAgent = readHistoryRecords(
      { ...scope, agentId: "B" },
      [{ ...message, content: "same" }],
      "history",
    );
    const isolated = reconcileConversationRecords(otherAgent, live, true);
    expect(isolated.records).toEqual([...otherAgent, ...live]);
    expect(isolated.unconfirmed).toEqual(live);
    const turnMessage = (turnId: string, turnSeq: number) => ({
      ...message,
      content: "same",
      metadata: {
        qwenpaw_transcript_position: {
          turn_id: turnId,
          turn_seq: turnSeq,
          ordinal: 1,
        },
      },
    });
    const previousTurn = readHistoryRecords(
      scope,
      [turnMessage("previous", 1)],
      "history",
    );
    const currentTurn = readHistoryRecords(
      scope,
      [turnMessage("current", 2)],
      "live",
    );
    const distinctTurns = reconcileConversationRecords(
      previousTurn,
      currentTurn,
      true,
    );
    expect(distinctTurns.records).toEqual([...previousTurn, ...currentTurn]);
    expect(distinctTurns.unconfirmed).toEqual(currentTurn);
    const partial = readHistoryRecords(
      scope,
      [
        {
          ...message,
          content: "part",
          metadata: {
            qwenpaw_history_fragment: {
              content_start: 1,
              content_end: 2,
              content_total: 3,
            },
          },
        },
      ],
      "history",
    );
    expect(
      reconcileConversationRecords(partial, live, true).unconfirmed,
    ).toEqual(live);
    expect(
      reconcileConversationRecords(
        readHistoryRecords(
          scope,
          [{ role: "assistant", content: "same" }],
          "history",
        ),
        live,
        true,
      ).records,
    ).toHaveLength(2);
  });
});

describe("tool observation timing", () => {
  it.each(["in_progress", "completed"])(
    "retains the %s tool observation when a response supplies its persisted position",
    (status) => {
      let time = 100;
      const projection = createLiveProjection(scope, () => time);
      const connection = projection.begin(false);
      connection.accept(header);
      const position = { turn_id: "turn", ordinal: 2 };
      const result = {
        object: "message",
        id: "result",
        role: "tool",
        type: "function_call_output",
        status: "in_progress",
        content: [],
        metadata: { qwenpaw_transcript_position: position },
      };
      connection.accept(result);
      const initial = projection.getSnapshot();
      time = 600;
      if (status === "completed") connection.accept({ ...result, status });
      time = 900;
      connection.accept({
        ...header,
        status,
        output: [
          {
            ...result,
            status,
            metadata: {
              qwenpaw_transcript_position: { ...position, turn_seq: 3 },
            },
          },
        ],
      });
      const current = projection.getSnapshot();
      const key = current.records[0].key;
      expect(key).not.toBe(initial.records[0].key);
      expect(current.timingByMessage).toEqual({
        [key]:
          status === "completed"
            ? {
                durationMs: 500,
                observedFromMs: 100,
                source: "local-observation",
              }
            : {
                durationMs: 0,
                observingSinceMs: 100,
                source: "local-observation",
              },
      });
      expect(
        initial.timingByMessage[initial.records[0].key].observingSinceMs,
      ).toBe(100);
      connection.finish();
      if (status === "in_progress")
        expect(projection.getSnapshot().timingByMessage).toEqual({});
    },
  );

  it.each([
    { turn_id: "another", ordinal: 2 },
    { turn_id: "turn", ordinal: 3 },
  ])(
    "discards an observation when the position conflicts with %j",
    (position) => {
      const projection = createLiveProjection(scope, () => 100);
      const connection = projection.begin(false);
      connection.accept(header);
      connection.accept({
        object: "message",
        id: "result",
        role: "tool",
        type: "function_call_output",
        status: "in_progress",
        metadata: {
          qwenpaw_transcript_position: { turn_id: "turn", ordinal: 2 },
        },
      });
      connection.accept({
        object: "message",
        id: "result",
        status: "completed",
        metadata: { qwenpaw_transcript_position: { ...position, turn_seq: 3 } },
      });
      expect(projection.getSnapshot().timingByMessage).toEqual({});
    },
  );

  it("measures only an observed output lifecycle and keeps the first terminal duration", () => {
    let time = 100;
    const projection = createLiveProjection(scope, () => time);
    const connection = projection.begin(false);
    connection.accept({
      object: "message",
      id: "call",
      role: "assistant",
      type: "plugin_call",
      status: "completed",
      content: [],
    });
    expect(projection.getSnapshot().timingByMessage).toEqual({});
    connection.accept({
      object: "message",
      id: "result",
      role: "tool",
      type: "plugin_call_output",
      status: "in_progress",
      content: [],
    });
    const runningRecord = projection
      .getSnapshot()
      .records.find((record) => record.message.id === "result")!;
    expect(projection.getSnapshot().timingByMessage[runningRecord.key]).toEqual(
      {
        durationMs: 0,
        observingSinceMs: 100,
        source: "local-observation",
      },
    );
    time = 1650;
    connection.accept({ object: "message", id: "result", status: "completed" });
    const record = projection
      .getSnapshot()
      .records.find((record) => record.message.id === "result")!;
    expect(projection.getSnapshot().timingByMessage[record.key]).toEqual({
      durationMs: 1550,
      observedFromMs: 100,
      source: "local-observation",
    });
    time = 8000;
    connection.accept({ object: "message", id: "result", status: "completed" });
    expect(
      projection.getSnapshot().timingByMessage[record.key].durationMs,
    ).toBe(1550);
    connection.accept({
      object: "response",
      id: "final",
      status: "completed",
      output: [
        {
          id: "materialized",
          role: "tool",
          type: "plugin_call_output",
          status: "completed",
          content: [],
        },
      ],
    });
    expect(Object.keys(projection.getSnapshot().timingByMessage)).toHaveLength(
      1,
    );
  });
  it("does not manufacture duration from terminal-only messages, disconnects or replay", () => {
    const projection = createLiveProjection(scope, () => 100);
    const direct = projection.begin(false);
    direct.accept({
      object: "message",
      id: "terminal-only",
      role: "tool",
      type: "plugin_call_output",
      status: "completed",
      content: [],
    });
    direct.accept({
      object: "message",
      id: "unfinished",
      role: "tool",
      type: "plugin_call_output",
      status: "in_progress",
      content: [],
    });
    direct.finish();
    expect(projection.getSnapshot().timingByMessage).toEqual({});
    const replay = projection.begin(true);
    replay.accept({
      object: "message",
      id: "unfinished",
      role: "tool",
      type: "plugin_call_output",
      status: "in_progress",
      content: [],
    });
    replay.accept({ type: "replay_end" });
    replay.accept({ object: "message", id: "unfinished", status: "completed" });
    direct.accept({ object: "message", id: "unfinished", status: "completed" });
    expect(projection.getSnapshot().timingByMessage).toEqual({});
  });
});

it("stops live observation when a new connection supersedes it or the response terminates without a tool result", () => {
  const projection = createLiveProjection(scope, () => 100);
  const event = {
    object: "message",
    id: "pending",
    role: "tool",
    type: "plugin_call_output",
    status: "in_progress",
    content: [],
  };
  const first = projection.begin(false);
  first.accept(event);
  expect(
    Object.values(projection.getSnapshot().timingByMessage)[0].observingSinceMs,
  ).toBe(100);
  const replay = projection.begin(true);
  expect(projection.getSnapshot().timingByMessage).toEqual({});
  first.accept({ ...event, status: "completed" });
  replay.accept(event);
  expect(projection.getSnapshot().timingByMessage).toEqual({});
  replay.finish();
  const next = projection.begin(false);
  next.accept(event);
  next.accept({ object: "response", id: "response", status: "failed" });
  expect(projection.getSnapshot().timingByMessage).toEqual({});
});

it.each(["completed", "failed", "canceled", "cancelled"])(
  "uses response wall-clock duration for %s and never sums tool durations",
  (status) => {
    let clock = 100;
    const projection = createLiveProjection(scope, () => clock);
    const connection = projection.begin(false);
    connection.accept({ ...header, created_at: "2026-12-10T00:00:00+00:00" });
    connection.accept({
      ...message,
      metadata: {
        qwenpaw_transcript_position: { turn_id: "turn", ordinal: 1 },
      },
    });
    const key = JSON.stringify([scope.agentId, scope.chatId, "turn"]);
    expect(projection.getSnapshot()).toMatchObject({
      statusByTurn: { [key]: "running" },
    });
    expect(projection.getSnapshot().timingByTurn[key]).toEqual({
      durationMs: 0,
      observingSinceMs: 100,
      source: "local-observation",
    });
    for (const [index, id] of ["parallel-one", "parallel-two"].entries()) {
      connection.accept({
        object: "message",
        id,
        role: "tool",
        type: "plugin_call_output",
        status: "in_progress",
        content: [],
        metadata: {
          qwenpaw_transcript_position: { turn_id: "turn", ordinal: index + 2 },
        },
      });
    }
    clock = 3100;
    for (const id of ["parallel-one", "parallel-two"])
      connection.accept({ object: "message", id, status: "completed" });
    expect(
      Object.values(projection.getSnapshot().timingByMessage).map(
        (timing) => timing.durationMs,
      ),
    ).toEqual([3000, 3000]);
    clock = 99999;
    connection.accept({
      ...header,
      status,
      completed_at: "2026-12-10T00:00:05+00:00",
      output: [],
    });
    expect(projection.getSnapshot().timingByTurn[key]).toEqual({
      durationMs: 5000,
      source: "server",
    });
    connection.finish();
    expect(projection.getSnapshot().timingByTurn[key].durationMs).toBe(5000);
    expect(projection.getSnapshot()).toMatchObject({
      statusByTurn: { [key]: status === "canceled" ? "cancelled" : status },
    });
  },
);
it.each([
  ["same execution", "run", "turn", "00", true],
  ["different response", "other", "turn", "00", false],
  ["different turn", "run", "other", "00", false],
  ["different start", "run", "turn", "01", false],
] as const)(
  "resumes observation only for the %s",
  (_, id, turn, second, resume) => {
    let now = 100;
    const projection = createLiveProjection(scope, () => now);
    const response = { ...header, created_at: "2026-12-10T00:00:00Z" };
    const output = (turn_id: string) => ({
      ...message,
      metadata: { qwenpaw_transcript_position: { turn_id, ordinal: 1 } },
    });
    const first = projection.begin(false);
    first.accept(response);
    first.accept(output("turn"));
    first.finish();
    expect(projection.getSnapshot().timingByTurn).toEqual({});
    for (const at of [4000, 7000]) {
      now = at;
      const replay = projection.begin(true);
      replay.accept({
        ...response,
        id,
        created_at: `2026-12-10T00:00:${second}Z`,
        output: [output(turn)],
      });
      expect(projection.getSnapshot().timingByTurn).toEqual({});
      replay.accept({ type: "replay_end" });
      expect(Object.values(projection.getSnapshot().timingByTurn)).toEqual(
        resume
          ? [
              {
                durationMs: 0,
                observingSinceMs: 100,
                source: "local-observation",
              },
            ]
          : [],
      );
      if (at === 7000 && resume) {
        replay.accept({
          ...response,
          status: "completed",
          completed_at: "2026-12-10T00:00:08Z",
        });
        expect(Object.values(projection.getSnapshot().timingByTurn)).toEqual([
          { durationMs: 8000, source: "server" },
        ]);
      }
      replay.finish();
    }
  },
);

it("drops interrupted turn observations and does not restart their clocks during replay", () => {
  const projection = createLiveProjection(scope, () => 100);
  const connection = projection.begin(false);
  const output = {
    ...message,
    metadata: { qwenpaw_transcript_position: { turn_id: "turn", ordinal: 1 } },
  };
  connection.accept(header);
  connection.accept(output);
  expect(Object.keys(projection.getSnapshot().timingByTurn)).toHaveLength(1);
  connection.finish();
  expect(projection.getSnapshot().timingByTurn).toEqual({});
  expect(Object.values(projection.getSnapshot().statusByTurn)).toEqual([
    "unknown",
  ]);
  const replay = projection.begin(true);
  replay.accept(header);
  replay.accept(output);
  replay.accept({ type: "replay_end" });
  expect(projection.getSnapshot().timingByTurn).toEqual({});
  replay.accept({
    ...header,
    status: "completed",
    created_at: "2026-12-10T00:00:00Z",
    completed_at: "2026-12-10T00:00:03Z",
  });
  expect(Object.values(projection.getSnapshot().timingByTurn)).toEqual([
    { durationMs: 3000, source: "server" },
  ]);
});
it.each([
  ["invalid", "2026-12-10T00:00:03Z"],
  ["2026-02-30T00:00:00Z", "2026-03-02T00:00:03Z"],
  ["2026-12-09T24:00:00Z", "2026-12-10T00:00:03Z"],
  ["2026-12-10T00:00:05Z", "2026-12-10T00:00:03Z"],
  ["2026-12-10T00:00:00", "2026-12-10T00:00:03"],
])(
  "does not invent completed duration from invalid or unzoned timestamps %s",
  (created_at, completed_at) => {
    const projection = createLiveProjection(scope);
    const connection = projection.begin(false);
    connection.accept({
      ...header,
      status: "completed",
      created_at,
      completed_at,
      output: [
        {
          ...message,
          metadata: {
            qwenpaw_transcript_position: { turn_id: "turn", ordinal: 1 },
          },
        },
      ],
    });
    expect(projection.getSnapshot().timingByTurn).toEqual({});
  },
);
it("freezes observation on first completion but accepts late server timing", () => {
  let clock = 20;
  const projection = createLiveProjection(scope, () => clock);
  const connection = projection.begin(false);
  connection.accept({ ...header, created_at: "2026-12-10T00:00:00Z" });
  connection.accept({
    ...message,
    metadata: { qwenpaw_transcript_position: { turn_id: "one", ordinal: 1 } },
  });
  const terminal = { ...header, status: "completed" };
  clock = 120;
  connection.accept(terminal);
  clock = 800;
  connection.accept({ ...terminal, sequence_number: 9 });
  expect(Object.values(projection.getSnapshot().timingByTurn)).toEqual([
    { durationMs: 100, source: "local-observation" },
  ]);
  connection.accept({ ...terminal, completed_at: "2026-12-10T00:00:01Z" });
  connection.finish();
  expect(Object.values(projection.getSnapshot().timingByTurn)).toEqual([
    { durationMs: 1000, source: "server" },
  ]);
});

it("keeps local terminal timing labeled as observation and suppresses ambiguous turn ownership", () => {
  let clock = 20;
  const projection = createLiveProjection(scope, () => clock);
  const connection = projection.begin(false);
  connection.accept(header);
  connection.accept({
    ...message,
    metadata: { qwenpaw_transcript_position: { turn_id: "one", ordinal: 1 } },
  });
  clock = 120;
  connection.accept({ ...header, status: "failed" });
  expect(Object.values(projection.getSnapshot().timingByTurn)).toEqual([
    { durationMs: 100, source: "local-observation" },
  ]);
  connection.accept({
    ...message,
    id: "another",
    metadata: { qwenpaw_transcript_position: { turn_id: "two", ordinal: 1 } },
  });
  expect(projection.getSnapshot().timingByTurn).toEqual({});
});

it("holds replay usage until its boundary and ignores obsolete connection usage", () => {
  const projection = createLiveProjection(scope);
  const original = projection.begin(false);
  original.accept({ type: "turn_usage", usage: { total_tokens: 10 } });
  const usage = {
    total_tokens: 30,
    cache_observed: true,
    cache_read_tokens: 5,
    cache_eligible_input_tokens: 10,
    session_cache_observed: true,
    session_cache_read_tokens: 25,
    session_cache_eligible_input_tokens: 50,
    session_cache_hit_rate: 50,
  };
  const replay = projection.begin(true);
  replay.accept({ type: "turn_usage", usage });
  replay.accept({ type: "turn_usage", usage });
  expect(projection.getSnapshot().usage?.usage?.total_tokens).toBe(10);
  original.accept({ type: "turn_usage", usage: { total_tokens: 999 } });
  expect(projection.getSnapshot().usage?.usage?.total_tokens).toBe(10);
  replay.accept(message);
  replay.accept({ type: "replay_end" });
  expect(projection.getSnapshot().usage?.usage).toEqual(usage);
  const reconnect = projection.begin(true);
  reconnect.accept({ type: "turn_usage", usage });
  reconnect.accept(message);
  reconnect.accept({ type: "replay_end" });
  expect(projection.getSnapshot().usage?.usage).toEqual(usage);
  projection.dispose();
  replay.accept({ type: "turn_usage", usage: { total_tokens: 999 } });
  reconnect.accept({ type: "turn_usage", usage: { total_tokens: 999 } });
  expect(projection.getSnapshot().usage?.usage).toEqual(usage);
});

it("does not apply the same reset message twice or publish an incomplete reset replay", () => {
  const projection = createLiveProjection(scope);
  const connection = projection.begin(false);
  const reset = { ...message, metadata: { context_reset: true } };
  connection.accept(reset);
  connection.accept({ type: "turn_usage", usage: { total_tokens: 12 } });
  connection.accept({
    object: "response",
    id: "run",
    status: "completed",
    output: [reset],
  });
  expect(projection.getSnapshot().records).toHaveLength(1);
  expect(
    projection
      .getSnapshot()
      .endedRecordKeys.has(projection.getSnapshot().records[0].key),
  ).toBe(true);
  expect(projection.getSnapshot().usage?.usage?.total_tokens).toBe(12);
  expect(projection.getSnapshot().usage?.context_usage?.max_input_length).toBe(
    0,
  );
  const replay = projection.begin(true);
  replay.accept(reset);
  replay.finish();
  expect(projection.getSnapshot().usage?.usage?.total_tokens).toBe(12);
  projection.dispose();
});

it("retains cloned rate-limit controls without creating history and clears them only for a new submission", () => {
  const projection = createLiveProjection(scope);
  const first = projection.begin(false);
  const event = { type: "rate_limited", alternatives: [{ model_id: "m" }] };
  first.accept(event);
  event.alternatives[0].model_id = "mutated";
  expect(projection.getSnapshot().rateLimit?.alternatives).toEqual([
    { model_id: "m" },
  ]);
  expect(projection.getSnapshot().records).toEqual([]);
  projection.begin(true);
  expect(projection.getSnapshot().rateLimit).toBeDefined();
  projection.begin(false);
  expect(projection.getSnapshot().rateLimit).toBeUndefined();
  first.accept(event);
  expect(projection.getSnapshot().rateLimit).toBeUndefined();
});

it.each(["rate_limited", "reconnect_required", "turn_usage"])(
  "does not forward %s to an owner closed during publication",
  (type) => {
    const projection = createLiveProjection(scope);
    const received: unknown[] = [];
    const connection = projection.begin(false, (event) => received.push(event));
    projection.subscribe(() => projection.dispose());
    connection.accept({ type });
    expect(received).toEqual([]);
  },
);
