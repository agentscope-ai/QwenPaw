import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { chatApi, sessionApi } from "./chat";

// chat.ts uses both fetch (uploadFile) and the request wrapper (others) — mock both
vi.mock("../request", () => ({ request: vi.fn() }));
vi.mock("../config", () => ({
  getApiUrl: (path: string) => `/api${path}`,
  getApiToken: vi.fn(() => ""),
}));
vi.mock("../authHeaders", () => ({
  buildAuthHeaders: vi.fn(() => ({})),
}));

import { request } from "../request";
import { getApiToken } from "../config";

it("creates in an explicit agent scope while retaining the existing default call", async () => {
  const signal = new AbortController().signal;
  await chatApi.createChat({ session_id: "runtime" }, { agentId: "A", signal });
  expect(request).toHaveBeenCalledWith("/chats", {
    method: "POST",
    body: JSON.stringify({ session_id: "runtime" }),
    headers: { "X-Agent-Id": "A" },
    signal,
  });
  await chatApi.createChat({ session_id: "default" });
  expect(request).toHaveBeenLastCalledWith("/chats", {
    method: "POST",
    body: JSON.stringify({ session_id: "default" }),
  });
});

it("forwards the fork check signal and keeps the legacy call shape", async () => {
  const signal = new AbortController().signal;
  await chatApi.forkCapability("chat/id", "turn ?", "A", signal);
  expect(request).toHaveBeenLastCalledWith(
    "/chats/chat%2Fid/fork-capability?turn_id=turn%20%3F",
    { headers: { "X-Agent-Id": "A" }, signal },
  );
  await chatApi.forkCapability("chat", "turn", "A");
  expect(request).toHaveBeenLastCalledWith(
    "/chats/chat/fork-capability?turn_id=turn",
    { headers: { "X-Agent-Id": "A" } },
  );
});

it("resolves a deep link with an explicit alias scope and abort signal", async () => {
  const controller = new AbortController();
  await chatApi.resolveChat("chat/id", {
    currentAgentId: "agent a",
    signal: controller.signal,
  });

  expect(request).toHaveBeenCalledWith(
    "/chats/resolve?chat_id=chat%2Fid&current_agent_id=agent+a",
    { signal: controller.signal },
  );
});

it("pauses the chat queue and returns the IDs the host parked", async () => {
  vi.mocked(request).mockResolvedValueOnce(["input-2"]);
  await expect(chatApi.pauseChatQueue("chat/id", "agent-a")).resolves.toEqual([
    "input-2",
  ]);
  expect(request).toHaveBeenCalledWith("/console/chat/queue/chat%2Fid/pause", {
    method: "POST",
    headers: { "X-Agent-Id": "agent-a" },
  });
});

it("addresses the selected paused input in the agent's chat", async () => {
  await chatApi.resumeChatQueue("chat/id", "input/2", "agent-a", "input");

  expect(request).toHaveBeenCalledWith(
    "/console/chat/queue/chat%2Fid/resume?input_id=input%2F2&scope=input",
    { method: "POST", headers: { "X-Agent-Id": "agent-a" } },
  );
});

it.each([
  ["withdrawChatInput", ""],
  ["deleteChatInput", "&discard=true"],
] as const)(
  "sends %s with the correct discard choice",
  async (action, query) => {
    vi.mocked(request).mockClear();
    await chatApi[action]("chat/id", "input/2", "agent-a");

    expect(request).toHaveBeenCalledExactlyOnceWith(
      `/console/chat/input/chat%2Fid?input_id=input%2F2${query}`,
      { method: "DELETE", headers: { "X-Agent-Id": "agent-a" } },
    );
  },
);

