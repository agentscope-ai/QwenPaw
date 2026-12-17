import { createElement } from "react";
import { Button, Modal } from "antd";
import { chatProjectDirectoryApi } from "../../api/modules/chatProjectDirectory";
import { notifyProjectDirectoryChanged } from "../../features/project-directory/projectDirectoryChangeEvent";
import { approvalText } from "../../features/session-settings/sessionBackend";
import type { HarnessApprovalPreset } from "../../api/modules/harness";
import { harnessRegistry } from "../../plugins/harnesses";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { parseErrorDetail } from "../../utils/error";
import i18n from "../../i18n";

type Expectation = {
  expected_session_backend: string;
  expected_approval?: string;
};

function permissionLabel(harness: string, key: string) {
  if (key.startsWith("custom:")) return i18n.t("agent.backend.customApproval");
  const row = harnessRegistry.getSnapshot().find((item) => item.id === harness);
  const presets = row?.capabilities?.approval_presets as
    | HarnessApprovalPreset[]
    | undefined;
  const preset = presets?.find((p) => p.id === key);
  return preset ? approvalText(i18n.t.bind(i18n), preset).name : key;
}

function confirm(
  title: string,
  content: string,
  okText: string,
  restore?: string,
) {
  return new Promise<boolean | "restore">((resolve) => {
    const modal = Modal.confirm({
      ...(restore && {
        footer: (buttons) => [
          createElement(
            Button,
            {
              key: "restore",
              onClick: () => {
                resolve("restore");
                modal.destroy();
              },
            },
            restore,
          ),
          buttons,
        ],
      }),
      title,
      content,
      okText,
      cancelText: i18n.t("common.cancel"),
      onOk: () => resolve(true),
      onCancel: () => resolve(false),
      afterClose: () => resolve(false),
    });
  });
}

export function conflictMessage(error: unknown) {
  const detail = parseErrorDetail(error);
  if (detail?.code === "harness_approval_changed")
    return i18n.t("chat.approvalChanged");
  if (detail?.code === "harness_approval_unavailable")
    return i18n.t("chat.approvalUnavailable");
  if (detail?.code === "harness_resume_unverified")
    return i18n.t("chat.harnessResumeUnverified", { harness: detail.harness });
  if (typeof detail === "string") return detail;
  return (
    detail?.message ?? (error instanceof Error ? error.message : String(error))
  );
}

// A queued item retains its original expectation. Only a manual retry can
// accept a different one, and only for this attempt. POST checks it again.
export async function checkQueuedApproval(
  chat: string,
  agent: string,
  context: Record<string, unknown>,
  retry: boolean,
  current: () => boolean,
  refresh: () => void,
) {
  const { expected_session_backend: harness, expected_approval: approval } =
    context;
  if (typeof harness !== "string" || typeof approval !== "string")
    return context;
  try {
    const admission = await chatApi.getHarnessAdmission(
      chat,
      agent,
      harness,
      approval,
    );
    if (admission.issue) throw new Error(admission.issue.message);
    if (
      admission.effective_approval &&
      admission.effective_approval !== approval
    ) {
      if (current()) refresh();
      return { ...context, expected_approval: admission.effective_approval };
    }
    return context;
  } catch (error) {
    const detail = parseErrorDetail(error);
    if (!current()) throw error;
    if (error instanceof ApiError && error.status === 409) refresh();
    if (
      retry &&
      detail?.code === "harness_approval_changed" &&
      typeof detail.effective_approval === "string" &&
      (await confirm(
        i18n.t("chat.approvalConfirm"),
        i18n.t("chat.approvalDifference", {
          previous: permissionLabel(harness, approval),
          current: permissionLabel(harness, detail.effective_approval),
        }),
        i18n.t("chat.approvalSendOnce"),
      ))
    ) {
      return { ...context, expected_approval: detail.effective_approval };
    }
    throw new Error(conflictMessage(error));
  }
}

