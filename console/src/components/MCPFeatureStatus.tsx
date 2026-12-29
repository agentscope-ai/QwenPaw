import { PluginNotice } from "@/components/PluginNotice";
import { useEffect, useRef, useState } from "react";
import { Alert, Button } from "antd";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { request } from "@/api/request";
import { useAppMessage } from "@/hooks/useAppMessage";
import { subscribeToPluginChanges } from "@/utils/pluginChangeEvents";

const OFFICIAL_PLUGINS = "/market?tab=plugins&view=official";

/** Read-only recovery UI. Only the official page can initiate an online install. */
export function MCPFeatureStatus({
  agentId,
  active = true,
  refreshKey,
  acp = false,
}: {
  agentId: string;
  active?: boolean;
  refreshKey?: unknown;
  acp?: boolean;
}) {
  const { t } = useTranslation();
  const { modal } = useAppMessage();
  const navigate = useNavigate();
  const [revision, setRevision] = useState(0);
  const [status, setStatus] = useState<string>();
  const lastFailure = useRef("");
  const title = t("mcpFeature.required");
  const description = t("mcpFeature.unavailable");
  const okText = t("mcpFeature.openOfficial");
  const cancelText = t("mcpFeature.later");

  useEffect(
    () => subscribeToPluginChanges(() => setRevision((n) => n + 1)),
    [],
  );
  useEffect(() => {
    if (!active) {
      setStatus(undefined);
      return;
    }
    const controller = new AbortController();
    let dialog: { destroy: () => void } | undefined;
    setStatus(undefined);
    request<{ available: boolean; status: string; diagnostics: string[] }>(
      "/mcp-plugin",
      {
        headers: { "X-Agent-Id": agentId },
        signal: controller.signal,
      },
    )
      .then((state) => {
        if (controller.signal.aborted) return;
        setStatus(state.available ? undefined : state.status || "inactive");
        if (acp) return;
        if (state.available) {
          lastFailure.current = "";
          return;
        }
        const key = JSON.stringify([agentId, state.status, state.diagnostics]);
        if (lastFailure.current === key) return;
        lastFailure.current = key;
        dialog = modal.confirm({
          title,
          content: description,
          okText,
          cancelText,
          cancelButtonProps: { autoInsertSpace: false },
          onOk: () => navigate(OFFICIAL_PLUGINS),
        });
      })
      .catch(() => {
        if (acp && !controller.signal.aborted) setStatus("unreachable");
      });
    return () => {
      controller.abort();
      dialog?.destroy();
    };
  }, [
    acp,
    active,
    agentId,
    revision,
    refreshKey,
    modal,
    navigate,
    title,
    description,
    okText,
    cancelText,
  ]);

  if (acp && status) {
    const failed = status === "unreachable";
    const message = failed
      ? t("mcpFeature.readFailed")
      : status === "not_installed" ||
        status === "disabled" ||
        status === "failed"
      ? t("mcp.plugin." + status)
      : t("mcp.plugin.inactive");
    return (
      <PluginNotice
        type={failed || status === "failed" ? "error" : "info"}
        message={message}
        description={failed ? undefined : t("mcpFeature.acpImpact")}
        action={
          <Button
            onClick={() =>
              failed ? setRevision((n) => n + 1) : navigate(OFFICIAL_PLUGINS)
            }
          >
            {failed ? t("common.retry") : okText}
          </Button>
        }
      />
    );
  }
  return status ? (
    <Alert showIcon type="warning" message={description} />
  ) : null;
}
