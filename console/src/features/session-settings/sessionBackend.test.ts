import { beforeEach, expect, it, vi } from "vitest";
import { request } from "@/api/request";
import {
  defaultBackendView,
  displayedApproval,
  loadBackend,
  previewBackend,
  migratePendingBackend,
  pendingBackend,
  saveBackend,
  withPendingBackend,
} from "./sessionBackend";

vi.mock("@/api/request", () => ({ request: vi.fn() }));

beforeEach(() => {
  sessionStorage.clear();
  vi.mocked(request).mockReset();
});

it("carries a new plugin's settings into its first turn and clears the draft on confirmation", async () => {
  const plugin = "review-independent";
  const preferences = { model: "small", approval_preset: "review" };
  const draft = await saveBackend("agent", "draft", null, defaultBackendView, {
    backend_id: plugin,
    settings: preferences,
  });
  migratePendingBackend("agent", "draft", "allocated");
  expect(
    withPendingBackend({ request_context: { other: 7 } }, "agent", "allocated"),
  ).toEqual({
    request_context: {
      other: 7,
      session_backend: { backend_id: plugin, settings: preferences },
    },
  });
  expect(pendingBackend("other-agent", "allocated")).toBeNull();
  expect(request).not.toHaveBeenCalled();
  vi.mocked(request).mockResolvedValue(draft);
  expect(await loadBackend("agent", "allocated", "chat-A")).toEqual(draft);
  expect(pendingBackend("agent", "allocated")).toBeNull();
  expect(request).toHaveBeenCalledWith("/chats/chat-A/harness", {
    headers: { "X-Agent-Id": "agent" },
  });
});

it("retains each backend's preferences on switching back to the agent default", async () => {
  const initial = {
    backend_id: "review",
    settings: { review: { model: "small", approval_preset: "strict" } },
  };
  vi.mocked(request).mockResolvedValueOnce({
    backend_id: null,
    settings: initial.settings,
  });
  const reset = await saveBackend("agent", "s", "c", initial, {
    backend_id: null,
  });
  expect(reset.settings).toEqual(initial.settings);
  vi.mocked(request).mockResolvedValueOnce({
    backend_id: "review",
    settings: { review: { approval_preset: "strict" } },
  });
  const selected = await saveBackend("agent", "s", "c", reset, {
    backend_id: "review",
    settings: { model: null },
  });
  expect(selected.settings.review).toEqual({ approval_preset: "strict" });
});

it.each([null, "existing-chat"])(
  "saves preferences without pinning a following chat (%s)",
  async (chat) => {
    const action = {
      backend_id: "claude-agent",
      settings: { model: "small" },
      preferences_only: true,
    } as const;
    vi.mocked(request).mockResolvedValue({
      backend_id: null,
      settings: { "claude-agent": { model: "small" } },
    });
    const result = await saveBackend(
      "agent",
      "s",
      chat,
      defaultBackendView,
      action,
    );
    expect(result.backend_id).toBeNull();
    expect(result.settings["claude-agent"]).toEqual({ model: "small" });
    if (chat) {
      expect(request).toHaveBeenCalledWith("/chats/existing-chat/harness", {
        method: "PUT",
        headers: { "X-Agent-Id": "agent" },
        body: JSON.stringify(action),
      });
    } else {
      const context = { expected_session_backend: "claude-agent" };
      expect(
        withPendingBackend({ request_context: context }, "agent", "s"),
      ).toEqual({
        request_context: { ...context, session_backend: action },
      });
    }
  },
);

it("retains a second backend's draft preferences when the first message follows the native default", async () => {
  const edit = {
    backend_id: "codex",
    settings: { model: "small" },
    preferences_only: true,
  } as const;
  const draft = await saveBackend(
    "agent",
    "draft",
    null,
    defaultBackendView,
    edit,
  );
  const context = { expected_session_backend: "qwenpaw" };
  expect(
    withPendingBackend({ request_context: context }, "agent", "draft"),
  ).toEqual({
    request_context: {
      ...context,
      session_backend: {
        backend_id: null,
        draft_settings: { codex: edit.settings },
      },
    },
  });
  vi.mocked(request).mockResolvedValueOnce(defaultBackendView);
  expect(await loadBackend("agent", "draft", "chat")).toEqual(draft);
  expect(pendingBackend("agent", "draft")).toEqual(draft);
  vi.mocked(request).mockResolvedValueOnce(draft);
  await loadBackend("agent", "draft", "chat");
  expect(pendingBackend("agent", "draft")).toBeNull();
});

it("uses Agent permissions on first send and retains one explicit choice across switches", async () => {
  const presets = [
    {
      id: "write",
      name: "Write",
      description: "",
      settings: {},
      mode: "workspace",
    },
    {
      id: "ask",
      name: "Ask",
      description: "",
      settings: {},
      mode: "ask",
      is_default: true,
    },
    {
      id: "read",
      name: "Read",
      description: "",
      settings: {},
      mode: "read-only",
    },
  ];
  expect(displayedApproval(defaultBackendView, "a", presets)).toBe("ask");
  expect(displayedApproval(defaultBackendView, "a", presets, "read")).toBe(
    "read",
  );
  const draft = await saveBackend("agent", "new", null, defaultBackendView, {
    backend_id: "a",
    preferences_only: true,
    settings: { model: "m", approval_preset: "read" },
    approvalMode: "read-only",
  });
  expect(displayedApproval(draft, "a", presets, "write")).toBe("read");
  vi.mocked(request).mockResolvedValueOnce({
    expected_switch: {
      source: "a", target: "b", source_approval: "read",
      target_approval: "read", chat_mode: "read-only",
    },
    requires_confirmation: false, reset: false,
  });
  const plan = await previewBackend("agent", null, draft, "a", "b");
  expect(JSON.parse(String(vi.mocked(request).mock.calls[0][1]?.body))).toEqual({
    source: "a", target: "b", chat_mode: "read-only", draft_presets: { a: "read" },
  });
  const selected = await saveBackend("agent", "new", null, draft, {
    backend_id: "b",
    expected_switch: plan.expected_switch,
  });
  expect(displayedApproval(selected, "b", presets, "write")).toBe("read");
  const changed = await saveBackend("agent", "new", null, selected, {
    backend_id: "b",
    preferences_only: true,
    settings: { approval_preset: "ask" },
    approvalMode: "ask",
  });
  expect(changed.settings.a).toEqual({ model: "m" });
  expect(displayedApproval(changed, "b", presets, "write")).toBe("ask");
  expect(
    displayedApproval(
      { ...changed, effective_approval: "custom:abc" },
      "a",
      presets,
    ),
  ).toBe("custom:abc");
});

it("keeps an incompatible draft blocked even if a reset would allow writes", async () => {
  const draft = {
    backend_id: "b",
    settings: { a: { approval_preset: "read" } },
    approval_mode: "read-only",
    effective_approval: "old-preset",
  };
  sessionStorage.setItem(
    JSON.stringify(["qwenpaw-session-backend", "agent", "new"]),
    JSON.stringify(draft),
  );
  vi.mocked(request).mockResolvedValueOnce({
    expected_switch: {
      source: "b",
      target: "b",
      source_approval: "unavailable",
      target_approval: "write",
      chat_mode: "read-only",
    },
    reset: true,
    requires_confirmation: true,
  });
  const restored = await loadBackend("agent", "new", null);
  expect(displayedApproval(restored, "b", [])).toBe("unavailable");
  expect(restored.settings).toEqual(draft.settings);
  expect(restored.approval_mode).toBe("read-only");
});
