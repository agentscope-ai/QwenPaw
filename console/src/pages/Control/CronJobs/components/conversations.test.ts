import { describe, it, expect } from "vitest";
import { conversationOptions, deliveryRoutes } from "./conversations";

const a = { channel: "console", user_id: "a", session_id: "room" };
const b = { ...a, user_id: "b" };
const first = { ...a, id: "uuid-1", name: "WeekLy" };
const second = { ...b, id: "uuid-2", name: "WeekLy" };

describe("dispatch conversation names", () => {
  it("matches all three route components, independent of list order", () => {
    const choices = conversationOptions(
      [b, a],
      [first, second, { ...first, channel: "other", name: "private" }],
      "console",
    );
    expect(choices.map((c) => c.label)).toEqual([
      "WeekLy · uuid-2",
      "WeekLy · uuid-1",
    ]);
    expect(choices[1].item).toEqual(a);
    expect(choices[1].search).toContain("weekly");
    expect(choices[1].search).toContain("uuid-1");
    expect(choices[1].search).toContain("room");
    expect(choices[1].search).not.toContain("private");
    expect(choices[1].value).not.toEqual(choices[0].value);
    expect(conversationOptions([a, b], [first], "other")).toEqual([]);
  });
  it("uses a chat ID for untitled conversations and a session for missing names", () => {
    const choices = conversationOptions(
      [a, b],
      [{ ...first, name: "  " }],
      "console",
    );
    expect(choices.map((c) => c.label)).toEqual(["uuid-1", "room"]);
    expect(
      conversationOptions([a, b], [], "console").map((c) => c.label),
    ).toEqual(["room · a", "room · b"]);
  });
  it("does not bind a route to an arbitrary chat or offer undispatchable chats", () => {
    const list = conversationOptions(
      [a],
      [first, { ...first, name: "Old", id: "previous" }, second],
      "console",
    );
    expect(list).toHaveLength(1);
    expect(list[0].label).toBe("room");
    expect(list[0].search).toContain("previous");
  });
});

describe("archived delivery routes", () => {
  const old = { ...first, archived: true };
  const saved = {
    type: "channel" as const,
    channel: "console",
    target: { user_id: a.user_id, session_id: a.session_id },
  };
  it("excludes archived IDs from new choices and autocomplete, keeping the exact original only for editing", () => {
    const data = [old, second];
    expect(deliveryRoutes([a, b], data)).toEqual({
      active: [second],
      available: [b],
      retained: undefined,
    });
    expect(deliveryRoutes([b], data, saved).retained).toEqual(a);
    expect(
      deliveryRoutes([a, b], data, { ...saved, channel: "other" }).retained,
    ).toBeUndefined();
    expect(deliveryRoutes([a], [old]).available).toEqual([]);
  });
  it("prefers an active chat on a shared route without exposing archived names", () => {
    const current = { ...first, id: "new", name: "Current" };
    const result = deliveryRoutes([a], [old, current], saved);
    expect(result.retained).toBeUndefined();
    expect(
      conversationOptions(result.available, result.active, "console")[0].label,
    ).toBe("Current");
  });
});