// ---------------------------------------------------------------------------
// filePreviewUrl — pure function, highest ROI
// ---------------------------------------------------------------------------
describe("chatApi.filePreviewUrl", () => {
  afterEach(() => vi.clearAllMocks());

  it("returns empty string for empty input", () => {
    expect(chatApi.filePreviewUrl("")).toBe("");
  });

  it("returns http URL as-is", () => {
    expect(chatApi.filePreviewUrl("http://cdn.com/img.png")).toBe(
      "http://cdn.com/img.png",
    );
  });

  it("returns https URL as-is", () => {
    expect(chatApi.filePreviewUrl("https://cdn.com/img.png")).toBe(
      "https://cdn.com/img.png",
    );
  });

  it("prepends /api/files/preview/ for relative paths", () => {
    const result = chatApi.filePreviewUrl("img.png");
    expect(result).toBe("/api/files/preview/img.png");
  });

  it("strips leading / from path", () => {
    const result = chatApi.filePreviewUrl("/img.png");
    expect(result).toBe("/api/files/preview/img.png");
  });

  it("appends ?token= param when token is present", () => {
    vi.mocked(getApiToken).mockReturnValue("my-token");
    const result = chatApi.filePreviewUrl("img.png");
    expect(result).toContain("?token=my-token");
  });

  it("URL-encodes token with special characters", () => {
    vi.mocked(getApiToken).mockReturnValue("tok en+1");
    const result = chatApi.filePreviewUrl("img.png");
    expect(result).toContain("token=tok%20en%2B1");
  });

  it("does not append query param when token is empty", () => {
    vi.mocked(getApiToken).mockReturnValue("");
    const result = chatApi.filePreviewUrl("img.png");
    expect(result).not.toContain("?token");
  });
});

// ---------------------------------------------------------------------------
// uploadFile — raw fetch, includes error handling logic
// ---------------------------------------------------------------------------
describe("chatApi.uploadFile", () => {
  afterEach(() => vi.clearAllMocks());

  it("returns url and file_name on successful upload", async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: () =>
        Promise.resolve({ url: "/uploads/img.png", file_name: "img.png" }),
    } as unknown as Response);

    const file = new File(["content"], "img.png", { type: "image/png" });
    const result = await chatApi.uploadFile(file, { agentId: "draft-owner" });
    expect(vi.mocked(fetch).mock.calls[0][1]?.headers).toMatchObject({
      "X-Agent-Id": "draft-owner",
    });
    expect(result).toEqual({ url: "/uploads/img.png", file_name: "img.png" });
  });

  it("sends POST to /api/console/upload", async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ url: "", file_name: "" }),
    } as unknown as Response);

    await chatApi.uploadFile(new File([""], "f.txt"));
    expect(fetch).toHaveBeenCalledWith(
      "/api/console/upload",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("binds an upload to an explicit agent and abort signal", async () => {
    const signal = new AbortController().signal;
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ url: "stored.txt", file_name: "f.txt" }),
    });
    await chatApi.uploadFile(new File(["text"], "f.txt"), {
      agentId: "frozen-agent",
      signal,
    });
    expect(fetch).toHaveBeenCalledWith(
      "/api/console/upload",
      expect.objectContaining({
        headers: { "X-Agent-Id": "frozen-agent" },
        signal,
      }),
    );
  });

  it("throws error with status code on upload failure", async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 413,
      statusText: "Payload Too Large",
      text: () => Promise.resolve("File too large"),
    } as unknown as Response);

    await expect(chatApi.uploadFile(new File([""], "big.bin"))).rejects.toThrow(
      "Upload failed: 413 Payload Too Large - File too large",
    );
  });

  it("throws error without dash when upload fails with empty body", async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 500,
      statusText: "Internal Server Error",
      text: () => Promise.resolve(""),
    } as unknown as Response);

    const err = await chatApi
      .uploadFile(new File([""], "f.bin"))
      .catch((e) => e);
    expect(err.message).toBe("Upload failed: 500 Internal Server Error");
  });
});

// ---------------------------------------------------------------------------
// listChats — query string construction
// ---------------------------------------------------------------------------
describe("chatApi.listChats", () => {
  beforeEach(() => vi.mocked(request).mockResolvedValue([]));
  afterEach(() => vi.clearAllMocks());

  it("calls /chats with no params", async () => {
    await chatApi.listChats();
    expect(request).toHaveBeenCalledWith("/chats");
  });

  it("builds query string with user_id", async () => {
    await chatApi.listChats({ user_id: "u1" });
    expect(request).toHaveBeenCalledWith("/chats?user_id=u1");
  });

  it("forwards cancellation for chat resolution without serializing the signal", async () => {
    const { signal } = new AbortController();
    await chatApi.listChats({ agentId: "A", signal });
    expect(request).toHaveBeenCalledWith("/chats", {
      headers: { "X-Agent-Id": "A" },
      signal,
    });
  });

  it("can list chats for a specific agent without changing the active agent", async () => {
    await chatApi.listChats({ agentId: "other-agent" });
    expect(request).toHaveBeenCalledWith("/chats", {
      headers: { "X-Agent-Id": "other-agent" },
    });
  });

  it("builds query string with channel", async () => {
    await chatApi.listChats({ channel: "console" });
    expect(request).toHaveBeenCalledWith("/chats?channel=console");
  });

  it("both params appear in query when both are provided", async () => {
    await chatApi.listChats({ user_id: "u1", channel: "dingtalk" });
    expect(request).toHaveBeenCalledWith(expect.stringContaining("user_id=u1"));
    expect(request).toHaveBeenCalledWith(
      expect.stringContaining("channel=dingtalk"),
    );
  });

  it("can exclude PawApp-owned dialogues for the main Chat surface", async () => {
    await chatApi.listChats({
      archived: false,
      include_app_owned: false,
    });
    expect(request).toHaveBeenCalledWith(
      "/chats?archived=false&include_app_owned=false",
    );
  });
});

