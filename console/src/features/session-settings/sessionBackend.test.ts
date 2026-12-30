import { beforeEach, expect, it, vi } from "vitest";
import { request } from "@/api/request";
import type { HarnessBackendDescriptor } from "@/plugins/harnesses";
import {
  defaultBackendView,
  displayedApproval,
  isBackendDraft,
  loadBackend,
  matchesShown,
  previewBackend,
  migratePendingBackend,
  needsApprovalChoice,
  pendingBackend,
  saveBackend,
  shownSourceApproval,
  withPendingBackend,
  type HarnessPreferences,
  type SessionBackendUpdate,
  type SessionBackendView,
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

const legacyKey = "harness-approval-codex-existing";
const inherited = {
  backend_id: null,
  effective_harness: "codex",
  effective_approval: "ask",
  settings: {},
};
const stored = (preset: string) => ({
  ...inherited,
  effective_approval: preset,
  settings: { codex: { approval_preset: preset } },
});
const loadExisting = () => loadBackend("agent", "existing", "chat-id");
const mustChoose = (view: SessionBackendView, session = "existing") =>
  needsApprovalChoice(view, "agent", session, "codex");

it("moves a legacy permission to the same chat only after a guarded save succeeds", async () => {
  localStorage.setItem(legacyKey, "read-only");
  const saved = stored("read-only");
  vi.mocked(request)
    .mockResolvedValueOnce(inherited)
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(inherited)
    .mockResolvedValueOnce(saved);
  // The chat still opens when the offer fails, and waits for a choice.
  const unsaved = await loadExisting();
  expect(unsaved).toEqual(inherited);
  expect(mustChoose(unsaved)).toBe(true);
  expect(localStorage.getItem(legacyKey)).toBe("read-only");
  expect(await loadExisting()).toEqual(saved);
  expect(vi.mocked(request).mock.lastCall![0]).toBe("/chats/chat-id/harness");
  expect(lastBody()).toEqual({
    ...preferences("codex", { approval_preset: "read-only" }),
    migrate_approval: true,
  });
  expect(localStorage.getItem(legacyKey)).toBeNull();
  // Another browser's permission is not this one's: nothing is offered,
  // and the user chooses between them.
  localStorage.setItem(legacyKey, "full-access");
  vi.mocked(request).mockResolvedValueOnce(saved);
  expect(mustChoose(await loadExisting())).toBe(true);
  expect(localStorage.getItem(legacyKey)).toBe("full-access");
  expect(request).toHaveBeenCalledTimes(5);
});

it("asks for a choice in a draft that kept an older permission", async () => {
  const draftKey = "harness-approval-codex-draft:agent";
  localStorage.setItem(draftKey, "read-only");
  expect(mustChoose(defaultBackendView, "new")).toBe(true);
  const draft = await saveDraft(
    preferences("codex", { approval_preset: "ask" }),
  );
  expect(mustChoose(draft, "new")).toBe(false);
  expect(localStorage.getItem(draftKey)).toBeNull();
});

// What the server answers for a chat on "ask": it saves an equal or narrower
// permission, saves nothing for the others and rejects a removed one. It
// saves none against an Agent's custom permission, which it cannot compare.
it.each([
  ["ask", "saved", "ask", "ask"],
  ["read-only", "saved", "ask", "ask"],
  ["workspace", "not saved", "ask", "ask"],
  ["full-access", "not saved", "ask", null],
  ["retired", "rejected", "ask", "ask"],
  ["read-only", "not saved", "custom:42", null],
])(
  "a legacy %s permission, %s by the server on %s, applies only when saved",
  async (preset, answer, effective_approval, choice) => {
    const current = { ...inherited, effective_approval };
    localStorage.setItem(legacyKey, preset);
    const reply = vi.mocked(request).mockResolvedValueOnce(current);
    if (answer === "rejected") reply.mockRejectedValueOnce({ status: 422 });
    else
      reply.mockResolvedValueOnce(
        answer === "saved" ? stored(preset) : current,
      );
    const view = await loadExisting();
    expect(lastBody().settings).toEqual({ approval_preset: preset });
    expect(mustChoose(view)).toBe(answer !== "saved");
    if (answer === "saved") {
      expect(view).toEqual(stored(preset));
      expect(localStorage.getItem(legacyKey)).toBeNull();
      return;
    }
    // Neither dropped nor replaced by the default: the user has to choose,
    // and saving something else does not choose.
    expect(view).toEqual(current);
    const save = (settings: HarnessPreferences, from: typeof view) =>
      saveBackend(
        "agent",
        "existing",
        "chat-id",
        from,
        preferences("codex", settings),
      );
    const model = { model: "small" };
    vi.mocked(request).mockResolvedValueOnce({
      ...current,
      settings: { codex: model },
    });
    const edited = await save(model, view);
    expect(mustChoose(edited)).toBe(true);
    expect(localStorage.getItem(legacyKey)).toBe(preset);
    // A permission ends it, and so does a reset to the Agent's own.
    vi.mocked(request).mockResolvedValueOnce(choice ? stored(choice) : current);
    const chosen = await save({ approval_preset: choice }, edited);
    expect(mustChoose(chosen)).toBe(false);
    expect(localStorage.getItem(legacyKey)).toBeNull();
  },
);

it("offers the older permission of the Harness that a chat is switched to", async () => {
  const native = {
    backend_id: "qwenpaw",
    effective_harness: "qwenpaw",
    settings: {},
  };
  const change = {
    backend_id: "codex",
    ...switchPlan("qwenpaw", "codex", "SMART", "ask"),
  };
  const switched = { ...inherited, backend_id: "codex" };
  const adopted = { ...stored("read-only"), backend_id: "codex" };
  const save = () =>
    saveBackend("agent", "existing", "chat-id", native, change);
  localStorage.setItem(legacyKey, "read-only");
  vi.mocked(request)
    .mockResolvedValueOnce(switched)
    .mockResolvedValueOnce(adopted);
  expect(await save()).toEqual(adopted);
  expect(lastBody()).toEqual({
    ...preferences("codex", { approval_preset: "read-only" }),
    migrate_approval: true,
  });
  expect(localStorage.getItem(legacyKey)).toBeNull();
  // The switch stands when the offer fails. The user then has to choose.
  localStorage.setItem(legacyKey, "read-only");
  vi.mocked(request)
    .mockResolvedValueOnce(switched)
    .mockRejectedValueOnce(new Error("offline"));
  const result = await save();
  expect(result).toEqual(switched);
  expect(mustChoose(result)).toBe(true);
  // Nothing is offered where no older permission was kept.
  localStorage.clear();
  vi.mocked(request).mockClear().mockResolvedValueOnce(switched);
  expect(mustChoose(await save())).toBe(false);
  expect(request).toHaveBeenCalledTimes(1);
});

it("keeps a draft that is stored while an older permission is offered", async () => {
  const native = { ...defaultBackendView, effective_harness: "qwenpaw" };
  const change = {
    backend_id: "codex",
    ...switchPlan("qwenpaw", "codex", "SMART", "ask"),
  };
  localStorage.setItem(legacyKey, "read-only");
  await saveBackend("agent", "existing", null, native, { backend_id: "codex" });
  let newer: SessionBackendView | undefined;
  vi.mocked(request)
    .mockResolvedValueOnce(inherited)
    .mockImplementationOnce(async () => {
      // The switch dropped its own draft before the offer was sent.
      expect(pendingBackend("agent", "existing")).toBeNull();
      newer = await saveBackend(
        "agent",
        "existing",
        null,
        native,
        preferences("codex", { model: "small" }),
      );
      return stored("read-only");
    });
  await saveBackend("agent", "existing", "chat-id", native, change);
  expect(newer).toBeDefined();
  expect(pendingBackend("agent", "existing")).toEqual(newer);
});

it("leaves the draft and legacy permission intact on an explicit migration request", async () => {
  localStorage.setItem(legacyKey, "read-only");
  const draft = await saveBackend(
    "agent",
    "existing",
    null,
    defaultBackendView,
    {
      backend_id: "codex",
    },
  );
  const migration: SessionBackendUpdate = {
    ...preferences("codex", { approval_preset: "read-only" }),
    migrate_approval: true,
  };
  vi.mocked(request).mockResolvedValueOnce(inherited);
  await saveBackend("agent", "existing", "chat-id", inherited, migration);
  expect(lastBody()).toEqual(migration);
  expect(pendingBackend("agent", "existing")).toEqual(draft);
  expect(localStorage.getItem(legacyKey)).toBe("read-only");
});

it("keeps what this browser stores when a save fails or another tab changes it", async () => {
  const change = preferences("codex", { approval_preset: "ask" });
  const save = (chat: string | null) =>
    saveBackend("agent", "existing", chat, inherited, change);
  // A draft that cannot be stored replaces no older permission.
  localStorage.setItem(legacyKey, "read-only");
  const full = vi
    .spyOn(Storage.prototype, "setItem")
    .mockImplementationOnce(() => {
      throw new Error("quota");
    });
  await expect(save(null)).rejects.toThrow("quota");
  full.mockRestore();
  expect(localStorage.getItem(legacyKey)).toBe("read-only");
  expect(pendingBackend("agent", "existing")).toBeNull();
  // Neither does a request that fails, which keeps the draft too.
  const draft = await saveBackend(
    "agent",
    "existing",
    null,
    inherited,
    preferences("codex", { model: "small" }),
  );
  vi.mocked(request).mockRejectedValueOnce(new Error("offline"));
  await expect(save("chat-id")).rejects.toThrow("offline");
  expect(localStorage.getItem(legacyKey)).toBe("read-only");
  expect(pendingBackend("agent", "existing")?.settings).toEqual(draft.settings);
  // One that another tab stores meanwhile is not the one that was replaced.
  vi.mocked(request).mockImplementationOnce(async () => {
    localStorage.setItem(legacyKey, "full-access");
    return stored("ask");
  });
  await save("chat-id");
  expect(localStorage.getItem(legacyKey)).toBe("full-access");
  expect(pendingBackend("agent", "existing")).toBeNull();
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
  const shown = await loadBackend("agent", "new", "chat");
  expect(shown).toEqual(draft);
  expect(isBackendDraft(shown)).toBe(true);
  expect(pendingBackend("agent", "new")).toEqual(draft);
  vi.mocked(request).mockResolvedValueOnce({ ...draft });
  expect(isBackendDraft(await loadBackend("agent", "new", "chat"))).toBe(false);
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

it("keeps an effort cleared next to a draft's model and sends it with the first message", async () => {
  const cleared = { model: "b", reasoning_effort: null };
  let draft = await saveDraft({
    backend_id: "codex",
    settings: { model: "b", reasoning_effort: "high" },
  });
  // The selected Harness and a remembered one, then a change of something else.
  for (const [backend, settings] of [
    ["codex", { reasoning_effort: null }],
    ["other", cleared],
    ["codex", { approval_preset: "ask" }],
  ] as const)
    draft = await saveDraft(preferences(backend, settings), draft);
  const codex = { ...cleared, approval_preset: "ask" };
  expect(draft.settings).toEqual({ codex, other: cleared });
  expect(withPendingBackend({}, "agent", "new")).toEqual({
    request_context: {
      session_backend: {
        backend_id: "codex",
        settings: codex,
        draft_settings: { other: cleared },
      },
    },
  });
  // The server keeps no null: its view without the effort confirms the draft.
  vi.mocked(request).mockResolvedValueOnce({
    backend_id: "codex",
    accepts_draft: true,
    settings: {
      codex: { model: "b", approval_preset: "ask" },
      other: { model: "b" },
    },
  });
  expect(isBackendDraft(await loadBackend("agent", "new", "chat"))).toBe(false);
  expect(pendingBackend("agent", "new")).toBeNull();
  // Without a model the Agent's own level applies, so none is kept cleared.
  for (const [change, from] of [
    [{ model: null }, draft],
    [{ reasoning_effort: null }, defaultBackendView],
  ] as const)
    expect(
      (await saveDraft(preferences("codex", change), from)).settings.codex,
    ).not.toHaveProperty("reasoning_effort");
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

const row = (
  id: string,
  session_handoff: boolean,
  status: HarnessBackendDescriptor["status"] = "available",
): HarnessBackendDescriptor => ({
  id,
  label: id,
  plugin_id: id,
  status,
  capabilities: { session_handoff },
  config_fields: [],
});

it.each([
  ["what the server says", [], "ask", "read-only", "read-only", "read-only"],
  ["that it says none", [row("codex", true)], "ask", null, undefined, null],
  ["a draft's own", [row("codex", true)], "ask", undefined, "ask", "ask"],
  ["one before the catalog is read", [], undefined, undefined, "ask", "ask"],
  ["none of a missing one", [row("x", true)], "ask", undefined, "ask", null],
  [
    "none of a disabled one",
    [row("codex", true, "disabled")],
    "ask",
    undefined,
    "ask",
    null,
  ],
  [
    "one it cannot apply",
    [row("codex", false)],
    "ask",
    undefined,
    "ask",
    "unavailable",
  ],
  [
    "none it inherits without handoff",
    [row("codex", false)],
    undefined,
    undefined,
    "ask",
    null,
  ],
] as const)(
  "names the source permission: %s",
  (_, catalog, approval_preset, effective_approval, displayed, expected) => {
    const view = {
      backend_id: "codex",
      effective_approval,
      settings: { codex: { approval_preset } },
    };
    expect(shownSourceApproval(view, "codex", displayed, [...catalog])).toBe(
      expected,
    );
  },
);

it("rejects a switch when the preview omits the expected settings", async () => {
  vi.mocked(request).mockResolvedValueOnce({});
  const plan = await previewBackend(
    "agent",
    "chat",
    defaultBackendView,
    "a",
    "b",
  );
  const shown = { source: "a", source_approval: null, target: "b" };
  expect(matchesShown(plan, shown, () => "AUTO")).toBe(false);
});

it("holds a preview to every part of what the page shows", () => {
  const shown = { source: "codex", source_approval: "ask", target: "qwenpaw" };
  const choice = {
    expected_switch: { ...shown, target_approval: null },
    nativeLevel: "AUTO" as const,
  };
  expect(matchesShown(choice, shown, () => "AUTO")).toBe(true);
  expect(matchesShown(choice, shown, () => "OFF")).toBe(false);
  for (const field of ["source", "source_approval", "target"])
    expect(
      matchesShown(choice, { ...shown, [field]: "other" }, () => "AUTO"),
    ).toBe(false);
  // Only a switch to the built-in agent has a level of this browser.
  const { expected_switch } = choice;
  expect(matchesShown({ expected_switch }, shown, () => "OFF")).toBe(true);
});
