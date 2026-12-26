import { describe, expect, it, vi } from "vitest";
import type { ChatMessagePage, Message } from "../../../api/types/chat";
import { ApiError } from "../../../api/request";
import { createHistoryWindow } from "./historyWindow";
import { isCompleteHistoryMessage } from "../domain/historyFragments";
import { readHistoryRecords, mergeHistoryRecords } from "../domain/history";

const scope = { agentId: "agent", chatId: "chat" };
const page = (messages: Message[], next?: string): ChatMessagePage => ({
  messages,
  has_more: Boolean(next),
  next_before: next,
  snapshot: "opaque",
});
const message = (id: string, text = id): Message => ({
  id,
  role: "assistant",
  content: [{ type: "text", text }],
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

describe("independent history window", () => {
  it("cancels a navigation back to latest without replacing the old reading window", async () => {
    const late = deferred<ChatMessagePage>();
    const readPage = vi
      .fn()
      .mockResolvedValueOnce(
        page([{ id: "old", role: "user", content: "old" }]),
      )
      .mockReturnValueOnce(late.promise)
      .mockResolvedValueOnce(page([message("latest")]));
    const window = createHistoryWindow(scope, { readPage });
    await window.seek({
      message_id: "old",
      anchor: "old-anchor",
      preview: "",
      created_at: "",
    });
    const previous = window.getSnapshot().records;
    const pending = window.returnToLatest();
    expect(window.isNavigating()).toBe(true);
    window.cancelNavigation();
    late.resolve(page([message("late")]));
    expect(await pending).toBe(false);
    expect(readPage.mock.calls[1][1].aborted).toBe(true);
    expect(window.getSnapshot().records).toBe(previous);
    expect(window.getSnapshot().hasNewer).toBe(true);
    expect(await window.returnToLatest()).toBe(true);
    expect(window.getSnapshot().hasNewer).toBe(false);
    expect(window.getSnapshot().records[0].message.id).toBe("latest");
    window.dispose();
  });

  it("seeks by server identity through bounded fragments until the user prefix is readable", async () => {
    const readPage = vi.fn(async (_scope, _signal, before?: string) => {
      const offset = Number(before);
      return page(
        [
          {
            id: "target",
            role: "user",
            content: [{ type: "text", text: String(offset) }],
            metadata: {
              qwenpaw_history_fragment: {
                content_start: 0,
                content_end: 1,
                content_total: 1,
                text_content_index: 0,
                text_start: offset,
                text_end: offset + 1,
                text_total: 5,
              },
            },
          },
        ],
        offset > 0 ? String(offset - 1) : undefined,
      );
    });
    const window = createHistoryWindow(scope, { readPage });
    const key = await window.seek({
      message_id: "target",
      anchor: "4",
      preview: "not used",
      created_at: "",
    });
    expect(key).toBe(window.getSnapshot().records[0].key);
    expect(readPage.mock.calls.map((call) => call[2])).toEqual([
      "4",
      "3",
      "2",
      "1",
      "0",
    ]);
    expect(window.getSnapshot().records[0].message.content).toEqual([
      { type: "text", text: "012" },
    ]);
    expect(window.getSnapshot().hasNewer).toBe(true);
    window.dispose();
  });

  it("cancels old navigation, keeps the readable window and ignores late pages", async () => {
    const late = deferred<ChatMessagePage>();
    const readPage = vi
      .fn()
      .mockResolvedValueOnce(page([message("readable")]))
      .mockReturnValueOnce(late.promise)
      .mockResolvedValueOnce(
        page([{ id: "new", role: "user", content: "new" }]),
      );
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    const old = window.seek({
      message_id: "old",
      anchor: "old-anchor",
      preview: "same",
      created_at: "",
    });
    window.cancelNavigation();
    expect(window.getSnapshot().phase).toBe("ready");
    expect(window.getSnapshot().records[0].message.id).toBe("readable");
    expect(readPage.mock.calls[1][1].aborted).toBe(true);
    const key = await window.seek({
      message_id: "new",
      anchor: "new-anchor",
      preview: "same",
      created_at: "",
    });
    late.resolve(page([{ id: "old", role: "user", content: "same" }]));
    expect(await old).toBeUndefined();
    expect(window.getSnapshot().records[0].key).toBe(key);
    expect(window.getSnapshot().canLoadNewer).toBe(false);
    expect(window.getSnapshot().hasNewer).toBe(true);
    window.dispose();
  });

  it("does not loop a repeated seek cursor or select identical text with a different identity", async () => {
    const readPage = vi
      .fn()
      .mockResolvedValue(
        page([{ id: "wrong", role: "user", content: "same" }], "cursor"),
      );
    const window = createHistoryWindow(scope, { readPage });
    expect(
      await window.seek({
        message_id: "target",
        anchor: "cursor",
        preview: "same",
        created_at: "",
      }),
    ).toBeUndefined();
    expect(readPage).toHaveBeenCalledTimes(1);
    window.dispose();
  });

  it("bounds message bodies while re-reading newer pages through confirmed cursors", async () => {
    const readPage = vi.fn(async (_scope, _signal, before?: string) => {
      const index = Number(before ?? 0);
      return {
        ...page(
          [message(String(index))],
          index < 8 ? String(index + 1) : undefined,
        ),
        turn_fork_capabilities: { [String(index)]: index % 2 === 0 },
      };
    });
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    for (let i = 1; i <= 8; i++) {
      await window.loadOlder();
      expect(window.getSnapshot().records.length).toBeLessThanOrEqual(3);
    }
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "8",
      "7",
      "6",
    ]);
    expect(window.getSnapshot().forkCapabilities).toEqual({
      "6": true,
      "7": false,
      "8": true,
    });
    expect(window.getSnapshot().hasNewer).toBe(true);
    for (let i = 0; i < 6; i++) await window.loadNewer();
    expect(readPage.mock.calls.slice(9).map((call) => call[2])).toEqual([
      "5",
      "4",
      "3",
      "2",
      "1",
      undefined,
    ]);
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "2",
      "1",
      "0",
    ]);
    expect(window.getSnapshot().forkCapabilities).toEqual({
      "0": true,
      "1": false,
      "2": true,
    });
    expect(window.getSnapshot().hasNewer).toBe(false);
    await window.loadOlder();
    expect(readPage.mock.calls[readPage.mock.calls.length - 1][2]).toBe("3");
    readPage.mockResolvedValueOnce({
      ...page([message("0")]),
      turn_fork_capabilities: { "0": false },
    });
    await window.refresh();
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "0",
    ]);
    expect(window.getSnapshot().forkCapabilities).toEqual({ "0": false });
    expect(window.getSnapshot().hasNewer).toBe(false);
  });

  it("keeps the window and retries a temporary newer failure, allowing latest refresh to supersede the retry", async () => {
    const readPage = vi.fn(async (_scope, _signal, before?: string) =>
      page([message(before ?? "latest")], String(Number(before ?? 0) + 1)),
    );
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    for (let i = 0; i < 3; i++) await window.loadOlder();
    const previous = window.getSnapshot().records;
    readPage.mockRejectedValueOnce(new ApiError(503, "unavailable"));
    await window.loadNewer();
    expect(window.getSnapshot().phase).toBe("error");
    expect(window.getSnapshot().records).toBe(previous);
    expect(window.getSnapshot().hasNewer).toBe(true);
    expect(window.getSnapshot().canLoadNewer).toBe(true);
    const late = deferred<ChatMessagePage>();
    readPage.mockReturnValueOnce(late.promise);
    const loading = window.loadNewer();
    const signal = readPage.mock.calls[
      readPage.mock.calls.length - 1
    ][1] as AbortSignal;
    await window.refresh();
    late.resolve(page([message("stale")]));
    await loading;
    expect(signal.aborted).toBe(true);
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "latest",
    ]);
    expect(window.getSnapshot().hasNewer).toBe(false);
  });

  it("captures the scope and ignores a previous refresh arriving late", async () => {
    const first = deferred<ChatMessagePage>();
    const readPage = vi
      .fn()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce(page([message("new")]));
    const mutable = { ...scope };
    const window = createHistoryWindow(mutable, { readPage });
    mutable.chatId = "elsewhere";
    const stale = window.refresh();
    const signal = readPage.mock.calls[0][1] as AbortSignal;
    await window.refresh();
    first.resolve(page([message("old")]));
    await stale;
    expect(signal.aborted).toBe(true);
    expect(readPage.mock.calls[0][0]).toEqual(scope);
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "new",
    ]);
  });

  it("preserves the loaded window on a failed older-page request and retries its cursor", async () => {
    const readPage = vi
      .fn()
      .mockResolvedValueOnce(page([message("new")], "cursor"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(page([message("old")]));
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    await window.loadOlder();
    expect(window.getSnapshot().phase).toBe("error");
    expect(window.getSnapshot().records).toHaveLength(1);
    await window.loadOlder();
    expect(readPage.mock.calls.slice(1).map((call) => call[2])).toEqual([
      "cursor",
      "cursor",
    ]);
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "old",
      "new",
    ]);
  });

  it("keeps history readable through a pending and failed refresh, then replaces stale pages on retry", async () => {
    const pending = deferred<ChatMessagePage>();
    const readPage = vi
      .fn()
      .mockResolvedValueOnce(page([message("new")], "cursor"))
      .mockResolvedValueOnce(page([message("old")]))
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce(page([message("latest")]));
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    await window.loadOlder();
    const readable = window.getSnapshot();
    expect(readable.records.map((record) => record.message.id)).toEqual([
      "old",
      "new",
    ]);
    const refreshing = window.refresh();
    expect(window.getSnapshot().phase).toBe("loading");
    expect(window.getSnapshot().records).toBe(readable.records);
    const offline = new Error("offline");
    pending.reject(offline);
    await refreshing;
    expect(window.getSnapshot().phase).toBe("error");
    expect(window.getSnapshot().error).toBe(offline);
    expect(window.getSnapshot().records).toBe(readable.records);
    expect(window.getSnapshot().page).toBe(readable.page);
    await window.refresh();
    expect(window.getSnapshot().phase).toBe("ready");
    expect(window.getSnapshot().error).toBeUndefined();
    expect(readPage.mock.calls.slice(2).map((call) => call[2])).toEqual([
      undefined,
      undefined,
    ]);
    expect(window.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "latest",
    ]);
  });

  it("refuses to join pages from different snapshots", async () => {
    const readPage = vi
      .fn()
      .mockResolvedValueOnce(page([message("new")], "cursor"))
      .mockResolvedValueOnce({
        ...page([message("old")]),
        snapshot: "different",
      });
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    await window.loadOlder();
    expect(window.getSnapshot().phase).toBe("error");
    expect(
      window.getSnapshot().records.map((record) => record.message.id),
    ).toEqual(["new"]);
    expect(window.getSnapshot().page?.next_before).toBe("cursor");
  });

  it("aborts on disposal and never publishes a late response", async () => {
    const result = deferred<ChatMessagePage>();
    const readPage = vi.fn(() => result.promise);
    const window = createHistoryWindow(scope, { readPage });
    const listener = vi.fn();
    window.subscribe(listener);
    const loading = window.refresh();
    window.dispose();
    listener.mockClear();
    result.resolve(page([message("late")]));
    await loading;
    expect(listener).not.toHaveBeenCalled();
    expect(window.getSnapshot().records).toEqual([]);
  });
});