// ---------------------------------------------------------------------------
// Other methods — verify path and HTTP method
// ---------------------------------------------------------------------------
describe("chatApi CRUD", () => {
  beforeEach(() => vi.mocked(request).mockResolvedValue(undefined));
  afterEach(() => vi.clearAllMocks());

  it("getChat encodes chatId and sends GET", async () => {
    await chatApi.getChat("chat/1");
    expect(request).toHaveBeenCalledWith(
      "/chats/chat%2F1?full_history=false",
      expect.objectContaining({ signal: undefined }),
    );
  });

  it("getChat can exclude PawApp-owned dialogue history", async () => {
    await chatApi.getChat("chat-1", { include_app_owned: false });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-1?full_history=false&include_app_owned=false",
      expect.objectContaining({ signal: undefined }),
    );
  });

  // -------------------------------------------------------------------------
  // Signal passthrough — regression for #598
  // When getChat is called with an AbortSignal, it must be forwarded to the
  // underlying request so callers can cancel in-flight fetches.
  // -------------------------------------------------------------------------
  it("getChat forwards AbortSignal to request (#598)", async () => {
    const controller = new AbortController();
    await chatApi.getChat("chat-1", { signal: controller.signal });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-1?full_history=false",
      expect.objectContaining({ signal: controller.signal }),
    );
  });

  it("getChat forwards signal together with include_app_owned (#598)", async () => {
    const controller = new AbortController();
    await chatApi.getChat("chat-1", {
      signal: controller.signal,
      include_app_owned: true,
    });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-1?full_history=false&include_app_owned=true",
      expect.objectContaining({ signal: controller.signal }),
    );
  });

  it("getChatStatus uses the lightweight status endpoint", async () => {
    await chatApi.getChatStatus("chat/1");
    expect(request).toHaveBeenCalledWith(
      "/chats/chat%2F1/status",
      expect.objectContaining({ signal: undefined, headers: undefined }),
    );
  });

  it("getChatStatus forwards agent identity and AbortSignal", async () => {
    const controller = new AbortController();
    await chatApi.getChatStatus("chat-1", {
      signal: controller.signal,
      agentId: "agent-2",
    });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-1/status",
      expect.objectContaining({
        signal: controller.signal,
        headers: { "X-Agent-Id": "agent-2" },
      }),
    );
  });

  it("getChatMessages encodes cursor, limit, and signal", async () => {
    const controller = new AbortController();

    await chatApi.getChatMessages("chat/1", {
      before: "42:0",
      limit: 25,
      signal: controller.signal,
      include_app_owned: false,
    });

    expect(request).toHaveBeenCalledWith(
      "/chats/chat%2F1/messages?before=42%3A0&limit=25&include_app_owned=false",
      expect.objectContaining({ signal: controller.signal }),
    );
  });

  it("encodes the optional snapshot only on the pinned forward request", async () => {
    await chatApi.getChatMessages("chat", { after_message_id: "u/1" });
    expect(request).toHaveBeenLastCalledWith(
      "/chats/chat/messages?after_message_id=u%2F1",
      expect.anything(),
    );
    await chatApi.getChatMessages("chat", {
      after_message_id: "u/1",
      snapshot: "opaque+/",
    });
    expect(request).toHaveBeenLastCalledWith(
      "/chats/chat/messages?after_message_id=u%2F1&snapshot=opaque%2B%2F",
      expect.anything(),
    );
  });

  it("requests a navigation batch for an explicit history seek", async () => {
    await chatApi.getChatMessages("chat", { before: "c", navigation: true });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat/messages?before=c&navigation=true",
      expect.anything(),
    );
  });

  it("getChatUserMessages encodes cursor, limit, and signal", async () => {
    const controller = new AbortController();

    await chatApi.getChatUserMessages("chat/1", {
      agentId: "agent-A",
      before: "cursor",
      limit: 500,
      signal: controller.signal,
      include_app_owned: false,
    });

    expect(request).toHaveBeenCalledWith(
      "/chats/chat%2F1/user-messages?before=cursor&limit=500&include_app_owned=false",
      expect.objectContaining({
        signal: controller.signal,
        headers: { "X-Agent-Id": "agent-A" },
      }),
    );
  });

  it("updateChat sends PUT to the correct path", async () => {
    await chatApi.updateChat("chat-1", { name: "New Name" });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-1",
      expect.objectContaining({ method: "PUT" }),
    );
  });

  it("forkChat sends the selected turn and agent scope", async () => {
    await chatApi.forkChat("chat/1", "turn-2", "agent-a");
    expect(request).toHaveBeenCalledWith(
      "/chats/chat%2F1/fork",
      expect.objectContaining({
        method: "POST",
        headers: { "X-Agent-Id": "agent-a" },
        body: JSON.stringify({ turn_id: "turn-2" }),
      }),
    );
  });

  it("deleteChat sends DELETE to the correct path", async () => {
    await chatApi.deleteChat("chat-1");
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-1",
      expect.objectContaining({ method: "DELETE" }),
    );
  });

  it("stopChat encodes chatId and appends query param", async () => {
    await chatApi.stopChat("chat/1");
    expect(request).toHaveBeenCalledWith(
      "/console/chat/stop?chat_id=chat%2F1",
      expect.objectContaining({ method: "POST" }),
    );
    await chatApi.stopChat("chat/1", "default", "old/run");
    expect(request).toHaveBeenLastCalledWith(
      "/console/chat/stop?chat_id=chat%2F1&expected_run_id=old%2Frun",
      { method: "POST", headers: { "X-Agent-Id": "default" } },
    );
  });

  it("batchDeleteChats sends POST with list of ids", async () => {
    await chatApi.batchDeleteChats(["id1", "id2"]);
    expect(request).toHaveBeenCalledWith(
      "/chats/batch-delete",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(["id1", "id2"]),
      }),
    );
  });

  it("forwards captured agent identity for session mutations", async () => {
    vi.mocked(request).mockClear();
    await chatApi.archiveChat("chat-1", "agent-a");
    await chatApi.unarchiveChat("chat-1", "agent-a");
    await chatApi.batchArchiveChats(["chat-1"], "agent-a");
    await chatApi.batchUnarchiveChats(["chat-1"], "agent-a");
    await sessionApi.updateSession("chat-1", { name: "Renamed" }, "agent-a");
    await sessionApi.deleteSession("chat-1", "agent-a");
    await sessionApi.batchDeleteSessions(["chat-1"], "agent-a");

    expect(request).toHaveBeenCalledTimes(7);
    for (const [, options] of vi.mocked(request).mock.calls) {
      expect(options).toEqual(
        expect.objectContaining({ headers: { "X-Agent-Id": "agent-a" } }),
      );
    }
  });

  it("creates and renames chat groups", async () => {
    await chatApi.createGroup("Work");
    expect(request).toHaveBeenCalledWith(
      "/chats/groups",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ name: "Work" }),
      }),
    );

    await chatApi.updateGroup("group/1", { name: "Projects" });
    expect(request).toHaveBeenCalledWith(
      "/chats/groups/group%2F1",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ name: "Projects" }),
      }),
    );
  });

  it("pins a chat group", async () => {
    await chatApi.updateGroup("group-1", { pinned: true });
    expect(request).toHaveBeenCalledWith(
      "/chats/groups/group-1",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ pinned: true }),
      }),
    );
  });

  it("persists the complete chat-group order", async () => {
    await chatApi.reorderGroups(["default", "subagents"]);
    expect(request).toHaveBeenCalledWith(
      "/chats/groups/order",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ group_ids: ["default", "subagents"] }),
      }),
    );
  });
});
