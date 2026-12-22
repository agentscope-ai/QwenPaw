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
  type HarnessPreferences,
  type SessionBackendUpdate,
} from "./sessionBackend";

vi.mock("@/api/request", () => ({ request: vi.fn() }));

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.mocked(request).mockReset();
});

const saveDraft = (update: SessionBackendUpdate, view = defaultBackendView) =>
  saveBackend("agent", "new", null, view, update);
const preferences = (
  backend_id: string,
  settings: HarnessPreferences,
  approvalMode?: string,
) => ({ backend_id, settings, approvalMode, preferences_only: true as const });
const switchPlan = (
  source: string,
  target: string,
  source_approval: string,
  target_approval: string,
) => ({
  expected_switch: {
    source,
    target,
    source_approval,
    target_approval,
    chat_mode: "read-only",
  },
});
const lastBody = () =>
  JSON.parse(String(vi.mocked(request).mock.lastCall?.[1]?.body));

it("carries a new plugin's settings into its first turn and clears the draft on confirmation", async () => {
  const update = {
    backend_id: "review-independent",
    settings: { model: "small", approval_preset: "review" },
  };
  const draft = await saveDraft(update);
  migratePendingBackend("agent", "new", "allocated");
  expect(
    withPendingBackend({ request_context: { other: 7 } }, "agent", "allocated"),
  ).toEqual({ request_context: { other: 7, session_backend: update } });
  expect(pendingBackend("other-agent", "allocated")).toBeNull();
  expect(request).not.toHaveBeenCalled();
  vi.mocked(request).mockResolvedValue(draft);
  expect(await loadBackend("agent", "allocated", "chat-A")).toEqual(draft);
  expect(pendingBackend("agent", "allocated")).toBeNull();
  expect(request).toHaveBeenCalledWith("/chats/chat-A/harness", {
    headers: { "X-Agent-Id": "agent" },
  });
});

it("moves a legacy permission to the same chat only after a guarded save succeeds", async () => {
  const key = "harness-approval-codex-existing";
  localStorage.setItem(key, "read-only");
  const inherited = {
    backend_id: null,
    effective_harness: "codex",
    effective_approval: "ask",
    settings: {},
  };
  const saved = {
    ...inherited,
    approval_mode: "read-only",
    effective_approval: "read-only",
    settings: { codex: { approval_preset: "read-only" } },
  };
  vi.mocked(request)
    .mockResolvedValueOnce(inherited)
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(inherited)
    .mockResolvedValueOnce(saved);
  const load = () => loadBackend("agent", "existing", "chat-id");
  await expect(load()).rejects.toThrow("offline");
  expect(localStorage.getItem(key)).toBe("read-only");
  expect(await load()).toEqual(saved);
  expect(vi.mocked(request).mock.lastCall![0]).toBe("/chats/chat-id/harness");
  expect(lastBody()).toEqual({
    ...preferences("codex", { approval_preset: "read-only" }),
    migrate_approval: true,
  });
  expect(localStorage.getItem(key)).toBeNull();
  // A permission the chat already stores wins over the old local one.
  localStorage.setItem(key, "full-access");
  vi.mocked(request).mockResolvedValueOnce(saved);
  expect(await load()).toEqual(saved);
  expect(request).toHaveBeenCalledTimes(5);

  localStorage.setItem(key, "read-only");
  vi.mocked(request).mockResolvedValue({
    ...inherited,
    effective_approval: "custom:42",
  });
  const blocked = await load();
  expect(blocked.effective_approval).toBe("unavailable");
  expect(localStorage.getItem(key)).toBe("read-only");
  const reset = preferences("codex", { approval_preset: null });
  await saveBackend("agent", "existing", "chat-id", blocked, reset);
  expect(localStorage.getItem(key)).toBeNull();
});

it.each<SessionBackendUpdate>([
  { backend_id: null },
  { backend_id: "review", settings: { model: null } },
  preferences("review", { model: "small" }),
])("sends an existing chat only the requested change %j", async (change) => {
  vi.mocked(request).mockResolvedValue(defaultBackendView);
  const current = {
    backend_id: "review",
    settings: { review: { model: "small", approval_preset: "strict" } },
  };
  await saveBackend("agent", "s", "existing-chat", current, change);
  expect(request).toHaveBeenCalledWith("/chats/existing-chat/harness", {
    method: "PUT",
    headers: { "X-Agent-Id": "agent" },
    body: JSON.stringify(change),
  });
});

it("retains draft preferences of a following chat for whichever backend answers first", async () => {
  const edit = preferences("codex", { model: "small" });
  const draft = await saveDraft(edit);
  expect(draft.backend_id).toBeNull();
  for (const [expected_session_backend, session_backend] of [
    ["codex", edit],
    ["qwenpaw", { backend_id: null, draft_settings: { codex: edit.settings } }],
  ]) {
    const request_context = { expected_session_backend };
    expect(withPendingBackend({ request_context }, "agent", "new")).toEqual({
      request_context: { expected_session_backend, session_backend },
    });
  }
  vi.mocked(request).mockResolvedValueOnce(defaultBackendView);
  expect(await loadBackend("agent", "new", "chat")).toEqual(draft);
  expect(pendingBackend("agent", "new")).toEqual(draft);
  vi.mocked(request).mockResolvedValueOnce(draft);
  await loadBackend("agent", "new", "chat");
  expect(pendingBackend("agent", "new")).toBeNull();
});

it("uses Agent permissions on first send and retains one explicit choice across switches", async () => {
  const presets = ["write", "ask", "read"].map((id) => ({
    id,
    name: id,
    description: "",
    settings: {},
    is_default: id === "ask",
  }));
  expect(displayedApproval(defaultBackendView, "a", presets)).toBe("ask");
  expect(displayedApproval(defaultBackendView, "a", presets, "read")).toBe(
    "read",
  );
  const draft = await saveDraft(
    preferences("a", { model: "m", approval_preset: "read" }, "read-only"),
  );
  expect(displayedApproval(draft, "a", presets, "write")).toBe("read");
  const plan = switchPlan("a", "b", "read", "read");
  vi.mocked(request).mockResolvedValueOnce(plan);
  expect(await previewBackend("agent", null, draft, "a", "b")).toEqual(plan);
  expect(lastBody()).toEqual({
    source: "a",
    target: "b",
    chat_mode: "read-only",
    draft_presets: { a: "read" },
  });
  const selected = await saveDraft({ backend_id: "b", ...plan }, draft);
  expect(displayedApproval(selected, "b", presets, "write")).toBe("read");
  expect(withPendingBackend({}, "agent", "new")).toEqual({
    request_context: {
      session_backend: { backend_id: "b", draft_settings: draft.settings },
    },
  });
  const changed = await saveDraft(
    preferences("b", { approval_preset: "ask" }, "ask"),
    selected,
  );
  expect(changed.settings.a).toEqual({ model: "m" });
  expect(displayedApproval(changed, "b", presets, "write")).toBe("ask");
  const custom = { ...changed, effective_approval: "custom:abc" };
  expect(displayedApproval(custom, "a", presets)).toBe("custom:abc");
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
  vi.mocked(request).mockResolvedValueOnce(
    switchPlan("b", "b", "unavailable", "write"),
  );
  const restored = await loadBackend("agent", "new", null);
  expect(restored).toEqual({ ...draft, effective_approval: "unavailable" });
  expect(displayedApproval(restored, "b", [])).toBe("unavailable");
});