describe("history identity and fragments", () => {
  it("rebuilds fragments from retained pages instead of keeping evicted text in a merged record", async () => {
    const readPage = vi.fn(async (_scope, _signal, before?: string) => {
      const index = Number(before ?? 3);
      return page(
        [
          {
            ...message("fragment", String(index)),
            metadata: {
              qwenpaw_history_fragment: {
                content_start: 0,
                content_end: 1,
                content_total: 1,
                text_content_index: 0,
                text_start: index,
                text_end: index + 1,
                text_total: 4,
              },
            },
          },
        ],
        index > 0 ? String(index - 1) : undefined,
      );
    });
    const window = createHistoryWindow(scope, { readPage });
    await window.refresh();
    for (let i = 0; i < 3; i++) await window.loadOlder();
    expect(window.getSnapshot().records).toHaveLength(1);
    expect(window.getSnapshot().records[0].message.content).toEqual([
      { type: "text", text: "012" },
    ]);
    await window.loadNewer();
    expect(window.getSnapshot().records[0].message.content).toEqual([
      { type: "text", text: "123" },
    ]);
  });

  it("never conflates equal text or identities in different chat scopes", () => {
    const raw = { role: "assistant", content: "same" };
    const a = readHistoryRecords(scope, [raw], "one");
    const b = readHistoryRecords(scope, [raw], "two");
    expect(mergeHistoryRecords(a, b)).toEqual([...a, ...b]);
    const unique = readHistoryRecords(
      scope,
      [message("first"), message("second")],
      "unique",
    );
    const before = structuredClone([...a, ...unique, ...b]);
    expect(mergeHistoryRecords([...a, unique[0]], [unique[1], ...b])).toEqual(
      before,
    );
    expect([...a, ...unique, ...b]).toEqual(before);
    const other = readHistoryRecords(
      { ...scope, chatId: "other" },
      [message("id")],
      "one",
    );
    expect(other[0].key).not.toBe(
      readHistoryRecords(scope, [message("id")], "one")[0].key,
    );
    expect(
      mergeHistoryRecords(
        other,
        readHistoryRecords(scope, [message("id")], "one"),
      ),
    ).toHaveLength(2);
  });

  it("reassembles adjacent slices without mutating server envelopes", () => {
    const fragment = (start: number, end: number, text: string): Message => ({
      ...message("fragment", text),
      metadata: {
        qwenpaw_history_fragment: {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          text_content_index: 0,
          text_start: start,
          text_end: end,
          text_total: 11,
        },
      },
    });
    const older = fragment(0, 6, "hello ");
    const newer = fragment(6, 11, "world");
    const result = mergeHistoryRecords(
      readHistoryRecords(scope, [older], "one"),
      readHistoryRecords(scope, [newer], "two"),
    );
    expect(result).toHaveLength(1);
    expect(result[0].message.content).toEqual([
      { type: "text", text: "hello world" },
    ]);
    expect(result[0].key).toBe(
      readHistoryRecords(scope, [newer], "two")[0].key,
    );
    expect(older.content).toEqual([{ type: "text", text: "hello " }]);
  });

  it("retains separated pieces until the missing middle arrives", () => {
    const fragment = (start: number): Message => ({
      ...message("fragment", String(start)),
      metadata: {
        qwenpaw_history_fragment: {
          content_start: start,
          content_end: start + 1,
          content_total: 3,
        },
      },
    });
    const pieces = readHistoryRecords(scope, [fragment(0), fragment(2)], "one");
    const result = mergeHistoryRecords(
      pieces,
      readHistoryRecords(scope, [fragment(1)], "two"),
    );
    expect(result).toHaveLength(1);
    expect(result[0].message.content).toEqual(
      [0, 1, 2].map((i) => ({ type: "text", text: String(i) })),
    );
  });

  it.each(["text", "serialized"])(
    "keeps a partial %s block separate from its adjacent block until its prefix arrives",
    (kind) => {
      const serialized = JSON.stringify({ type: "text", text: "hello world" });
      const total = kind === "text" ? 11 : serialized.length;
      const part = (start: number, end: number, text: string): Message => ({
        ...message("fragment", text),
        ...(kind === "serialized" ? { content: [] } : {}),
        metadata: {
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 2,
            ...(kind === "text"
              ? {
                  text_content_index: 0,
                  text_start: start,
                  text_end: end,
                  text_total: total,
                }
              : {
                  serialized_start: start,
                  serialized_end: end,
                  serialized_total: total,
                  serialized_fragment: serialized.slice(start, end),
                }),
          },
        },
      });
      const last = {
        ...message("fragment", "next block"),
        metadata: {
          qwenpaw_history_fragment: {
            content_start: 1,
            content_end: 2,
            content_total: 2,
          },
        },
      };
      const incomplete = mergeHistoryRecords(
        readHistoryRecords(scope, [part(6, total, "world")], "older"),
        readHistoryRecords(scope, [last], "latest"),
      );
      expect(incomplete).toHaveLength(2);
      expect(
        incomplete.some((item) => isCompleteHistoryMessage(item.message)),
      ).toBe(false);
      const complete = mergeHistoryRecords(
        readHistoryRecords(scope, [part(0, 6, "hello ")], "prefix"),
        incomplete,
      );
      expect(complete).toHaveLength(1);
      expect(isCompleteHistoryMessage(complete[0].message)).toBe(true);
      expect(complete[0].message.content).toEqual([
        { type: "text", text: "hello world" },
        { type: "text", text: "next block" },
      ]);
    },
  );

  it("does not duplicate a slice already covered by a complete fragment", () => {
    const complete = {
      ...message("id"),
      content: [{ type: "text", text: "whole" }],
      metadata: {
        qwenpaw_history_fragment: {
          content_start: 0,
          content_end: 1,
          content_total: 1,
        },
      },
    };
    const part = {
      ...complete,
      content: [{ type: "text", text: "ole" }],
      metadata: {
        qwenpaw_history_fragment: {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          text_content_index: 0,
          text_start: 2,
          text_end: 5,
          text_total: 5,
        },
      },
    };
    const result = mergeHistoryRecords(
      readHistoryRecords(scope, [complete], "one"),
      readHistoryRecords(scope, [part], "two"),
    );
    expect(result).toHaveLength(1);
    expect(result[0].message.content).toEqual(complete.content);
    const replay = mergeHistoryRecords(
      result,
      readHistoryRecords(scope, [complete], "three"),
    );
    expect(replay).toHaveLength(1);
    expect(replay[0].message.content).toEqual(complete.content);
  });
});

