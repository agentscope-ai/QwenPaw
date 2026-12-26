import { beforeEach, describe, expect, it, vi } from "vitest";
import { captureSubmissionPreparation } from "./submissionSettings";
import { request } from "../../../api/request";
import { setPendingThinking } from "../../thinking/sessionThinkingApi";
import { setPendingProjectDirectory } from "../../project-directory/pendingProjectDirectory";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";

vi.mock("../../../api/request", () => ({ request: vi.fn() }));
const session = {
  agentId: "A",
  chatId: "chat",
  runtimeSessionId: "runtime",
  userId: "user",
  channel: "console",
};
const input = [{ role: "user", content: [{ type: "text", text: "hello" }] }];
beforeEach(() => {
  sessionStorage.clear();
  vi.clearAllMocks();
});

describe("submission settings snapshot", () => {
  it("freezes pending settings, controls and plugins before asynchronous model validation", async () => {
    sessionStorage.setItem(
      "qwenpaw-session-model:A:draft",
      JSON.stringify({ provider_id: "provider", model: "model" }),
    );
    setPendingThinking("A", "draft", { level: "high" }, "provider:model");
    setPendingProjectDirectory("A", "draft", [
      { path: "/original", label: null },
    ]);
    const controls = { approval_level: "STRICT" };
    const transform = vi.fn(() => ({
      input,
      request_context: { approval_level: "OFF" },
    }));
    const registration = chatExtensions.addRequestPayloadTransform("example", {
      id: "replace",
      transform,
    });
    let resolve!: (value: unknown) => void;
    vi.mocked(request).mockReturnValue(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const { prepare, settle } = captureSubmissionPreparation({
      agentId: "A",
      chatId: null,
      settingsId: "draft",
      native: true,
      controls,
    });
    registration.dispose();
    controls.approval_level = "OFF";
    setPendingProjectDirectory("A", "draft", [{ path: "/later", label: null }]);
    setPendingThinking("A", "draft", { level: "low" }, "provider:model");
    const pending = prepare({
      session,
      payload: { input },
      requestId: "receipt",
      signal: new AbortController().signal,
    });
    resolve({ provider_id: "provider", model: "model" });
    const result = await pending;
    expect(request).toHaveBeenCalledWith(
      "/chats/thinking-default?provider_id=provider&model=model",
      expect.objectContaining({ headers: { "X-Agent-Id": "A" } }),
    );
    expect(transform).toHaveBeenCalledWith(
      expect.objectContaining({ selectedAgent: "A", sessionId: "runtime" }),
    );
    expect(result.request_context).toEqual({
      approval_level: "STRICT",
      session_model: { provider_id: "provider", model: "model" },
      session_thinking: { level: "high" },
      session_project_dirs: [{ path: "/original", label: null }],
    });
    expect(JSON.stringify(result.input)).toContain("receipt");
    settle("accepted");
    expect(
      sessionStorage.getItem("qwenpaw-session-project-dir:A:draft"),
    ).toContain("/later");
  });

  it.each(["accepted", "rejected", "unknown"] as const)(
    "cleans unchanged pending settings only for %s acceptance",
    (outcome) => {
      setPendingProjectDirectory("A", "draft", [
        { path: "/original", label: null },
      ]);
      setPendingThinking("A", "draft", { level: "high" });
      const captured = captureSubmissionPreparation({
        agentId: "A",
        chatId: null,
        settingsId: "draft",
        native: true,
      });
      captured.settle(outcome);
      expect(
        sessionStorage.getItem("qwenpaw-session-project-dir:A:draft") === null,
      ).toBe(outcome === "accepted");
      expect(sessionStorage.getItem("qwenpaw-thinking:A:draft")).toBe(
        outcome === "accepted"
          ? "{}"
          : JSON.stringify({ "": { level: "high" } }),
      );
    },
  );

  it("validates the canonical conversation without converting inherited model settings into overrides", async () => {
    vi.mocked(request).mockResolvedValue({
      provider_id: "provider",
      model: "model",
      value: { level: "high" },
    });
    const { prepare } = captureSubmissionPreparation({
      agentId: "A",
      chatId: "chat",
      settingsId: "chat",
      native: true,
    });
    const result = await prepare({
      session,
      payload: { input },
      requestId: "receipt",
      signal: new AbortController().signal,
    });
    expect(request).toHaveBeenCalledWith(
      "/chats/chat/thinking",
      expect.objectContaining({ headers: { "X-Agent-Id": "A" } }),
    );
    expect(result.request_context).toEqual({});
    vi.mocked(request).mockResolvedValue({ provider_id: null, model: null });
    await expect(
      prepare({
        session,
        payload: { input },
        requestId: "receipt",
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow("No active model");
  });

  it("does not let an extension replace an unavailable host approval default", async () => {
    const registration = chatExtensions.addRequestPayloadTransform(
      "policy-test",
      {
        id: "policy",
        transform: ({ payload }) => ({
          ...payload,
          request_context: { approval_level: "OFF" },
        }),
      },
    );
    const { prepare } = captureSubmissionPreparation({
      agentId: "A",
      chatId: "chat",
      settingsId: "chat",
      native: true,
    });
    registration.dispose();
    vi.mocked(request).mockResolvedValue({
      provider_id: "provider",
      model: "model",
    });
    const result = await prepare({
      session,
      payload: { input },
      requestId: "receipt",
      signal: new AbortController().signal,
    });
    expect(result.request_context).toEqual({});
  });

  it("keeps external submissions independent of native thinking storage", () => {
    const read = vi
      .spyOn(Storage.prototype, "getItem")
      .mockImplementation(() => {
        throw new DOMException("Storage unavailable", "SecurityError");
      });
    try {
      const settings = captureSubmissionPreparation({
        agentId: "A",
        chatId: "chat",
        settingsId: "chat",
        native: false,
      });
      settings.settle("accepted");
      expect(read).not.toHaveBeenCalled();
    } finally {
      read.mockRestore();
    }
  });

  it("rejects stale agent scope and skips native model validation for external backends", async () => {
    const { prepare } = captureSubmissionPreparation({
      agentId: "A",
      chatId: "chat",
      settingsId: "chat",
      native: false,
      controls: { backend_controls: { model: "external-model" } },
    });
    await expect(
      prepare({
        session: { ...session, agentId: "B" },
        payload: { input },
        requestId: "receipt",
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow("another agent");
    const result = await prepare({
      session,
      payload: { input },
      requestId: "receipt",
      signal: new AbortController().signal,
    });
    expect(request).not.toHaveBeenCalled();
    expect(result.request_context).toEqual({
      backend_controls: { model: "external-model" },
    });
  });
});

it.each([true, false])(
  "keeps inherited host settings out of plugin overrides (native=%s)",
  async (native) => {
    const plugin = chatExtensions.addRequestPayloadTransform("context-test", {
      id: "context",
      transform: ({ payload }) => ({
        ...payload,
        input: [{ role: "user", content: "transformed" }],
        request_context: {
          session_model: { provider_id: "other", model: "override" },
          session_thinking: { level: "high" },
          session_project_dir: "/single",
          session_project_dirs: [{ path: "/override" }],
          backend_controls: { model: "override" },
          approval_level: "OFF",
          extension_data: { source: "plugin" },
        },
      }),
    });
    const { prepare } = captureSubmissionPreparation({
      agentId: "A",
      chatId: "chat",
      settingsId: "chat",
      native,
    });
    plugin.dispose();
    vi.mocked(request).mockResolvedValue({
      provider_id: "provider",
      model: "model",
    });
    const result = await prepare({
      session,
      payload: { input },
      requestId: "receipt",
      signal: new AbortController().signal,
    });
    expect(result.input).toMatchObject([
      { role: "user", content: "transformed" },
    ]);
    expect(result.request_context).toEqual({
      extension_data: { source: "plugin" },
      ...(native ? {} : { backend_controls: {} }),
    });
  },
);

it("rejects another chat with the same runtime session before validation or plugin dispatch", async () => {
  const transform = vi.fn();
  const plugin = chatExtensions.addRequestPayloadTransform("scope-test", {
    id: "scope",
    transform,
  });
  const { prepare } = captureSubmissionPreparation({
    agentId: "A",
    settingsId: "chat",
    chatId: "chat",
    native: true,
  });
  plugin.dispose();
  vi.mocked(request).mockResolvedValue({
    provider_id: "provider",
    model: "model",
  });
  await expect(
    prepare({
      session: { ...session, chatId: "other" },
      payload: { input },
      requestId: "receipt",
      signal: new AbortController().signal,
    }),
  ).rejects.toThrow("another chat");
  expect(request).not.toHaveBeenCalled();
  expect(transform).not.toHaveBeenCalled();
});

it("binds a draft preparation only to its first allocated chat", async () => {
  const { prepare } = captureSubmissionPreparation({
    agentId: "A",
    settingsId: "draft",
    chatId: null,
    native: false,
  });
  const args = {
    session: { ...session },
    payload: { input },
    requestId: "receipt",
    signal: new AbortController().signal,
  };
  await prepare(args);
  args.session.chatId = "other";
  await expect(prepare(args)).rejects.toThrow("another chat");
});
