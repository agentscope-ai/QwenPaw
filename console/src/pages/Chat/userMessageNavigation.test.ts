import { describe, expect, it } from "vitest";
import type { IAgentScopeRuntimeWebUIMessage } from "@agentscope-ai/chat";
import {
  activeUserAtScrollPosition,
  getNavigationUsers,
  mergeNavigationUsers,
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

it("uses the bubble projection for submitting, accepted and applied steers", () => {
  const receipt = {
    turn_id: "turn",
    client_message_id: "client",
    user_message_id: "",
    append_seq: 1,
    revision: 0,
    status: "submitting",
    created_at: 1700000000,
    content: [{ type: "text", text: "correction" }],
  };
  const response = {
    metadata: { turn_id: "turn", steer_scope: "scope" },
    output: [] as Array<{
      id: string;
      role: string;
      content: typeof receipt.content;
      metadata: {
        input_kind: string;
        client_message_id: string;
        timestamp: number;
      };
    }>,
  };
  const messages = [
    {
      id: "response",
      role: "assistant",
      cards: [{ code: "AgentScopeRuntimeResponseCard", data: response }],
    },
  ] as IAgentScopeRuntimeWebUIMessage[];
  const pending = getNavigationUsers(messages, { scope: [receipt] });
  expect(pending).toHaveLength(1);
  expect(pending[0].messageId).toBe("client");
  const accepted = {
    ...receipt,
    user_message_id: "server",
    revision: 1,
    status: "accepted",
  };
  const acceptedUsers = getNavigationUsers(messages, { scope: [accepted] });
  expect(acceptedUsers[0].messageId).toBe("server");
  expect(mergeNavigationUsers(acceptedUsers, pending)).toEqual(acceptedUsers);
  response.output = [
    {
      id: "server",
      role: "user",
      content: receipt.content,
      metadata: {
        input_kind: "steer",
        client_message_id: "client",
        timestamp: receipt.created_at,
      },
    },
  ];
  expect(
    getNavigationUsers(messages, {
      scope: [{ ...accepted, revision: 2, status: "applied" }],
    }),
  ).toEqual(acceptedUsers);
});

it("keeps receipts scoped to the response turn and owning history fragment", () => {
  const receipt = {
    turn_id: "turn",
    client_message_id: "c",
    user_message_id: "s",
    append_seq: 1,
    revision: 1,
    status: "accepted",
    content: [{ type: "text", text: "fix" }],
  };
  const metadata = {
    turn_id: "turn",
    steer_scope: "scope",
    qwenpaw_history: false,
    steer_receipts_loaded: false,
    steer_receipts: [receipt],
  };
  const messages = [
    {
      id: "response",
      role: "assistant",
      cards: [
        {
          code: "AgentScopeRuntimeResponseCard",
          data: { metadata, output: [] },
        },
      ],
    },
  ] as IAgentScopeRuntimeWebUIMessage[];
  const receipts = {
    scope: [
      receipt,
      { ...receipt, turn_id: "other", user_message_id: "other" },
    ],
    unrelated: [{ ...receipt, user_message_id: "unrelated" }],
  };
  expect(
    getNavigationUsers(messages, receipts).map((r) => r.messageId),
  ).toEqual(["s"]);
  metadata.qwenpaw_history = true;
  expect(getNavigationUsers(messages, receipts)).toEqual([]);
  metadata.steer_receipts_loaded = true;
  expect(
    getNavigationUsers(messages, receipts).map((r) => r.messageId),
  ).toEqual(["s"]);
});