it("continues past a different server message with the same receipt when seeking an anchor", async () => {
  const user = (id: string) => ({
    id,
    role: "user",
    content: "same",
    metadata: { qwenpaw_client_message_id: "shared" },
  });
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page([user("other")], "older"))
    .mockResolvedValueOnce(page([user("target")]));
  const window = createHistoryWindow(scope, { readPage });
  const key = await window.seek({
    message_id: "target",
    client_message_id: "shared",
    anchor: "start",
    preview: "same",
    created_at: "",
  });
  expect(readPage).toHaveBeenCalledTimes(2);
  expect(key).toBe(
    window.getSnapshot().records.find((r) => r.message.id === "target")?.key,
  );
  window.dispose();
});

it.each([
  ["lost snapshot", { snapshot: null }],
  ["legacy fallback", { migration_pending: true }],
  ["missing cursor", { has_more: true, next_before: null }],
  ["same cursor", { has_more: true, next_before: "5" }],
  ["retained cursor", { has_more: true, next_before: "2" }],
  ["evicted cursor", { has_more: true, next_before: "1" }],
] as const)(
  "keeps the current pages and retries the same request on an invalid older page (%s)",
  async (_reason, patch) => {
    const readPage = vi.fn(
      async (_scope: unknown, _signal: AbortSignal, before?: string) =>
        page([message(before ?? "0")], String(Number(before ?? 0) + 1)),
    );
    const reader = createHistoryWindow(scope, { readPage });
    await reader.refresh();
    for (let i = 0; i < 4; i++) await reader.loadOlder();
    const previous = reader.getSnapshot();
    readPage.mockResolvedValueOnce({
      ...page([message("unverified")]),
      ...patch,
    });
    await reader.loadOlder();
    expect(reader.getSnapshot().phase).toBe("error");
    expect(reader.getSnapshot().records).toBe(previous.records);
    expect(reader.getSnapshot().page).toBe(previous.page);
    await reader.loadOlder();
    expect(readPage.mock.calls.slice(-2).map((call) => call[2])).toEqual([
      "5",
      "5",
    ]);
    expect(reader.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "5",
      "4",
      "3",
    ]);
    await reader.loadNewer();
    expect(reader.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "4",
      "3",
      "2",
    ]);
    reader.dispose();
  },
);

