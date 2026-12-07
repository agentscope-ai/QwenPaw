import { useState } from "react";
import { Alert, Button, Space } from "antd";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import type { AgentSummary } from "../../api/types/agents";
import { remoteAgentsApi } from "../../api/modules/remoteAgents";
import { useAgentStore } from "../../stores/agentStore";
import { remoteErrorCode, remoteErrorText } from "./remoteErrors";

const BLOCKED_STATES = new Set(["login_required", "disconnected", "error"]);

/**
 * Why a remote agent's Chat cannot reach its service, with the way back:
 * reconnect here, or sign in from Agent management. Local agents keep
 * working meanwhile.
 */
export function RemoteAgentNotice({
  agent,
  error,
  onRecovered,
}: {
  agent: AgentSummary | undefined;
  /** A failed call for this agent, when the service state is not yet known. */
  error?: unknown;
  onRecovered?: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const remote = agent?.remote;
  const errorCode = error ? remoteErrorCode(error) : null;
  const blocked =
    !!remote && (BLOCKED_STATES.has(remote.state) || errorCode !== null);
  if (!remote || !blocked) return null;

  const code = errorCode ?? remote.error_code;
  const reason = code
    ? remoteErrorText(
        { code, message: errorCode ? undefined : remote.error_message },
        t,
      )
    : t(`remoteAgents.state.${remote.state}`, remote.state);
  const loginRequired =
    code === "remote_login_required" || remote.state === "login_required";

  const reconnect = async () => {
    setBusy(true);
    try {
      const service = await remoteAgentsApi.reconnect(remote.service_id);
      await useAgentStore.getState().refreshAgents();
      if (service.state === "ready") onRecovered?.();
    } catch {
      await useAgentStore
        .getState()
        .refreshAgents()
        .catch(() => undefined);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Alert
      type="warning"
      showIcon
      role="alert"
      data-remote-agent-notice={remote.service_id}
      message={t("remoteAgents.blocked", {
        host: remote.host,
        port: remote.port,
      })}
      description={reason}
      action={
        <Space direction="vertical" size={4}>
          {loginRequired ? (
            <Button size="small" onClick={() => navigate("/agents")}>
              {t("remoteAgents.signInFromManagement")}
            </Button>
          ) : (
            <Button
              size="small"
              loading={busy}
              onClick={() => void reconnect()}
            >
              {t("remoteAgents.reconnect")}
            </Button>
          )}
        </Space>
      }
    />
  );
}
