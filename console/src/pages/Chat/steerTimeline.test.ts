import { describe, expect, it } from "vitest";
import { projectTurnTimeline } from "./steerTimeline";

const msg = (
  id: string,
  role: string,
  ordinal: number,
  anchor?: string,
  timestamp?: string,
) => ({
  id,
  role,
  content: [{ type: "text", text: id }],
  metadata: {
    after_user_message_id: anchor,
    input_kind: role === "user" ? "steer" : undefined,
    client_message_id: role === "user" ? `c-${id}` : undefined,
    qwenpaw_transcript_position: { turn_id: "t", ordinal },
    timestamp,
  },
});

describe("steer timeline ownership", () => {
  it("keeps old output ahead of steer despite final snapshot arrival order", () => {
    const rows = projectTurnTimeline(
      [
        msg("a2", "assistant", 3, "s1"),
        msg("s1", "user", 2),
        msg("tool", "assistant", 1, "u1"),
        msg("a1", "assistant", 0, "u1"),
      ],
      [],
      "t",
    );
    expect(rows.map((r) => r.kind)).toEqual(["assistant", "user", "assistant"]);
    expect(rows[0].messages.map((m) => m.id)).toEqual(["a1", "tool"]);
    expect(rows[2].key).toBe("t:s1");
  });
  it("merges the pending input with committed text without changing its key", () => {
    const persistedAt = "2026-11-27T06:37:14.385Z";
    const receipt = {
      turn_id: "t",
      client_message_id: "c-s1",
      user_message_id: "s1",
      content: [
        { type: "text", text: "s1" },
        { type: "file", file_url: "/media/s1.txt", file_name: "s1.txt" },
      ],
      append_seq: 1,
      revision: 1,
      status: "accepted",
      created_at: Date.parse(persistedAt) / 1000,
    };
    const before = projectTurnTimeline(
      [msg("a", "assistant", 0, "u1")],
      [receipt],
      "t",
    );
    const applying = projectTurnTimeline(
      [msg("a", "assistant", 0, "u1"), msg("s1", "user", 1)],
      [receipt],
      "t",
    );
    expect(applying[1].createdAt).toBe(receipt.created_at);
    const after = projectTurnTimeline(
      [
        msg("a", "assistant", 0, "u1"),
        msg("s1", "user", 1, undefined, persistedAt),
      ],
      [receipt],
      "t",
    );
    expect(before[1].content).toEqual(receipt.content);
    expect(before[1].key).toBe(after[1].key);
    expect(before[1].createdAt).toBe(receipt.created_at);
    expect(after[1].createdAt).toBe(Date.parse(persistedAt) / 1000);
    expect(after.filter((r) => r.kind === "user")).toHaveLength(1);
    expect(after[1].status).toBe("applied");
    const history = projectTurnTimeline(
      after.flatMap((row) => row.messages),
      [],
      "t",
    );
    expect(history[1].createdAt).toBe(receipt.created_at);
  });
});

it("recovers committed text from receipts and preserves same-batch input order", () => {
  const receipts = [1, 2].map((n) => ({
    turn_id: "t",
    client_message_id: `c-s${n}`,
    user_message_id: `s${n}`,
    content: [{ type: "text", text: `fix ${n}` }],
    append_seq: n,
    revision: 2,
    status: "applied",
    created_at: 1_700_000_000 + n,
    message: msg(`s${n}`, "user", n),
  }));
  const output = [
    msg("a1", "assistant", 0, "u1"),
    msg("a2", "assistant", 3, "s2"),
  ];
  const recovered = projectTurnTimeline(output, receipts, "t");
  expect(recovered.map((r) => r.key)).toEqual(["t:u1", "c-s1", "c-s2", "t:s2"]);
  expect(
    recovered.filter((r) => r.kind === "user").map((r) => r.createdAt),
  ).toEqual(receipts.map((r) => r.created_at));
  const full = projectTurnTimeline(
    [...output, ...receipts.map((r) => r.message)],
    receipts,
    "t",
  );
  expect(full.map((r) => r.key)).toEqual(recovered.map((r) => r.key));
  expect(
    recovered.filter((r) => r.kind === "user").map((r) => r.status),
  ).toEqual(["applied", "applied"]);
});