it.each([
  { messages: [message("legacy")], has_more: false, migration_pending: true },
  page([message("gap")], "unrelated"),
])(
  "rejects an unverified newer page and permits a standalone legacy refresh (%j)",
  async (unverified) => {
    const readPage = vi.fn(
      async (_scope: unknown, _signal: AbortSignal, before?: string) =>
        page([message(before ?? "0")], String(Number(before ?? 0) + 1)),
    );
    const reader = createHistoryWindow(scope, { readPage });
    await reader.refresh();
    for (let i = 0; i < 4; i++) await reader.loadOlder();
    const previous = reader.getSnapshot();
    const legacy = {
      messages: [message("legacy")],
      has_more: false,
      migration_pending: true,
    };
    readPage.mockResolvedValueOnce(unverified);
    await reader.loadNewer();
    expect(reader.getSnapshot().phase).toBe("error");
    expect(reader.getSnapshot().records).toBe(previous.records);
    expect(reader.getSnapshot().newerNeedsRelocate).toBe(true);
    const calls = readPage.mock.calls.length;
    await reader.loadNewer();
    expect(readPage).toHaveBeenCalledTimes(calls);
    readPage.mockResolvedValueOnce(legacy);
    await reader.refresh();
    expect(reader.getSnapshot().phase).toBe("ready");
    expect(reader.getSnapshot().records.map((r) => r.message.id)).toEqual([
      "legacy",
    ]);
    reader.dispose();
  },
);

