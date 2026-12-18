import { beforeEach, expect, it, vi } from "vitest";
import { Modal } from "antd";
import { chatProjectDirectoryApi } from "../../api/modules/chatProjectDirectory";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { admitHarness, checkQueuedApproval } from "./harnessAdmission";
import { applyChatPayloadTransforms } from "./chatPayload";

vi.mock("antd", () => ({ Button: "button", Modal: { confirm: vi.fn() } }));
vi.mock("../../plugins/harnesses", () => ({
  harnessRegistry: { getSnapshot: () => [{ id: "codex", label: "Codex" }] },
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
const notices = { warning: vi.fn(), success: vi.fn() };
const context = {
  expected_session_backend: "codex",
  expected_approval: "read-only",
};
const broader = new ApiError(
  409,
  JSON.stringify({
    detail: {
      code: "harness_approval_changed",
      effective_approval: "ask",
    },
  }),
);

beforeEach(() => vi.clearAllMocks());

it("does not consume a stale send or regenerate and refreshes the permission shown", async () => {
  for (const regenerate of [false, true]) {
    vi.mocked(chatApi.getHarnessAdmission).mockRejectedValueOnce(broader);
    expect(
      await admitHarness(
        "c",
        "a",
        { ...context },
        regenerate,
        () => true,
        refresh,
        vi.fn(),
        notices,
      ),
    ).toBe(false);
  }
  expect(refresh).toHaveBeenCalledTimes(2);
  expect(notices.warning).toHaveBeenCalledWith("chat.approvalChanged");
  expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
});

it("allows narrowing and pins the new limit before the POST", async () => {
  const submission = { ...context, expected_approval: "full-access" };
  vi.mocked(chatApi.getHarnessAdmission).mockResolvedValueOnce({
    harness: "codex",
    issue: null,
    effective_approval: "read-only",
  });
  expect(
    await admitHarness(
      "c",
      "a",
      submission,
      false,
      () => true,
      refresh,
      vi.fn(),
      notices,
    ),
  ).toBe(true);
  expect(refresh).toHaveBeenCalledOnce();
  expect(submission).toEqual(context);
  expect(Modal.confirm).not.toHaveBeenCalled();
});

it("keeps the queued expectation on failure and confirms only a manual retry", async () => {
  const check = (retry: boolean) =>
    checkQueuedApproval("c", "a", context, retry, () => true, refresh);
  vi.mocked(chatApi.getHarnessAdmission)
    .mockRejectedValueOnce(broader)
    .mockRejectedValueOnce(broader);
  await expect(check(false)).rejects.toThrow("chat.approvalChanged");
  expect(Modal.confirm).not.toHaveBeenCalled();
  const retry = check(true);
  await vi.waitFor(() => expect(Modal.confirm).toHaveBeenCalledOnce());
  vi.mocked(Modal.confirm).mock.calls[0][0].onOk?.();
  expect(await retry).toEqual({ ...context, expected_approval: "ask" });
  expect(context.expected_approval).toBe("read-only");
});

it.each(["send", "regenerate", "cancel", "restore"])(
  "handles a project switch once (%s)",
  async (choice) => {
    const replacement = { revision: "rev", project: "/project-B" };
    vi.mocked(chatApi.getHarnessAdmission).mockResolvedValueOnce({
      harness: "codex",
      issue: {
        code: "harness_resume_unverified",
        message: "project changed",
        previous_project: "/project-A",
        replacement,
      },
    });
    const destroy = vi.fn();
    vi.mocked(Modal.confirm).mockReturnValueOnce({ destroy, update: vi.fn() });
    const request = admitHarness(
      "c",
      "a",
      { ...context },
      choice === "regenerate",
      () => true,
      refresh,
      vi.fn(),
      notices,
    );
    await vi.waitFor(() => expect(Modal.confirm).toHaveBeenCalledOnce());
    const dialog = vi.mocked(Modal.confirm).mock.calls[0][0];
    expect(dialog.title).toBe("chat.projectThreadTitle");
    expect(dialog.content).toContain("chat.projectThreadChanged");
    if (choice === "restore") {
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
      const footer = dialog.footer as () => {
        props: { onClick: () => void };
      }[];
      footer()[0].props.onClick();
    } else if (choice === "cancel") dialog.onCancel?.();
    else dialog.onOk?.();
    const proceed = choice === "send" || choice === "regenerate";
    expect(await request).toBe(proceed);
    expect(chatApi.authorizeHarnessReplacement).toHaveBeenCalledTimes(
      proceed ? 1 : 0,
    );
    expect(chatProjectDirectoryApi.setProjectDirs).toHaveBeenCalledTimes(
      choice === "restore" ? 1 : 0,
    );
    if (choice === "restore") {
      expect(chatProjectDirectoryApi.setProjectDirs).toHaveBeenCalledWith(
        "c",
        ["/project-A", "/project-B", "/other"].map((path) => ({
          path,
          label: null,
        })),
      );
    }
  },
);

it.each([
  ["replace_diverged_thread", "chat.harnessHistoryChanged"],
  ["replace_incomplete_thread", "chat.harnessHistoryIncomplete"],
] as const)("explains %s and discards confirmation after leaving", async (action, key) => {
  let current = true;
  vi.mocked(chatApi.getHarnessAdmission).mockResolvedValueOnce({
    harness: "codex",
    issue: {
      code: "harness_resume_unverified",
      message: "replaced",
      action,
      replacement: { revision: "old", project: "/p" },
    },
  });
  const admitted = admitHarness(
    "c",
    "a",
    { ...context },
    true,
    () => current,
    refresh,
    vi.fn(),
    notices,
  );
  await vi.waitFor(() => expect(Modal.confirm).toHaveBeenCalledOnce());
  const { content } = vi.mocked(Modal.confirm).mock.calls[0][0];
  expect(content).toContain(key);
  expect(content).not.toContain("chat.harnessReplacementDescription");
  current = false;
  vi.mocked(Modal.confirm).mock.calls[0][0].onOk?.();
  expect(await admitted).toBe(false);
  expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
});

it("retains host expectations and delivery identity across payload extensions", () => {
  const controls = {
    ...context,
    delivery_id: "one",
    qwenpaw_regenerate_from: "old",
  };
  const result = applyChatPayloadTransforms(
    {},
    "a",
    "one",
    [
      {
        item: {
          transform: () => ({
            request_context: { expected_approval: "full-access" },
          }),
        },
      } as never,
    ],
    controls,
  );
  expect(result.request_context).toEqual(controls);
});
