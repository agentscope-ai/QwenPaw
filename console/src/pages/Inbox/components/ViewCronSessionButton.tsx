import { MessageSquare } from "lucide-react";
import { useState } from "react";
import { Button, message } from "antd";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { chatApi } from "../../../api/modules/chat";
import { consoleApi } from "../../../api/modules/console";
import { assertInboxTraceIdentity } from "../../../features/conversation/domain/inboxTrace";
import { useAgentStore } from "../../../stores/agentStore";
import { DEFAULT_AGENT_ID } from "../../../utils/agentDisplayName";
import type { PushMessage } from "../types";

export function ViewCronSessionButton({
  item,
  detailSignal,
  onNavigate,
}: {
  item: PushMessage;
  detailSignal: AbortSignal;
  onNavigate: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [pending, setPending] = useState<AbortSignal>();
  const loading = pending === detailSignal;
  const setSelectedAgent = useAgentStore((state) => state.setSelectedAgent);
  const runId = item.metadata?.payload?.run_id;

  if (item.metadata?.sourceType !== "cron") return null;

  const openSession = async () => {
    if (typeof runId !== "string" || !runId.trim()) return;
    if (detailSignal.aborted || loading) return;
    setPending(detailSignal);
    try {
      const agentId = item.metadata?.agentId || DEFAULT_AGENT_ID;
      const trace = await consoleApi.getInboxTrace(runId, {
        agentId,
        signal: detailSignal,
      });
      if (detailSignal.aborted) return;
      assertInboxTraceIdentity({ runId, agentId }, trace);
      const sessionId = trace.meta?.run_session_id;
      if (typeof sessionId !== "string" || !sessionId) {
        message.info(t("inbox.sessionNotFound"));
        return;
      }
      const chats = await chatApi.listChats({ agentId, signal: detailSignal });
      if (detailSignal.aborted) return;
      // The route uses ChatSpec.id, not the runtime session_id. Match the
      // actual execution session, including jobs that share a session.
      // The cron executor maps an explicit empty target user to "cron".
      // Missing metadata provides no such identity guarantee.
      const userId =
        typeof trace.meta.target_user_id === "string"
          ? trace.meta.target_user_id || "cron"
          : undefined;
      const matches = chats.filter(
        (candidate) =>
          candidate.session_id === sessionId &&
          (!trace.meta.dispatch_channel ||
            candidate.channel === trace.meta.dispatch_channel) &&
          (userId === undefined || candidate.user_id === userId),
      );
      if (matches.length > 1) {
        message.info(t("inbox.sessionAmbiguous"));
        return;
      }
      const chat = matches[0];
      if (!chat) {
        message.info(t("inbox.sessionNotFound"));
        return;
      }
      // Keep app-owned candidates in the ambiguity check above. The trace
      // lacks a chat ID, and the main chat resolver excludes PawApp chats.
      const owner = chat.meta?.pawapp;
      if (
        owner &&
        typeof owner === "object" &&
        "app_id" in owner &&
        owner.app_id
      ) {
        message.info(t("inbox.appOwnedSession"));
        return;
      }
      setSelectedAgent(agentId);
      onNavigate();
      navigate(`/chat/${encodeURIComponent(chat.id)}`);
    } catch {
      if (detailSignal.aborted) return;
      message.error(t("inbox.openSessionFailed"));
    } finally {
      if (!detailSignal.aborted) setPending(undefined);
    }
  };

  return (
    <Button
      type="text"
      icon={<MessageSquare size={16} aria-hidden />}
      loading={loading}
      disabled={typeof runId !== "string" || !runId.trim()}
      onClick={() => void openSession()}
    >
      {t("inbox.viewSession")}
    </Button>
  );
}