it("replays evicted anchor pages with their original block budget", async () => {
  const target = page([{ id: "u", role: "user", content: "q" }], "a");
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(target)
    .mockResolvedValueOnce(page([message("a")], "b"))
    .mockResolvedValueOnce(page([message("b")], "c"))
    .mockResolvedValueOnce(page([message("c")]))
    .mockResolvedValueOnce(target);
  const history = createHistoryWindow(scope, { readPage });
  await history.seek({
    message_id: "u",
    anchor: "target",
    preview: "",
    created_at: "",
  });
  for (let i = 0; i < 3; i++) await history.loadOlder();
  await history.loadNewer();
  expect(readPage.mock.calls.map((args) => args.slice(2))).toEqual([
    ["target", true],
    ["a"],
    ["b"],
    ["c"],
    ["target", true],
  ]);
  expect(history.getSnapshot().phase).toBe("ready");
  history.dispose();
});

it("publishes a nearby seek once and retains the loaded tail", async () => {
  const user = (id: string) => ({ id, role: "user", content: id });
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page([user("latest")], "previous"))
    .mockResolvedValueOnce(page([message("tool")], "prefix"))
    .mockResolvedValueOnce(page([user("first")]));
  const history = createHistoryWindow(scope, { readPage });
  await history.refresh();
  const seen: unknown[][] = [];
  history.subscribe(() => {
    seen.push(history.getSnapshot().records.map((r) => r.message.id));
  });
  await history.seek(
    { message_id: "first", anchor: "anchor", preview: "", created_at: "" },
    true,
  );
  expect(seen).toEqual([["latest"], ["first", "tool", "latest"]]);
  expect(readPage.mock.calls.map((args) => args[3])).toEqual([
    undefined,
    true,
    true,
  ]);
  expect(readPage.mock.calls.map((args) => args[2])).toEqual([
    undefined,
    "previous",
    "prefix",
  ]);
  history.dispose();
});

