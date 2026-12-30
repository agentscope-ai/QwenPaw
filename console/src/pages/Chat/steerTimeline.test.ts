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
      "t",
    );
    expect(rows.map((r) => r.kind)).toEqual(["assistant", "user", "assistant"]);
    expect(rows[0].messages.map((m) => m.id)).toEqual(["a1", "tool"]);
    expect(rows[2].key).toBe("t:s1");
  });
  it("keeps authored messages in order when their response arrives late", () => {
    const timestamp = "2026-11-27T06:37:14.385Z";
    const early = [
      msg("a1", "assistant", 0, "u1"),
      msg("s1", "user", 1, undefined, timestamp),
      msg("s2", "user", 2),
    ];
    const rows = projectTurnTimeline(early, "t");
    expect(rows.map((r) => r.key)).toEqual(["t:u1", "c-s1", "c-s2", "t:s2"]);
    expect(rows[1].createdAt).toBe(Date.parse(timestamp) / 1000);
    expect(rows[3].messages).toEqual([]);
    const full = projectTurnTimeline(
      [...early, msg("a2", "assistant", 3, "s2")],
      "t",
    );
    expect(full.map((r) => r.key)).toEqual(rows.map((r) => r.key));
    expect(full[3].messages[0].id).toBe("a2");
  });
});
