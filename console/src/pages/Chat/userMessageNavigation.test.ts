import { describe, expect, it } from "vitest";
import type { IAgentScopeRuntimeWebUIMessage } from "@agentscope-ai/chat";
import {
  activeUserAtScrollPosition,
  getNavigationUsers,
  mergeNavigationUsers,
  navigationDirectory,
} from "./userMessageNavigation";

const entry = (messageId: string, clientMessageId?: string) => ({
  messageId,
  clientMessageId,
  preview: "same input",
  createdAt: "",
  anchor: "cursor",
});

describe("Chat user directory", () => {
  it("selects the containing turn in both directions and long tails", () => {
    const users = [
      { id: "second", top: 300 },
      { id: "first", top: -100 },
    ];
    expect(activeUserAtScrollPosition(users, 70, false)).toBe("first");
    expect(activeUserAtScrollPosition(users, 324, false)).toBe("second");
    expect(activeUserAtScrollPosition(users, 70, false)).toBe("first");
    expect(activeUserAtScrollPosition([], 70, true)).toBeUndefined();
    expect(
      activeUserAtScrollPosition(
        [
          { id: "first", top: -4000 },
          { id: "last", top: -2000 },
        ],
        70,
        true,
      ),
    ).toBe("last");
  });

  it("merges persisted and optimistic user identities exactly once", () => {
    const persisted = Array.from({ length: 49 }, (_, i) => entry(`user-${i}`));
    expect(mergeNavigationUsers(persisted, persisted.slice(-5))).toEqual(
      persisted,
    );
    const live = entry("client-2");
    expect(mergeNavigationUsers([entry("user-1")], [live])).toHaveLength(2);
    const resolved = [entry("user-1"), entry("server-2", "client-2")];
    expect(mergeNavigationUsers(resolved, [live])).toEqual(resolved);
    expect(
      mergeNavigationUsers(
        [entry("server-1", "client-1")],
        [entry("sdk-1", "client-1"), entry("sdk-2")],
      ),
    ).toHaveLength(2);
  });

  it("merges migrated cards through nested client message identities", () => {
    const visibleUser = (clientMessageId: string) =>
      getNavigationUsers([
        {
          id: "original-1",
          role: "user",
          cards: [
            {
              code: "AgentScopeRuntimeRequestCard",
              data: {
                created_at: 1700000000,
                input: [
                  {
                    metadata: {
                      metadata: {
                        qwenpaw_client_message_id: clientMessageId,
                      },
                    },
                    content: [{ text: "same input" }],
                  },
                ],
              },
            },
          ],
        } as IAgentScopeRuntimeWebUIMessage,
      ]);
    const persisted = [entry("server-1", "client-1")];
    const migrated = visibleUser("client-1");

    expect(migrated[0].clientMessageId).toBe("client-1");
    expect(mergeNavigationUsers(persisted, migrated)).toEqual(persisted);
    expect(
      mergeNavigationUsers(persisted, visibleUser("client-2")),
    ).toHaveLength(2);
  });

  it("ignores assistant streaming updates and bounds previews", () => {
    const user = {
      id: "user-1",
      role: "user",
      cards: [
        {
          code: "AgentScopeRuntimeRequestCard",
          data: {
            created_at: 1700000000,
            input: [
              {
                metadata: { qwenpaw_client_message_id: "client-1" },
                content: [{ text: "a".repeat(1000) }],
              },
            ],
          },
        },
      ],
    } as IAgentScopeRuntimeWebUIMessage;
    const users = getNavigationUsers([user]);
    expect(users[0].preview).toHaveLength(160);
    expect(users[0].clientMessageId).toBe("client-1");
    expect(
      getNavigationUsers([
        user,
        { id: "assistant", role: "assistant", cards: [] },
      ]),
    ).toEqual(users);
  });
});

it("uses the bubble projection for an unindexed follow-up", () => {
  const followUp = {
    id: "client",
    role: "user",
    content: [{ type: "text", text: "correction" }],
    metadata: {
      input_kind: "steer",
      client_message_id: "client",
      timestamp: 1700000000,
    },
  };
  const messages = [
    {
      id: "response",
      role: "assistant",
      cards: [
        {
          code: "AgentScopeRuntimeResponseCard",
          data: { metadata: { turn_id: "turn" }, output: [followUp] },
        },
      ],
    },
  ] as IAgentScopeRuntimeWebUIMessage[];
  const pending = getNavigationUsers(messages);
  expect(pending[0].messageId).toBe("client");
  followUp.id = "server";
  const acceptedUsers = getNavigationUsers(messages);
  expect(acceptedUsers[0]).toMatchObject({
    messageId: "server",
    createdAt: new Date(1700000000000).toISOString(),
  });
  const latest = navigationDirectory(
    [entry("u-50"), entry("u-99")],
    getNavigationUsers(messages),
    acceptedUsers,
  );
  expect(latest.items.map((item) => item.messageId)).toEqual([
    "u-50",
    "u-99",
    "server",
  ]);
  expect(latest.adjacent(latest.indexOf("server"), -1, true)).toEqual(
    entry("u-99"),
  );
  expect(latest.adjacent(latest.indexOf("server"), 1, true)).toBeUndefined();
  expect(latest.extraCount).toBe(1);
  expect(mergeNavigationUsers(acceptedUsers, pending)).toEqual(acceptedUsers);
});

it("steps both ways through consecutive follow-ups in turn order without dates", () => {
  const a = entry("a"),
    b = entry("b");
  const f = {
    ...entry("first"),
    anchor: "",
    responseId: "response",
    after: "a",
  };
  const g = {
    ...entry("second"),
    anchor: "",
    responseId: "response",
    after: "first",
  };
  const model = navigationDirectory([a, b], [a, f, g, b], [f, g]);
  expect(model.extraCount).toBe(2);
  const first = { ...f, restoreFrom: a };
  const second = { ...g, restoreFrom: a };
  for (const [left, right] of [
    [a, first],
    [first, second],
    [second, b],
  ]) {
    expect(model.adjacent(model.indexOf(left.messageId), 1, true)).toEqual(
      right,
    );
    expect(model.adjacent(model.indexOf(right.messageId), -1, true)).toEqual(
      left,
    );
  }
  expect(model.adjacent(0, -1, true)).toBe("loadOlder");
  expect(model.adjacent(0, -1, false)).toBeUndefined();
  expect(model.adjacent(3, 1, true)).toBeUndefined();
});

it("keeps undated history outside the loaded suffix in both directions", () => {
  const model = navigationDirectory(
    [entry("50"), entry("51")],
    [entry("1")],
    [],
  );
  expect(model.adjacent(model.indexOf("1"), 1, true)).toBe("loadOlder");
  expect(model.adjacent(model.indexOf("50"), -1, true)).toBe("loadOlder");
});

it("preserves server order and compares follow-up times across UTC offsets", () => {
  const a = { ...entry("a"), createdAt: "2026-12-16T09:00:00+08:00" };
  const b = { ...entry("b"), createdAt: "2026-12-16T02:00:00Z" };
  const f = {
    ...entry("f"),
    createdAt: "2026-12-16T01:30:00.500Z",
    responseId: "response",
  };
  expect(navigationDirectory([a, b], [f], []).items).toEqual([a, f, b]);
  expect(navigationDirectory([b, a], [], []).items).toEqual([b, a]);
});
