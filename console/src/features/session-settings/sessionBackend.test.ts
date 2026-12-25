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
const preferences = (backend_id: string, settings: HarnessPreferences) => ({
  backend_id,
  settings,
  preferences_only: true as const,
});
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
  expect(request).toHaveBeenCalledWith("/chats/chat-A/harness?draft=true", {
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
  vi.mocked(request)
    .mockResolvedValueOnce(inherited)
    .mockRejectedValueOnce({ status: 422 });
  expect((await load()).effective_approval).toBe("unavailable");
  expect(localStorage.getItem(key)).toBe("read-only");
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
  // The first request has allocated the chat and not yet saved the draft.
  const allocated = { ...defaultBackendView, accepts_draft: true };
  vi.mocked(request).mockResolvedValueOnce(allocated);
  expect(await loadBackend("agent", "new", "chat")).toEqual(draft);
  expect(pendingBackend("agent", "new")).toEqual(draft);
  vi.mocked(request).mockResolvedValueOnce(draft);
  await loadBackend("agent", "new", "chat");
  expect(pendingBackend("agent", "new")).toBeNull();
});

it.each<SessionBackendUpdate>([
  { backend_id: "codex" },
  preferences("codex", { model: "small" }),
])("drops the draft %j of a chat that started without it", async (update) => {
  const draft = await saveDraft(update);
  const load = () => loadBackend("agent", "new", "chat");
  // A turn, a choice or saved preferences: the server knows which.
  const started = { ...defaultBackendView, effective_harness: "qwenpaw" };
  // A draft stored while the server is asked is newer than its answer.
  const edit = preferences("codex", { model: "large" });
  vi.mocked(request).mockImplementationOnce(async () => {
    await saveDraft(edit, draft);
    return started;
  });
  expect(await load()).toEqual(started);
  expect(pendingBackend("agent", "new")?.settings.codex).toEqual(edit.settings);
  vi.mocked(request).mockResolvedValue(started);
  expect(await load()).toEqual(started);
  expect(pendingBackend("agent", "new")).toBeNull();
  // The next message is sent to the chat's own Harness, as it is shown.
  const body = { request_context: { expected_session_backend: "qwenpaw" } };
  expect(withPendingBackend(body, "agent", "new")).toBe(body);
  // Only a browser that holds a draft asks whether it still applies.
  await load();
  expect(vi.mocked(request).mock.calls.map(([url]) => url)).toEqual([
    "/chats/chat/harness?draft=true",
    "/chats/chat/harness?draft=true",
    "/chats/chat/harness",
  ]);
});

it("keeps each Harness's own draft permission through the first send and reset", async () => {
  const presets = ["write", "ask", "read"].map((id) => ({
    id,
    name: id,
    description: "",
    settings: {},
    is_default: id === "ask",
  }));
  expect(displayedApproval(defaultBackendView, "a", presets)).toBe("ask");
  const a = { model: "m", approval_preset: "read" };
  const draft = await saveDraft(preferences("a", a));
  expect(displayedApproval(draft, "a", presets, "write")).toBe("read");
  expect(displayedApproval(draft, "b", presets, "write")).toBe("write");
  const plan = switchPlan("a", "b", "read", "write");
  vi.mocked(request).mockResolvedValueOnce(plan);
  expect(await previewBackend("agent", null, draft, "a", "b")).toEqual(plan);
  expect(lastBody()).toEqual({
    source: "a",
    target: "b",
    draft_presets: { a: "read" },
  });
  const selected = await saveDraft({ backend_id: "b", ...plan }, draft);
  expect(displayedApproval(selected, "b", presets)).toBe("write");
  const b = { approval_preset: "ask" };
  const changed = await saveDraft(preferences("b", b), selected);
  expect(displayedApproval(changed, "b", presets, "write")).toBe("ask");
  expect(withPendingBackend({}, "agent", "new")).toEqual({
    request_context: {
      session_backend: { backend_id: "b", settings: b, draft_settings: { a } },
    },
  });
  const back = await saveDraft(
    { backend_id: "a", ...switchPlan("b", "a", "ask", "read") },
    changed,
  );
  const reset = await saveDraft(
    preferences("a", { approval_preset: null }),
    back,
  );
  expect(reset.settings).toEqual({ a: { model: "m" }, b });
  expect(displayedApproval(reset, "a", presets, "write")).toBe("write");
  const custom = { ...reset, effective_approval: "custom:abc" };
  expect(displayedApproval(custom, "a", presets)).toBe("custom:abc");
});

it("restores a draft without mapping another Harness's settings", async () => {
  const smart = await saveDraft(
    preferences("qwenpaw", { approval_preset: "SMART" }),
  );
  await saveDraft({ backend_id: "codex" }, smart);
  const restored = await loadBackend("agent", "new", null);
  expect(displayedApproval(restored, "codex", [], "ask")).toBe("ask");
  expect(displayedApproval(restored, "qwenpaw", [])).toBe("SMART");
  expect(request).not.toHaveBeenCalled();
});