export async function admitHarness(
  chat: string,
  agent: string,
  context: Expectation,
  regenerate: boolean,
  current: () => boolean,
  refresh: () => void,
  openMarket: () => void,
  message: { success: (text: string) => void; warning: (text: string) => void },
  sessionId = chat,
) {
  const t = i18n.t.bind(i18n);
  try {
    const { harness, issue, effective_approval } =
      await chatApi.getHarnessAdmission(
        chat,
        agent,
        context.expected_session_backend,
        context.expected_approval,
      );
    if (!current()) return false;
    if (
      effective_approval &&
      context.expected_approval !== effective_approval
    ) {
      context.expected_approval = effective_approval;
      refresh();
    }
    if (!issue) return true;
    const name =
      harnessRegistry.getSnapshot().find((row) => row.id === harness)?.label ??
      harness;
    const replacement = issue.replacement;
    if (replacement) {
      const previous = issue.previous_project;
      const project = replacement.project;
      const basename = (path: string) =>
        path.split(/[\\/]/).filter(Boolean).pop() || path;
      const accepted = await confirm(
        previous
          ? t("chat.projectThreadTitle", {
              harness: name,
              project: basename(project),
            })
          : t("chat.harnessReplacementTitle", { harness: name }),
        [
          previous
            ? t("chat.projectThreadChanged", {
                previous,
                project,
                harness: name,
              })
            : issue.action === "replace_diverged_thread"
            ? t("chat.harnessHistoryChanged", { project, harness: name })
            : issue.action === "replace_incomplete_thread"
            ? t("chat.harnessHistoryIncomplete", { project, harness: name })
            : t("chat.harnessReplacementDescription", { project }),
          regenerate ? t("chat.regenerateDescription") : "",
        ]
          .filter(Boolean)
          .join(" "),
        t(
          regenerate
            ? "chat.regenerateAction"
            : "chat.harnessReplacementAction",
        ),
        previous
          ? t("chat.restoreProject", { project: basename(previous) })
          : undefined,
      );
      if (!accepted || !current()) return false;
      if (accepted === "restore") {
        if (!previous) return false;
        const { project_dirs: dirs } =
          await chatProjectDirectoryApi.getProjectDirs(chat, agent);
        if (!current()) return false;
        if (dirs[0]?.path !== project) {
          message.warning(t("chat.projectChangedAgain"));
          return false;
        }
        const prior = dirs.find((entry) => entry.path === previous);
        await chatProjectDirectoryApi.setProjectDirs(chat, [
          { path: previous, label: prior?.label },
          ...dirs
            .filter((entry) => entry !== prior)
            .map(({ path, label }) => ({ path, label })),
        ]);
        notifyProjectDirectoryChanged({
          kind: "session",
          agentId: agent,
          sessionId,
        });
        if (current())
          message.success(t("chat.projectRestored", { project: previous }));
        return false;
      }
      await chatApi.authorizeHarnessReplacement(
        chat,
        agent,
        harness,
        replacement,
      );
      // Continue the original SDK submission once. Its POST rechecks
      // the saved project, Harness and permission expectation.
      return current();
    }
    const update = issue.action === "update_plugin";
    if (update || issue.code === "backend_unavailable") {
      if (
        (await confirm(
          t(
            update ? "chat.harnessUpdateTitle" : "chat.harnessUnavailableTitle",
            { harness: name },
          ),
          t(
            update
              ? "chat.harnessUpdateDescription"
              : "chat.harnessUnavailableDescription",
          ),
          t("chat.harnessOpenMarket"),
        )) &&
        current()
      )
        openMarket();
    } else {
      message.warning(t("chat.harnessResumeUnverified", { harness: name }));
    }
  } catch (error) {
    if (current()) {
      if (error instanceof ApiError && error.status === 409) refresh();
      message.warning(conflictMessage(error));
    }
  }
  return false;
}
