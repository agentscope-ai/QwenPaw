import { beforeEach, expect, it, vi } from "vitest";
import { Modal } from "antd";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { admitHarness, leavesThread } from "./harnessAdmission";
import { applyChatPayloadTransforms } from "./chatPayload";

vi.mock("antd", () => ({ Modal: { confirm: vi.fn() } }));
vi.mock("../../plugins/harnesses", () => ({
  harnessRegistry: {
    getSnapshot: () => [
      {
        id: "codex",
        label: "Codex",
        status: "disabled",
        plugin_id: "owner-plugin",
      },
    ],
  },
}));
vi.mock("../../api/modules/chat", () => ({
  chatApi: {
    getHarnessAdmission: vi.fn(),
    authorizeHarnessReplacement: vi.fn(),
  },
}));
vi.mock("../../i18n", () => ({ default: { t: (key: string) => key } }));

const refresh = vi.fn();
const openMarket = vi.fn();
const notices = { warning: vi.fn() };
const admission = vi.mocked(chatApi.getHarnessAdmission);
const context = {
  expected_session_backend: "codex",
  expected_approval: "read-only",
};
const detail = {
  code: "harness_approval_changed",
  effective_approval: "ask",
};
const broader = new ApiError(409, JSON.stringify({ detail }));

beforeEach(() => vi.clearAllMocks());

it.each([
  ["/new", 0, true],
  [" /CLEAR now\nmore", 0, true],
  ["/newer", 0, false],
  ["say /new", 0, false],
  // With a file it is a message, as the server reads it.
  ["/new", 1, false],
])("knows that %j with %i files leaves the thread: %s", (text, files, leaves) =>
  expect(leavesThread(text, files)).toBe(leaves),
);

function admit(
  submission = { ...context },
  regenerate = false,
  current = () => true,
) {
  return admitHarness(
    "c",
    "a",
    submission,
    regenerate,
    current,
    refresh,
    openMarket,
    notices,
  );
}

function requireReplacement(issue: object) {
  admission.mockResolvedValueOnce({
    harness: "codex",
    issue: {
      code: "harness_resume_unverified",
      message: "changed",
      replacement: { revision: "rev", project: "/project-B" },
      ...issue,
    },
  });
}

async function openDialog() {
  await vi.waitFor(() => expect(Modal.confirm).toHaveBeenCalledOnce());
  return vi.mocked(Modal.confirm).mock.calls[0][0];
}

it.each([
  ["codex", "owner-plugin"],
  ["missing", undefined],
])(
  "routes unavailable %s to its installed plugin or the catalog",
  async (harness, plugin) => {
    admission.mockResolvedValueOnce({
      harness,
      issue: { code: "backend_unavailable", message: "Unavailable" },
    });
    const result = admit({ ...context, expected_session_backend: harness });
    (await openDialog()).onOk?.();
    expect(await result).toBe(false);
    expect(openMarket).toHaveBeenCalledWith(plugin);
  },
);

it.each([
  ["harness_project_unavailable", "Project directory unavailable: /gone"],
  ["harness_resume_unverified", "chat.harnessResumeUnverified"],
])("says what blocks the send for %s", async (code, shown) => {
  admission.mockResolvedValueOnce({
    harness: "codex",
    issue: { code, message: "Project directory unavailable: /gone" },
  });
  expect(await admit()).toBe(false);
  expect(notices.warning).toHaveBeenCalledWith(shown);
});

it("leaves a chat that was left to its sender, and asks nothing there", async () => {
  const left = () => false;
  admission.mockResolvedValueOnce({
    harness: "codex",
    issue: null,
    effective_approval: "read-only",
  });
  const submission = { ...context, expected_approval: "full-access" };
  expect(await admit(submission, false, left)).toBe(true);
  expect(submission).toEqual(context);
  requireReplacement({});
  expect(await admit({ ...context }, false, left)).toBe(false);
  expect(Modal.confirm).not.toHaveBeenCalled();
  expect(refresh).not.toHaveBeenCalled();
});

it("blocks a stale send and refreshes the permission shown", async () => {
  admission.mockRejectedValueOnce(broader);
  expect(await admit()).toBe(false);
  expect(refresh).toHaveBeenCalledOnce();
  expect(notices.warning).toHaveBeenCalledWith("chat.approvalChanged");
  expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
});

it("allows narrowing and pins the new limit before the POST", async () => {
  const submission = { ...context, expected_approval: "full-access" };
  admission.mockResolvedValueOnce({
    harness: "codex",
    issue: null,
    effective_approval: "read-only",
  });
  expect(await admit(submission)).toBe(true);
  expect(refresh).toHaveBeenCalledOnce();
  expect(submission).toEqual(context);
  expect(Modal.confirm).not.toHaveBeenCalled();
});

it.each([
  ["send", "chat.harnessReplacementAction", true],
  ["regenerate", "chat.regenerateAction", true],
  ["cancel", "chat.harnessReplacementAction", false],
])("asks once about a project switch (%s)", async (choice, okText, proceed) => {
  requireReplacement({ previous_project: "/project-A" });
  const request = admit({ ...context }, choice === "regenerate");
  const dialog = await openDialog();
  expect(dialog.title).toBe("chat.projectThreadTitle");
  expect(dialog.okText).toBe(okText);
  expect(dialog.content).toContain("chat.projectThreadChanged");
  if (proceed) dialog.onOk?.();
  else dialog.onCancel?.();
  expect(await request).toBe(proceed);
  expect(chatApi.authorizeHarnessReplacement).toHaveBeenCalledTimes(
    proceed ? 1 : 0,
  );
});

it.each([
  ["replace_diverged_thread", "chat.harnessHistoryChanged"],
  ["replace_incomplete_thread", "chat.harnessHistoryIncomplete"],
] as const)(
  "explains %s and discards confirmation after leaving",
  async (action, key) => {
    let current = true;
    requireReplacement({ action });
    const admitted = admit({ ...context }, true, () => current);
    const dialog = await openDialog();
    expect(dialog.content).toContain(key);
    expect(dialog.content).not.toContain("chat.harnessReplacementDescription");
    current = false;
    dialog.onOk?.();
    expect(await admitted).toBe(false);
    expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
  },
);

it("retains host expectations and delivery identity across payload extensions", () => {
  const controls = {
    ...context,
    delivery_id: "one",
    qwenpaw_regenerate_from: "old",
  };
  const transform = () => ({
    request_context: { expected_approval: "full-access" },
  });
  const extensions = [{ item: { transform } } as never];
  expect(
    applyChatPayloadTransforms({}, "a", "one", extensions, controls)
      .request_context,
  ).toEqual(controls);
});

it("lets only the host say that a queued message follows its chat", () => {
  const follows = { follows_chat_selection: true };
  // An extension can neither take that away nor add it.
  const through = (
    named: Record<string, unknown>,
    controls: Record<string, unknown>,
  ) =>
    applyChatPayloadTransforms(
      {},
      "a",
      "one",
      [{ item: { transform: () => ({ request_context: named }) } } as never],
      controls,
    ).request_context;
  expect(through({}, follows)).toEqual(follows);
  expect(through(follows, context)).toEqual(context);
});