it("keeps later turns visible while scrolling through a split first turn", async () => {
  const part = (turn: number, ordinal: number) => ({
    id: `${turn}-${ordinal}`,
    content: "part",
    role: ordinal ? "assistant" : "user",
    metadata: {
      qwenpaw_transcript_position: {
        turn_id: String(turn),
        turn_seq: turn,
        ordinal,
      },
    },
  });
  const chunks = [
    [part(3, 1), part(4, 0), part(5, 0)],
    [part(2, 1), part(3, 0)],
    [part(1, 4), part(2, 0)],
    ...[3, 2, 1, 0].map((i) => [part(1, i)]),
  ];
  const history = createHistoryWindow(scope, {
    readPage: async (_, __, before) => {
      const i = Number(before ?? 0);
      return page(chunks[i], i + 1 < chunks.length ? String(i + 1) : undefined);
    },
  });
  await history.refresh();
  for (let i = 1; i < chunks.length; i++) await history.loadOlder();
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual(
    chunks
      .reverse()
      .flat()
      .map((m) => m.id),
  );
  expect(history.getSnapshot().hasNewer).toBe(false);
  history.dispose();
});

it("trims the preceding turn again when replaying an evicted split prefix", async () => {
  const prefix = page([message("previous"), message("u"), message("start")]);
  const readPage = vi
    .fn()
    .mockResolvedValueOnce(page([{ id: "u", role: "user", content: "q" }]))
    .mockResolvedValueOnce(prefix)
    .mockResolvedValueOnce(prefix);
  const history = createHistoryWindow(scope, {
    readPage,
    readAfter: vi
      .fn()
      .mockResolvedValueOnce(page([message("end")], "prefix"))
      .mockResolvedValueOnce(page([message("end")], "prefix"))
      .mockResolvedValueOnce(page([message("next")]))
      .mockResolvedValueOnce(page([message("last")])),
  });
  await history.seek({
    message_id: "u",
    anchor: "target",
    created_at: "",
    preview: "",
  });
  for (let i = 0; i < 4; i++) await history.loadNewer();
  await history.loadOlder();
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual([
    "start",
    "end",
    "next",
  ]);
  history.dispose();
});

