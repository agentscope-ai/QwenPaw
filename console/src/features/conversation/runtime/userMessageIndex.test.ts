import { expect, it, vi } from "vitest";
import type { ChatUserMessagePage } from "../../../api/types/chat";
import { createUserMessageIndex } from "./userMessageIndex";

const scope = { agentId: "owner", chatId: "canonical" };
const page = (ids: string[], before?: string): ChatUserMessagePage => ({
  items: ids.map((id) => ({
    message_id: id,
    preview: "same preview",
    created_at: "",
    anchor: `anchor-${id}`,
  })),
  has_more: Boolean(before),
  next_before: before,
  snapshot: "snapshot",
  total: 10,
});
it("retains verified older pages across a same-snapshot reopen only", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockResolvedValueOnce(page(["a"]))
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockResolvedValueOnce({ ...page(["b"], "older"), snapshot: "changed" });
  const index = createUserMessageIndex(scope, { readPage });
  await index.refresh();
  await index.loadOlder();
  await index.refresh();
  expect(index.getSnapshot().page?.items.map((i) => i.message_id)).toEqual([
    "a",
    "b",
  ]);
  expect(index.getSnapshot().page?.has_more).toBe(false);
  await index.refresh();
  expect(index.getSnapshot().page?.items.map((i) => i.message_id)).toEqual([
    "b",
  ]);
  index.dispose();
});

function deferred() {
  let resolve!: (page: ChatUserMessagePage) => void;
  const promise = new Promise<ChatUserMessagePage>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

it("loads only on demand, freezes canonical scope, and merges overlapping IDs without merging equal previews", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b", "c"], "older"))
    .mockResolvedValueOnce(page(["a", "b"]));
  const mutable = { ...scope };
  const index = createUserMessageIndex(mutable, { readPage });
  mutable.agentId = "other";
  expect(readPage).not.toHaveBeenCalled();
  await index.refresh();
  await index.loadOlder();
  expect(readPage.mock.calls.map((call) => [call[0], call[2]])).toEqual([
    [scope, undefined],
    [scope, "older"],
  ]);
  expect(
    index.getSnapshot().page?.items.map((item) => item.message_id),
  ).toEqual(["a", "b", "c"]);
  expect(index.getSnapshot().page?.total).toBe(10);
  index.dispose();
});

it("keeps readable entries and cursor through failure and snapshot mismatch, then retries", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ ...page(["changed"]), snapshot: "different" })
    .mockResolvedValueOnce(page(["a"]));
  const index = createUserMessageIndex(scope, { readPage });
  await index.refresh();
  const previous = index.getSnapshot().page;
  for (let i = 0; i < 2; i++) {
    await index.loadOlder();
    expect(index.getSnapshot().page).toBe(previous);
    expect(index.getSnapshot().error).toBeInstanceOf(Error);
  }
  await index.loadOlder();
  expect(readPage.mock.calls.slice(1).map((call) => call[2])).toEqual([
    "older",
    "older",
    "older",
  ]);
  expect(index.getSnapshot().error).toBeUndefined();
  expect(
    index.getSnapshot().page?.items.map((item) => item.message_id),
  ).toEqual(["a", "b"]);
  index.dispose();
});

it("ignores superseded requests and disposal, and does not duplicate in-flight pagination", async () => {
  const older = deferred();
  const latest = deferred();
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockReturnValueOnce(older.promise)
    .mockReturnValueOnce(latest.promise);
  const index = createUserMessageIndex(scope, { readPage });
  await index.refresh();
  const pending = index.loadOlder();
  await index.loadOlder();
  expect(readPage).toHaveBeenCalledTimes(2);
  const refresh = index.refresh();
  expect(readPage.mock.calls[1][1].aborted).toBe(true);
  older.resolve(page(["stale"]));
  await pending;
  expect(index.getSnapshot().page?.items[0].message_id).toBe("b");
  const listener = vi.fn();
  index.subscribe(listener);
  index.dispose();
  expect(readPage.mock.calls[2][1].aborted).toBe(true);
  latest.resolve(page(["late"]));
  await refresh;
  expect(listener).not.toHaveBeenCalled();
});

it("stops repeated cursors and replaces the directory on refresh", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "same"))
    .mockResolvedValueOnce(page(["a"], "same"))
    .mockResolvedValueOnce({ ...page(["fresh"]), total: undefined });
  const index = createUserMessageIndex(scope, { readPage });
  await index.refresh();
  await index.loadOlder();
  await index.loadOlder();
  expect(readPage).toHaveBeenCalledTimes(2);
  expect(index.getSnapshot().page?.has_more).toBe(false);
  await index.refresh();
  expect(
    index.getSnapshot().page?.items.map((item) => item.message_id),
  ).toEqual(["fresh"]);
  expect(index.getSnapshot().page?.total).toBeUndefined();
  index.dispose();
});

it("keeps the verified directory on a cycle across multiple pages and resets cursor history on a fresh read", async () => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["c"], "p1"))
    .mockResolvedValueOnce(page(["b"], "p2"))
    .mockResolvedValueOnce(page(["wrong"], "p1"))
    .mockResolvedValueOnce(page(["c"], "p1"))
    .mockResolvedValueOnce(page(["b"], "p2"))
    .mockResolvedValueOnce(page(["a"]));
  const index = createUserMessageIndex(scope, { readPage });
  await index.refresh();
  await index.loadOlder();
  await index.loadOlder();
  expect(index.getSnapshot().page?.items.map((i) => i.message_id)).toEqual([
    "b",
    "c",
  ]);
  expect(index.getSnapshot().error).toBeInstanceOf(Error);
  await index.loadOlder();
  expect(readPage).toHaveBeenCalledTimes(3);
  await index.refresh();
  await index.loadOlder();
  await index.loadOlder();
  expect(index.getSnapshot().page?.items.map((i) => i.message_id)).toEqual([
    "a",
    "b",
    "c",
  ]);
  expect(index.getSnapshot().error).toBeUndefined();
  index.dispose();
});

it.each([
  { snapshot: null },
  { migration_pending: true },
  { has_more: true, next_before: null },
])("refuses an unverified directory continuation %j", async (patch) => {
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page(["b"], "older"))
    .mockResolvedValueOnce({ ...page(["wrong"]), ...patch })
    .mockResolvedValueOnce(page(["a"]));
  const index = createUserMessageIndex(scope, { readPage });
  await index.refresh();
  const previous = index.getSnapshot().page;
  await index.loadOlder();
  expect(index.getSnapshot().page).toBe(previous);
  expect(index.getSnapshot().error).toBeInstanceOf(Error);
  await index.loadOlder();
  expect(index.getSnapshot().page?.items.map((i) => i.message_id)).toEqual([
    "a",
    "b",
  ]);
  index.dispose();
});
