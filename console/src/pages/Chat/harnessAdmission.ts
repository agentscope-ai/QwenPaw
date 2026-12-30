import { Modal } from "antd";
import { harnessRegistry } from "../../plugins/harnesses";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { parseErrorDetail } from "../../utils/error";
import i18n from "../../i18n";

type Expectation = {
  expected_session_backend: string;
  expected_approval?: string;
};

const catalogRow = (harness: string) =>
  harnessRegistry.getSnapshot().find((row) => row.id === harness);

function confirm(title: string, content: string, okText: string) {
  return new Promise<boolean>((resolve) => {
    Modal.confirm({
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

/** /new and /clear leave the saved thread, so it is not checked for them.
 * The send itself still checks the Harness and the permission. */
export const leavesThread = (text: string, attachments: number) =>
  !attachments && /^\/(new|clear)( |$)/i.test(text.split("\n")[0].trim());

export async function admitHarness(
  chat: string,
  agent: string,
  context: Expectation,
  regenerate: boolean,
  current: () => boolean,
  refresh: () => void,
  openMarket: (installedPlugin?: string) => void,
  message: { warning: (text: string) => void },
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
    if (
      effective_approval &&
      context.expected_approval !== effective_approval
    ) {
      context.expected_approval = effective_approval;
      if (current()) refresh();
    }
    // With nothing to ask, whoever sends decides what a chat that was left
    // meanwhile means. Only that chat can show a question.
    if (!issue) return true;
    if (!current()) return false;
    const row = catalogRow(harness);
    const name = row?.label ?? harness;
    const { replacement, previous_project: previous } = issue;
    if (replacement) {
      const { project } = replacement;
      const basename = (path: string) =>
        path.split(/[\\/]/).filter(Boolean).pop() || path;
      const title = previous
        ? "chat.projectThreadTitle"
        : "chat.harnessReplacementTitle";
      const reason = previous
        ? "chat.projectThreadChanged"
        : issue.action === "replace_diverged_thread"
        ? "chat.harnessHistoryChanged"
        : issue.action === "replace_incomplete_thread"
        ? "chat.harnessHistoryIncomplete"
        : "chat.harnessReplacementDescription";
      const action = regenerate
        ? "chat.regenerateAction"
        : "chat.harnessReplacementAction";
      const accepted = await confirm(
        t(title, { harness: name, project: basename(project) }),
        t(reason, { harness: name, project, previous }) +
          (regenerate ? " " + t("chat.regenerateDescription") : ""),
        t(action),
      );
      if (!accepted || !current()) return false;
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
      const kind = update ? "harnessUpdate" : "harnessUnavailable";
      const installedPlugin =
        !update && row?.status !== "available" ? row?.plugin_id : undefined;
      if (
        (await confirm(
          t(`chat.${kind}Title`, { harness: name }),
          t(`chat.${kind}Description`),
          t(
            installedPlugin
              ? "pluginManager.installed"
              : "chat.harnessOpenMarket",
          ),
        )) &&
        current()
      )
        openMarket(installedPlugin ?? undefined);
    } else {
      message.warning(
        issue.code === "harness_project_unavailable"
          ? issue.message
          : t("chat.harnessResumeUnverified", { harness: name }),
      );
    }
  } catch (error) {
    if (current()) {
      if (error instanceof ApiError && error.status === 409) refresh();
      message.warning(conflictMessage(error));
    }
  }
  return false;
}
