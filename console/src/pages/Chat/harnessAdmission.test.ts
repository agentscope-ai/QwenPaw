import { beforeEach, expect, it, vi } from "vitest";
import { Modal } from "antd";
import { chatProjectDirectoryApi } from "../../api/modules/chatProjectDirectory";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { admitHarness, checkQueuedApproval } from "./harnessAdmission";
import { applyChatPayloadTransforms } from "./chatPayload";

vi.mock("antd", () => ({ Button: "button", Modal: { confirm: vi.fn() } }));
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
vi.mock("../../api/modules/chatProjectDirectory", () => ({
  chatProjectDirectoryApi: { getProjectDirs: vi.fn(), setProjectDirs: vi.fn() },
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
const notices = { warning: vi.fn(), success: vi.fn() };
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

it("keeps the queued expectation on failure and confirms only a manual retry", async () => {
  const check = (retry: boolean) =>
    checkQueuedApproval("c", "a", context, retry, () => true, refresh);
  admission.mockRejectedValueOnce(broader).mockRejectedValueOnce(broader);
  await expect(check(false)).rejects.toThrow("chat.approvalChanged");
  expect(Modal.confirm).not.toHaveBeenCalled();
  const retry = check(true);
  (await openDialog()).onOk?.();
  expect(await retry).toEqual({ ...context, expected_approval: "ask" });
  expect(context.expected_approval).toBe("read-only");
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
  expect(chatProjectDirectoryApi.setProjectDirs).not.toHaveBeenCalled();
});

it("restores the previous project first without sending", async () => {
  requireReplacement({ previous_project: "/project-A" });
  vi.mocked(Modal.confirm).mockReturnValueOnce({
    destroy: vi.fn(),
    update: vi.fn(),
  });
  vi.mocked(chatProjectDirectoryApi.getProjectDirs).mockResolvedValueOnce({
    source: "session",
    agent_project_dir: null,
    project_dirs: ["/project-B", "/other", "/project-A"].map((path) => ({
      path,
      label: null,
      exists: true,
      nested_with: null,
      is_workspace: false,
    })),
  });
  const request = admit();
  const footer = (await openDialog()).footer as () => {
    props: { onClick: () => void };
  }[];
  footer()[0].props.onClick();
  expect(await request).toBe(false);
  expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
  expect(
    chatProjectDirectoryApi.setProjectDirs,
  ).toHaveBeenCalledExactlyOnceWith(
    "c",
    ["/project-A", "/project-B", "/other"].map((path) => ({
      path,
      label: null,
    })),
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
