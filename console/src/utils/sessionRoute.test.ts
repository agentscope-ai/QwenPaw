import { describe, expect, it } from "vitest";

import {
  buildChatPath,
  chatAgentSearch,
  chatRouteOwner,
  getSessionIdFromPath,
} from "./sessionRoute";

describe("chat session routes", () => {
  it("builds and parses the unified chat route", () => {
    const path = buildChatPath("chat-123");

    expect(path).toBe("/chat/chat-123");
    expect(getSessionIdFromPath(path)).toBe("chat-123");
    expect(buildChatPath()).toBe("/chat");
  });

  it("resolves encoded notification links without decoding twice", () => {
    expect(getSessionIdFromPath("/chat/console%3Auser")).toBe("console:user");
    expect(getSessionIdFromPath("/chat/a%2520b")).toBe("a%20b");
    expect(getSessionIdFromPath("/chat/malformed%escape")).toBe(
      "malformed%escape",
    );
  });
});

describe("chat link ownership", () => {
  const REMOTE = "remote:devbox-8088:default";

  it("names a remote agent in its chat links only", () => {
    expect(buildChatPath("c1", REMOTE)).toBe(
      "/chat/c1?agent=remote%3Adevbox-8088%3Adefault",
    );
    expect(buildChatPath("c1", "default")).toBe("/chat/c1");
    expect(chatAgentSearch("?approval=x", REMOTE)).toBe(
      "?approval=x&agent=remote%3Adevbox-8088%3Adefault",
    );
    // Leaving a remote chat for a local one drops the remote owner.
    expect(chatAgentSearch(`?agent=${encodeURIComponent(REMOTE)}`, "a")).toBe(
      "",
    );
  });

  it("keeps links without an owner local while a remote agent is selected", () => {
    expect(chatRouteOwner("", REMOTE, "qa")).toBe("qa");
    expect(chatRouteOwner("", "default", "qa")).toBe("default");
    expect(
      chatRouteOwner(`?agent=${encodeURIComponent(REMOTE)}`, "default", "qa"),
    ).toBe(REMOTE);
  });
});
