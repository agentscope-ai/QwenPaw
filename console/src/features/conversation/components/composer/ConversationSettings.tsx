import styles from "./ConversationComposer.module.less";
import { SettingsFeedback } from "./SettingsFeedback";
import { SettingsFeedbackTarget } from "./settingsFeedbackTarget";
import { createPortal } from "react-dom";
import { ConversationAdvisor } from "./ConversationAdvisor";
import { BackendConversationSettings } from "./BackendConversationSettings";
import type { HarnessCapabilities } from "../../../../api/modules/harness";
import { ConversationModel } from "./ConversationModel";
import { migrateChatSessionPreferences } from "../../../../pages/Chat/chatSessionPreferences";
import {
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { request } from "../../../../api/request";
import ApprovalLevelToggle from "../../../../pages/Chat/components/ApprovalLevelToggle";
import SessionProjectDirectory from "../../../project-directory/SessionProjectDirectory";
import { LEVELS, type ToolExecutionLevel } from "../../../../utils/approval";
import type { ThinkingView } from "../../../thinking/types";
import { conversationActivity } from "../../../conversation-host/activityGate";

/** Reuse controls whose requests accept explicit page scope. */
export function ConversationSettings({
  usage: usageControl,
  agentId,
  settingsId,
  chatId,
  created,
  native,
  backendId,
  capabilities,
  preparing,
  advisor,
  onControls,
  onBusy,
  onMaxInputLength,
  onModelView,
}: {
  usage?: React.ReactNode;
  agentId: string;
  settingsId: string;
  chatId?: string;
  created?: boolean;
  native: boolean;
  backendId?: string;
  capabilities?: Partial<HarnessCapabilities>;
  preparing: boolean;
  advisor?: boolean;
  onBusy(busy: boolean): void;
  onControls(controls: Record<string, unknown> | undefined): void;
  onModelView?(view: ThinkingView | undefined): void;
  onMaxInputLength?(value: number | null | undefined): void;
}) {
  const { t } = useTranslation();
  const usageTarget = useContext(SettingsFeedbackTarget)?.usageTarget;
  const usage =
    usageTarget && usageControl
      ? createPortal(usageControl, usageTarget)
      : usageControl;
  // Model and directory requests keep the draft identity until settlement.
  // Approval toggles read local preferences in passive effects on mount.
  const destination =
    created && chatId ? `conversation-next:${chatId}` : settingsId;
  const sourceKey = JSON.stringify([agentId, settingsId]);
  const destinationKey = JSON.stringify([agentId, destination]);
  const [failedKey, setFailedKey] = useState<string>();
  const migrateApproval = useCallback(() => {
    if (sourceKey === destinationKey || !backendId) return;
    try {
      migrateChatSessionPreferences(sourceKey, destinationKey, backendId);
      setFailedKey(undefined);
    } catch {
      // Keep reading the original preference until the target is writable.
      setFailedKey(destinationKey);
    }
  }, [sourceKey, destinationKey, backendId]);
  useLayoutEffect(migrateApproval, [migrateApproval]);
  const migrationFailed = failedKey === destinationKey;
  const approvalId = migrationFailed ? settingsId : destination;
  const ownerKey = migrationFailed ? sourceKey : destinationKey;
  const migrationNotice = migrationFailed && (
    <SettingsFeedback
      label={t("chat.approvalPreferenceSaveFailed")}
      retryLabel={t("common.retry")}
      onRetry={migrateApproval}
    />
  );
  const scopeKey = JSON.stringify([agentId, settingsId, chatId ?? null]);
  const currentScope = useRef(scopeKey);
  const currentPreparing = useRef(preparing);
  currentPreparing.current = preparing;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  currentScope.current = scopeKey;
  const [modelView, setModelView] = useState<{
    scopeKey: string;
    view: ThinkingView;
  }>();
  const acceptView = useCallback(
    (view: ThinkingView) => {
      if (currentScope.current === scopeKey) setModelView({ scopeKey, view });
    },
    [scopeKey],
  );
  useEffect(() => {
    const current =
      native && !advisor && modelView?.scopeKey === scopeKey
        ? modelView.view
        : undefined;
    onModelView?.(current);
    const limit = current?.effective_max_input_length;
    onMaxInputLength?.(
      current
        ? typeof limit === "number" && Number.isFinite(limit) && limit > 0
          ? limit
          : null
        : undefined,
    );
  }, [native, advisor, modelView, scopeKey, onMaxInputLength, onModelView]);
  const [revision, setRevision] = useState(0);
  const [loadedConfig, setConfig] = useState<{
    scopeKey: string;
    level?: ToolExecutionLevel;
    decision?: boolean;
    failed: boolean;
  }>();
  const config = loadedConfig?.scopeKey === scopeKey ? loadedConfig : undefined;
  const [choice, setChoice] = useState<{
    ownerKey: string;
    level: ToolExecutionLevel | null;
  }>();
  const override = choice?.ownerKey === ownerKey ? choice.level : null;
  useEffect(() => {
    if (!native) return;
    const controller = new AbortController();
    const options = {
      headers: { "X-Agent-Id": agentId },
      signal: controller.signal,
    };
    void Promise.allSettled([
      request<{ approval_level?: unknown } | null>(
        "/workspace/running-config",
        options,
      ),
      advisor
        ? request<ThinkingView>(
            chatId
              ? `/chats/${encodeURIComponent(chatId)}/thinking`
              : "/chats/thinking-default",
            options,
          )
        : Promise.resolve(undefined),
    ]).then(([running, thinking]) => {
      if (controller.signal.aborted) return;
      // An unrecognized level must not turn into an explicit AUTO override.
      const raw =
        running.status === "fulfilled"
          ? running.value?.approval_level
          : undefined;
      const level =
        typeof raw === "string"
          ? LEVELS.find((candidate) => candidate === raw.toUpperCase())
          : undefined;
      if (!level) setChoice(undefined);
      setConfig({
        scopeKey,
        level,
        decision:
          thinking.status === "fulfilled"
            ? thinking.value?.decision_model_configured
            : undefined,
        failed: !level || thinking.status === "rejected",
      });
    });
    return () => controller.abort();
  }, [agentId, chatId, native, advisor, revision, scopeKey]);
  useEffect(() => {
    if (!native) return;
    const level = config?.level && (override ?? config.level);
    onControls(level ? { approval_level: level } : undefined);
  }, [native, override, config?.level, onControls]);
  if (!native)
    return backendId ? (
      <>
        {migrationNotice}
        {usage}
        <BackendConversationSettings
          key={JSON.stringify([agentId, backendId])}
          agentId={agentId}
          backendId={backendId}
          settingsId={approvalId}
          capabilities={capabilities}
          preparing={preparing}
          onControls={onControls}
          onBusy={onBusy}
        />
      </>
    ) : (
      usage ?? null
    );
  return (
    <>
      {migrationNotice}
      {config?.level ? (
        <ApprovalLevelToggle
          composer
          className={styles.approval}
          key={ownerKey}
          sessionId={ownerKey}
          runningConfigApprovalLevel={config.level}
          decisionModelConfigured={
            advisor
              ? config.decision
              : modelView?.scopeKey === scopeKey
              ? modelView.view.decision_model_configured
              : undefined
          }
          onChange={(level) => setChoice({ ownerKey, level })}
        />
      ) : (
        <span>{t("chat.approvalServerDefault", "审批使用服务器默认配置")}</span>
      )}
      <SessionProjectDirectory
        className={styles.directory}
        key={scopeKey}
        scope={{ kind: "session", agentId, sessionId: settingsId, chatId }}
        beforeChange={() => !preparing && !conversationActivity.isFrozen()}
        beginMutation={() => {
          if (
            !mounted.current ||
            currentScope.current !== scopeKey ||
            currentPreparing.current
          )
            return null;
          return (
            conversationActivity.begin(
              { agentId, chatId: chatId ?? "" },
              "agent-settings",
            )?.release ?? null
          );
        }}
      />
      {usage}
      {advisor ? (
        <ConversationAdvisor
          key={agentId}
          agentId={agentId}
          disabled={preparing}
          onBusy={onBusy}
        />
      ) : (
        <ConversationModel
          agentId={agentId}
          settingsId={settingsId}
          chatId={chatId}
          disabled={preparing}
          onBusy={onBusy}
          onView={acceptView}
        />
      )}
      {config?.failed && (
        <SettingsFeedback
          label={t("chat.policyUnconfirmed")}
          retryLabel={t("chat.reloadSettings")}
          onRetry={() => setRevision((value) => value + 1)}
        />
      )}
    </>
  );
}
