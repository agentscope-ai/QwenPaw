import { expect, it } from "vitest";
import { projectNavigationItems } from "./navigation";
import { readHistoryRecords } from "./history";
const scope = { agentId: "A", chatId: "chat" };
const indexItem = (id: string, client?: string) => ({
  message_id: id,
  client_message_id: client,
  anchor: `anchor-${id}`,
  preview: "same",
  created_at: "",
});

it("keeps a server anchor when only a user suffix is loaded instead of treating the suffix as a completed locate", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "id",
        role: "user",
        content: "suffix",
        metadata: {
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 1,
            text_content_index: 0,
            text_start: 100,
            text_end: 106,
            text_total: 106,
          },
        },
      },
    ],
    "partial",
  );
  const items = projectNavigationItems([indexItem("id")], records);
  expect(items).toHaveLength(1);
  expect(items[0].anchor).toBe("anchor-id");
  expect(items[0].rowKey).toBeUndefined();
});

it("joins optimistic and persisted entries only by reliable client identity while retaining the server cursor", () => {
  const records = readHistoryRecords(
    scope,
    [
      {
        role: "user",
        content: "same",
        metadata: {
          qwenpaw_client_message_id: "client",
          metadata: { qwenpaw_client_message_id: "stale" },
        },
      },
    ],
    "local",
  );
  const local = projectNavigationItems([], records);
  expect(local).toHaveLength(1);
  expect(local[0]).toMatchObject({
    rowKey: records[0].key,
    clientMessageId: "client",
  });
  expect(local[0].messageId).toBeUndefined();
  expect(local[0].anchor).toBeUndefined();
  const persisted = indexItem("persisted", "client");
  expect(projectNavigationItems([persisted], records)).toEqual([
    {
      key: "message:persisted",
      messageId: "persisted",
      clientMessageId: "client",
      rowKey: records[0].key,
      anchor: "anchor-persisted",
      preview: "same",
    },
  ]);
  expect(persisted).not.toHaveProperty("rowKey");
});

it("preserves identical text from different users, excludes assistant/steer, and orders a loaded prefix before its indexed neighbour", () => {
  const records = readHistoryRecords(
    scope,
    [
      { id: "older", role: "user", content: "same" },
      { id: "known", role: "user", content: "same" },
      { id: "answer", role: "assistant", content: "same" },
      {
        id: "steer",
        role: "user",
        content: "same",
        metadata: { input_kind: "steer" },
      },
      { id: "newer", role: "user", content: "same" },
    ],
    "page",
  );
  expect(
    projectNavigationItems([indexItem("known")], records).map(
      (item) => item.messageId,
    ),
  ).toEqual(["older", "known", "newer"]);
});

it("keeps distinct stored messages with a shared client receipt anchored to their own rows", () => {
  const records = readHistoryRecords(
    scope,
    ["a", "b"].map((id) => ({
      id,
      role: "user",
      content: "same",
      metadata: { metadata: { qwenpaw_client_message_id: "shared" } },
    })),
    "history",
  );
  const index = ["a", "b"].map((id) => indexItem(id, "shared"));
  for (const entries of [[], index]) {
    expect(
      projectNavigationItems(entries, records).map((item) => item.rowKey),
    ).toEqual(records.map((record) => record.key));
  }
  const local = readHistoryRecords(
    scope,
    [
      {
        role: "user",
        content: "same",
        metadata: { qwenpaw_client_message_id: "shared" },
      },
    ],
    "local",
  );
  expect(
    projectNavigationItems(index, local).map((item) => item.rowKey),
  ).toEqual([undefined, undefined, local[0].key]);
});

it("keeps an unassigned local row separate when the index covers only one of two stored messages", () => {
  const records = readHistoryRecords(
    scope,
    ["a", "b", undefined].map((id) => ({
      id,
      role: "user",
      content: "same",
      metadata: { qwenpaw_client_message_id: "shared" },
    })),
    "latest",
  );
  for (const index of [[], [indexItem("a", "shared")]]) {
    expect(
      projectNavigationItems(index, records).map((item) => item.rowKey),
    ).toEqual(records.map((record) => record.key));
  }
});
