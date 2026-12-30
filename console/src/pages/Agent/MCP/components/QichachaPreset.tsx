import { useEffect, useRef, useState } from "react";
import { Button } from "@agentscope-ai/design";
import { Alert } from "antd";
import { useTranslation } from "react-i18next";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import type { MCPClientInfo, MCPClientCreateRequest } from "@/api/types";
import { MCPOAuthSection } from "./MCPOAuthSection";

export const QICHACHA_URL = "https://agent.qcc.com/mcp/company/stream";

type ClientConfig = MCPClientCreateRequest["client"] & { command: string };

interface Props {
  clients: MCPClientInfo[];
  readOnly: boolean;
  createClient: (key: string, data: ClientConfig) => Promise<boolean>;
  onRefresh: () => Promise<void>;
}

// The parent keys this component by agent, so authorization never follows an
// agent switch. Match both transport and the exact resource, not a name prefix.
export function QichachaPreset({
  clients,
  readOnly,
  createClient,
  onRefresh,
}: Props) {
  const { t } = useTranslation();
  const [clientKey, setClientKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const mounted = useRef(true);
  const pending = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const existing = clients.find(
    (client) =>
      client.transport === "streamable_http" && client.url === QICHACHA_URL,
  );
  const selected = clients.find((client) => client.key === clientKey);

  const connect = async () => {
    if (readOnly || pending.current) return;
    if (existing) {
      setClientKey(existing.key);
      return;
    }
    pending.current = true;
    setBusy(true);
    setFailed(false);
    let key = "qcc-company";
    for (
      let suffix = 2;
      clients.some((client) => client.key === key);
      suffix++
    ) {
      key = `qcc-company-${suffix}`;
    }
    try {
      const created = await createClient(key, {
        name: t("mcp.qichacha.name"),
        description: t("mcp.qichacha.description"),
        transport: "streamable_http",
        url: QICHACHA_URL,
        command: "",
        headers: {},
        enabled: true,
      });
      if (!mounted.current) return;
      if (created) setClientKey(key);
      else setFailed(true);
    } catch {
      if (mounted.current) setFailed(true);
    } finally {
      pending.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  return (
    <>
      <article
        style={{
          border: "1px solid var(--ant-color-border, #d9d9d9)",
          borderRadius: 8,
          padding: 16,
          marginBottom: 16,
        }}
      >
        <strong>{t("mcp.qichacha.name")}</strong>
        <p>{t("mcp.qichacha.description")}</p>
        <Button
          disabled={readOnly}
          loading={busy}
          onClick={() => void connect()}
        >
          {t(existing ? "mcp.qichacha.manage" : "mcp.qichacha.add")}
        </Button>
      </article>
      {failed && <Alert type="error" message={t("mcp.createError")} />}
      <Modal
        title={t("mcp.qichacha.name")}
        open={!!clientKey && !readOnly}
        onCancel={() => setClientKey("")}
        footer={null}
      >
        <p>{t("mcp.qichacha.authorizationHint")}</p>
        <MCPOAuthSection
          key={clientKey}
          url={QICHACHA_URL}
          clientKey={clientKey}
          oauthEnabled
          currentOAuthStatus={selected?.oauth_status}
          onAuthChanged={() => void onRefresh()}
        />
      </Modal>
    </>
  );
}
