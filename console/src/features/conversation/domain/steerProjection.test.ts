import { expect, it } from "vitest";
import { projectSteerRecords } from "./steerProjection";
import { readHistoryRecords } from "./history";
import type { Message } from "../../../api/types/chat";
import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
const scope = { agentId: "A", chatId: "chat" };
const message = (id: string, ordinal: number, role = "assistant"): Message => ({
  id,
  role,
  content: [{ type: "text", text: "same text" }],
  metadata: {
    qwenpaw_transcript_position: { turn_id: "turn", ordinal },
    ...(role === "user" ? { input_kind: "steer" } : {}),
  },
});
const receipt: SteerReceipt = {
  turn_id: "turn",
  client_message_id: "client",
  user_message_id: "steer",
  append_seq: 1,
  revision: 2,
  status: "applied",
  content: [{ type: "text", text: "same text" }],
  message: {
    id: "steer",
    role: "user",
    content: [{ type: "text", text: "same text" }],
    metadata: {
      input_kind: "steer",
      qwenpaw_transcript_position: { turn_id: "turn", ordinal: 2 },
    },
  },
};
it("places an applied receipt message within its turn and converges when history supplies the same id", () => {
  const records = readHistoryRecords(
    scope,
    [message("before", 1), message("after", 3)],
    "history",
  );
  const projected = projectSteerRecords(scope, records, [receipt]);
  expect(projected.map((record) => record.message.id)).toEqual([
    "before",
    "steer",
    "after",
  ]);
  const replay = projectSteerRecords(scope, projected, [receipt]);
  expect(replay).toHaveLength(3);
  expect(replay[1].key).toBe(projected[1].key);
  expect(records).toHaveLength(2);
});
it("does not deduplicate by text or project unconfirmed receipts into canonical messages", () => {
  const records = readHistoryRecords(
    scope,
    [message("other-user", 1, "user")],
    "history",
  );
  expect(projectSteerRecords(scope, records, [receipt])).toHaveLength(2);
  expect(
    projectSteerRecords(scope, records, [{ ...receipt, status: "accepted" }]),
  ).toHaveLength(1);
});