it.each([
  ["marked", { display_only: true }],
  // Stored before assistant rows had the mark.
  ["legacy", { qwenpaw_voice: { interrupted: false } }],
  ["both", { display_only: true, qwenpaw_voice: { interrupted: true } }],
])("keeps a display-only row apart from the answers (%s)", (_name, mark) => {
  const spoken = msg("live", "assistant", 1);
  Object.assign(spoken.metadata, mark);
  const heard = msg("said", "user", 3);
  Object.assign(heard.metadata, {
    display_only: true,
    client_message_id: undefined,
  });
  const output = [
    msg("a1", "assistant", 0, "u1"),
    spoken,
    msg("a2", "assistant", 2, "u1"),
    heard,
  ];
  // Nothing answers the last words, so no answer is announced below them.
  expect(projectTurnTimeline(output, [], "t").map((r) => r.key)).toEqual([
    "t:u1",
    "display:live",
    "t:u1:a2",
    "said",
  ]);
  const rows = projectTurnTimeline(
    [...output, msg("a3", "assistant", 4, "u1")],
    [],
    "t",
  );
  expect(rows.map((r) => r.messages.map((m) => m.id))).toEqual([
    ["a1"],
    ["live"],
    ["a2"],
    ["said"],
    ["a3"],
  ]);
  expect(rows.map((r) => Boolean(r.displayOnly))).toEqual([
    false,
    true,
    false,
    true,
    false,
  ]);
  expect(new Set(rows.map((r) => r.key)).size).toBe(rows.length);
});

it("keeps an unbound segment anchored while its input body is still missing", () => {
  const output = [
    msg("a1", "assistant", 0, "u1"),
    msg("a2", "assistant", 2, "s1"),
  ];
  const gap = projectTurnTimeline(output, [], "t");
  expect(gap.map((r) => r.kind)).toEqual(["assistant", "user", "assistant"]);
  expect(gap[1].status).toBe("syncing");
  const restored = projectTurnTimeline(
    [...output, msg("s1", "user", 1)],
    [],
    "t",
  );
  expect(restored[2].key).toBe(gap[2].key);
  expect(restored.filter((r) => r.kind === "user")).toHaveLength(1);
});

// Speech has a row as soon as it is heard. Typed input gets one when applied.
it("shows what became of speech from its receipt, in its own row", () => {
  const receipt = (id: string, status: string, reason?: string) => ({
    turn_id: "t",
    client_message_id: `c-${id}`,
    user_message_id: id,
    content: [{ type: "text", text: id }],
    append_seq: 1,
    revision: 2,
    status,
    reason,
  });
  const said = (id: string, ordinal: number) => {
    const heard = msg(id, "user", ordinal);
    Object.assign(heard.metadata, { display_only: true });
    return heard;
  };
  const answer = msg("a", "assistant", 0, "u1");
  const users = (
    messages: ReturnType<typeof msg>[],
    receipts: ReturnType<typeof receipt>[],
  ) =>
    projectTurnTimeline(messages, receipts, "t")
      .filter((row) => row.kind === "user")
      .map((row) => [row.messageId, row.status, row.reason]);
  const failed = receipt("lost", "failed", "cancelled");
  const output = [answer, said("lost", 1), said("waits", 2), said("heard", 3)];
  // One page with the rows and the receipts, and the same turn in two pages.
  expect(users(output, [failed, receipt("waits", "accepted")])).toEqual([
    ["lost", "failed", "cancelled"],
    ["waits", "accepted", undefined],
    ["heard", "applied", undefined],
  ]);
  expect(users(output.slice(0, 2), [failed])).toEqual([
    ["lost", "failed", "cancelled"],
  ]);
  expect(users(output.slice(2), [])).toEqual([
    ["waits", "applied", undefined],
    ["heard", "applied", undefined],
  ]);
  // A typed input has no row unless it was applied, whatever a receipt says.
  expect(
    users(
      [answer, msg("s1", "user", 1)],
      [receipt("s1", "accepted"), receipt("s2", "failed", "cancelled")],
    ),
  ).toEqual([
    ["s1", "applied", undefined],
    ["s2", "failed", "cancelled"],
  ]);
});
