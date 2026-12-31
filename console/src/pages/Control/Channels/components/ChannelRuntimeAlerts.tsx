import { useState } from "react";
import { Alert, type AlertProps } from "antd";
import { Button } from "@agentscope-ai/design";
import type { TFunction } from "i18next";
import {
  CircleAlert,
  CircleCheck,
  Info,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { channelApi, type ChannelSchema } from "@/api/modules/channel";
import { PluginApiError, type InstallPluginResult } from "@/api/modules/plugin";
import { useAppMessage } from "@/hooks/useAppMessage";
import { runPluginInstall } from "@/pages/Settings/PluginManager/dependencyUpgrade";
import { pluginErrorMessage } from "@/utils/pluginError";
import styles from "../index.module.less";

function updateOutcome(
  result: Partial<InstallPluginResult>,
  expected: string,
  t: TFunction,
): { severity: "success" | "warning" | "error"; text: string } {
  const failed = result.status === "failed" || result.committed === false;
  const detail = result.diagnostics
    ?.filter(
      (item) =>
        item &&
        item !== "channel_validation_passed" &&
        item !== "channel_validation_pending",
    )
    .join(" · ");
  const explain = (text: string) => {
    const parts = [text];
    if (result.needs_restart) parts.push(t("channels.update.needsRestart"));
    if (detail) parts.push(`(${detail})`);
    return parts.join(" ");
  };

  if (failed || result.rolled_back) {
    const version = result.effective_version;
    const parts = [];
    if (result.rolled_back) {
      parts.push(
        version
          ? t("channels.update.rolledBack", { version })
          : t("channels.update.restored"),
      );
    } else {
      parts.push(t("pluginManager.installFailed"));
      if (version) parts.push(t("channels.update.currentVersion", { version }));
    }
    if (failed && !detail && result.message) parts.push(result.message);
    return {
      severity: "error",
      text: explain(parts.join(" ")),
    };
  }
  const version = result.effective_version || result.version;
  if (!version || version !== expected) {
    return {
      severity: "error",
      text: explain(
        version
          ? t("channels.update.versionMismatch", { expected, actual: version })
          : t("channels.update.versionMissing", { expected }),
      ),
    };
  }
  if (result.activation_failed) {
    return {
      severity: "warning",
      text: explain(
        `${t("channels.update.updated", { version })} ${t(
          "channels.update.activationFailed",
        )}`,
      ),
    };
  }
  if (result.needs_restart) {
    return {
      severity: "warning",
      text: explain(t("channels.update.currentVersion", { version })),
    };
  }
  if (result.enabled === false || result.status === "disabled") {
    return {
      severity: "warning",
      text: t("channels.update.installedDisabled", { version }),
    };
  }
  if (!result.loaded) {
    return {
      severity: "warning",
      text: explain(t("channels.update.pendingConfirmation")),
    };
  }
  return {
    severity: "success",
    text: t("channels.update.updated", { version }),
  };
}

const alertTypes: Record<string, AlertProps["type"]> = {
  running: "success",
  failed: "error",
  disabled: "warning",
  missing_code: "warning",
  disconnected: "warning",
};

const alertIcons = {
  success: CircleCheck,
  info: Info,
  error: CircleAlert,
  warning: TriangleAlert,
};

function runtimeDescription(schema: ChannelSchema, t: TFunction) {
  const { availability, diagnostic, reason_code, startup_elapsed_ms } = schema;
  if (reason_code === "AUTH_REQUIRED")
    return t("channels.runtime.authRequired");
  if (reason_code === "AUTH_EXPIRED") return t("channels.runtime.authExpired");

  const details = [];
  if (diagnostic) {
    details.push(
      pluginErrorMessage(diagnostic, t("pluginManager.installFailed"), t),
    );
  }
  const stage =
    availability === "failed"
      ? schema.failure_stage
      : availability === "starting"
      ? schema.stage
      : undefined;
  if (stage) {
    const label = t(
      `channels.runtime.stages.${stage}`,
      stage.replace(/_/g, " "),
    );
    details.push(t("channels.runtime.stage", { stage: label }));
  }
  if (availability === "starting" && startup_elapsed_ms != null) {
    details.push(
      t("channels.runtime.elapsed", {
        seconds: Math.round(startup_elapsed_ms / 1000),
      }),
    );
  }
  if (availability === "failed" && reason_code && diagnostic !== reason_code) {
    details.push(t("channels.runtime.reason", { code: reason_code }));
  }
  return details.join(" · ") || undefined;
}

interface Props {
  schema: ChannelSchema;
  agentId: string;
  onRuntimeChange?: () => void | Promise<void>;
}

export function ChannelRuntimeAlerts({
  schema,
  agentId,
  onRuntimeChange,
}: Props) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [busy, setBusy] = useState<"update" | "repair" | null>(null);
  const { update, repair, availability } = schema;
  if (!update && !availability) return null;

  let status = availability;
  if (availability === "validated") {
    if (schema.runtime_state === "connecting") status = "reconnecting";
    if (schema.runtime_state === "disconnected") status = "disconnected";
  }

  const type = alertTypes[status ?? ""] ?? "info";
  const StatusIcon = alertIcons[type];

  async function perform(action: "update" | "repair") {
    setBusy(action);
    try {
      if (action === "update" && update) {
        const result = await runPluginInstall(
          () => channelApi.updateChannelPlugin(update),
          t,
        );
        if (!result) return;
        const { severity, text } = updateOutcome(result, update.version, t);
        message[severity](text);
      } else if (repair) {
        const result = await runPluginInstall(
          () => channelApi.repairChannel(repair, { agentId }),
          t,
        );
        if (result === null) return;
      }
      await onRuntimeChange?.();
    } catch (error) {
      if (
        error instanceof PluginApiError &&
        error.installResult &&
        action === "update" &&
        update
      ) {
        message.error(
          updateOutcome(error.installResult, update.version, t).text,
        );
        await onRuntimeChange?.();
      } else {
        message.error(
          pluginErrorMessage(error, t("pluginManager.installFailed"), t),
        );
      }
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className={styles.runtimeAlerts}>
      {update && (
        <Alert
          type="info"
          showIcon
          icon={<Info size={16} />}
          message={t("channels.update.available", { version: update.version })}
          action={
            <Button
              size="small"
              loading={busy === "update"}
              disabled={busy === "repair"}
              onClick={() => perform("update")}
            >
              {t("channels.update.action")}
            </Button>
          }
        />
      )}
      {status && (
        <Alert
          type={type}
          showIcon
          icon={<StatusIcon size={18} />}
          description={runtimeDescription(schema, t)}
          message={
            <div className={styles.runtimeTitle}>
              {t(`channels.runtime.${status}`, status.replace(/_/g, " "))}
              {repair && (
                <Button
                  size="small"
                  loading={busy === "repair"}
                  disabled={busy === "update"}
                  icon={
                    repair.action === "restart" ? (
                      <RefreshCw size={14} />
                    ) : undefined
                  }
                  onClick={() => perform("repair")}
                >
                  {t(`channels.runtime.${repair.action}`)}
                </Button>
              )}
            </div>
          }
        />
      )}
    </div>
  );
}