it("retains adjacent single-turn continuations within the normal page budget", async () => {
  let turn = 1;
  const next = () =>
    page([
      {
        id: String(turn),
        role: "user",
        content: "short",
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: String(turn),
            turn_seq: turn,
            ordinal: 0,
          },
        },
      },
    ]);
  const history = createHistoryWindow(scope, {
    readPage: async () => next(),
    readAfter: async () => {
      turn++;
      return next();
    },
  });
  await history.seek({
    message_id: "1",
    anchor: "first",
    created_at: "",
    preview: "",
  });
  for (let i = 0; i < 7; i++) await history.loadNewer();
  expect(history.getSnapshot().records).toHaveLength(8);
  for (let i = 0; i < 12; i++) await history.loadNewer();
  expect(history.getSnapshot().records).toHaveLength(15);
  history.dispose();
});

it("cancels pending continuation when selecting a loaded row", async () => {
  const late = deferred<ChatMessagePage>();
  const readAfter = vi.fn().mockReturnValue(late.promise);
  const history = createHistoryWindow(scope, {
    readPage: async () => page([{ id: "u", role: "user", content: "q" }]),
    readAfter,
  });
  await history.seek({
    message_id: "u",
    anchor: "target",
    created_at: "",
    preview: "",
  });
  const pending = history.loadNewer();
  history.cancelNavigation(true);
  late.resolve(page([message("stale")]));
  await pending;
  expect(readAfter.mock.calls[0][1].aborted).toBe(true);
  expect(history.getSnapshot().phase).toBe("ready");
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual(["u"]);
  history.dispose();
});

it("continues the located snapshot after a newer snapshot becomes available", async () => {
  const user = { id: "u", role: "user", content: "question" };
  const history = createHistoryWindow(scope, {
    readPage: async (_, __, before) =>
      before
        ? page([user])
        : { ...page([message("live")]), snapshot: "live-snapshot" },
    readAfter: async (...args: unknown[]) => {
      const [, , boundary, snapshot] = args;
      return snapshot === "opaque"
        ? page(boundary === "u" ? [message("adjacent")] : [])
        : { ...page([message("live")]), snapshot: "live-snapshot" };
    },
  });
  await history.seek({
    message_id: "u",
    anchor: "target",
    created_at: "",
    preview: "",
  });
  await history.loadNewer();
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual([
    "u",
    "adjacent",
  ]);
  await history.loadNewer();
  expect(history.getSnapshot().canLoadNewer).toBe(false);
  expect(history.getSnapshot().hasNewer).toBe(true);
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual([
    "u",
    "adjacent",
  ]);
  expect(await history.returnToLatest()).toBe(true);
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual([
    "live",
  ]);
  history.dispose();
});

it("never includes older turns from a before cursor used for a forward fragment", async () => {
  const part = (id: string, turn: number, role = "assistant") => ({
    ...message(id),
    role,
    metadata: {
      qwenpaw_transcript_position: {
        turn_id: String(turn),
        turn_seq: turn,
        ordinal: role === "user" ? 0 : 1,
      },
    },
  });
  const history = createHistoryWindow(scope, {
    readPage: vi
      .fn()
      .mockResolvedValueOnce(page([part("u", 1, "user")]))
      .mockResolvedValueOnce(
        page(
          [part("late-assistant", 1), part("next-user", 2, "user")],
          "older-turn",
        ),
      ),
    readAfter: async () => page([part("next-reply", 2)], "prefix"),
  });
  await history.seek({
    message_id: "u",
    anchor: "target",
    created_at: "",
    preview: "",
  });
  await history.loadNewer();
  await history.loadNewer();
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual([
    "u",
    "next-user",
    "next-reply",
  ]);
});

it("continues past an anchor without losing the target or mixing snapshots", async () => {
  const user = { id: "u", role: "user", content: "question" };
  const readAfter = vi
    .fn()
    .mockResolvedValueOnce({ ...page([message("bad")]), snapshot: "changed" })
    .mockResolvedValueOnce(page([message("next")]));
  const source = {
    readPage: vi.fn().mockResolvedValue(page([user, message("reply")])),
    readAfter,
  };
  const history = createHistoryWindow(scope, source);
  await history.seek({
    message_id: "u",
    anchor: "target",
    created_at: "",
    preview: "",
  });
  expect(history.getSnapshot().canLoadNewer).toBe(true);
  await history.loadNewer();
  expect(history.getSnapshot().phase).toBe("error");
  await history.loadNewer();
  expect(history.getSnapshot().records.map((r) => r.message.id)).toEqual([
    "u",
    "reply",
  ]);
  expect(history.getSnapshot().newerNeedsRelocate).toBe(true);
  expect(readAfter).toHaveBeenCalledTimes(1);
  history.dispose();
});
