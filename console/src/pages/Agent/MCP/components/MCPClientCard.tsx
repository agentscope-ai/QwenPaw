import { isOAuthExpired } from "../oauthStatus";
import { RefreshCw, Globe, Terminal, Settings2 } from "lucide-react";
import styles from "../index.module.less";
import { transportLabel } from "../transportLabel";
import { ServiceCard } from "@/components/interaction/ServiceCard";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { Dropdown } from "antd";
import { Button } from "@agentscope-ai/design";
import type { MCPAccessPolicy, MCPClientInfo } from "../../../../api/types";
import { useTranslation } from "react-i18next";
import React, { useId, useState } from "react";
import { Ellipsis, Trash2, Wrench as ToolOutlined } from "lucide-react";
import { ShieldCheck, ShieldAlert, ShieldX, KeyRound } from "lucide-react";
import { MCPAccessModal } from "./MCPAccessModal";
import { MCPOAuthSection } from "./MCPOAuthSection";

interface MCPClientCardProps {
  client: MCPClientInfo;
  onToggle: (client: MCPClientInfo) => Promise<void> | void;
  onDelete: (client: MCPClientInfo, e: React.MouseEvent) => void;
  onConfigure: (key: string) => void;
  canStillEdit?: () => boolean;
  captureAccessError?: (key?: string) => (error: unknown) => void;
  onUpdatePolicy: (key: string, policy: MCPAccessPolicy) => Promise<boolean>;
  onRefreshConnection?: (client: MCPClientInfo) => Promise<void>;
  onReconnect?: (key: string) => Promise<MCPClientInfo["connection_status"]>;
  onRefresh?: () => Promise<void>;
  list?: boolean;
  readOnly?: boolean;
  unconfirmed?: boolean;
}

export const MCPClientCard = React.memo(function MCPClientCard({
  client,
  onToggle,
  onDelete,
  onConfigure,
  onUpdatePolicy,
  canStillEdit,
  captureAccessError,
  onRefreshConnection,
  onReconnect,
  onRefresh,
  list = false,
  readOnly = false,
  unconfirmed = false,
}: MCPClientCardProps) {
  const { t } = useTranslation();
  const locked = readOnly || unconfirmed;
  const actionsId = useId();
  const reconnectFocus = React.useRef<HTMLElement | null>(null);
  React.useLayoutEffect(() => {
    const previous = reconnectFocus.current;
    if (previous && !previous.isConnected) {
      reconnectFocus.current = null;
      if (document.activeElement === document.body)
        document.getElementById(actionsId)?.focus({ preventScroll: true });
    }
  });

  // Only a valid editing session can keep a failed draft for retry.
  // A void result ends autosave without claiming that a write succeeded.
  const save = async (write: () => Promise<boolean>) => {
    if (canStillEdit && !canStillEdit()) return;
    const ok = await write();
    if (ok || !canStillEdit || canStillEdit()) return ok;
  };
  const [deleteModalOpen, setDeleteModalOpen] = useState(false);
  const [accessModalOpen, setAccessModalOpen] = useState(false);
  const [oauthModalOpen, setOauthModalOpen] = useState(false);
  const [oauthClientId, setOauthClientId] = useState("");
  const [oauthScope, setOauthScope] = useState(
    client.oauth_status?.scope || "",
  );
  const [oauthAuthEndpoint, setOauthAuthEndpoint] = useState("");
  const [oauthTokenEndpoint, setOauthTokenEndpoint] = useState("");

  // Determine if MCP client is remote or local based on command
  const isRemote =
    client.transport === "streamable_http" || client.transport === "sse";
  const clientType = t(isRemote ? "mcp.remote" : "mcp.local");

  const oauthStatus = client.oauth_status;
  const isOauthExpired = isOAuthExpired(oauthStatus);
  const isOauthAuthorized = !!oauthStatus?.authorized && !isOauthExpired;

  const confirmDelete = () => {
    setDeleteModalOpen(false);
    onDelete(client, null as unknown as React.MouseEvent);
  };

  const handleCardClick = () => {
    if (!locked) onConfigure(client.key);
  };

  return (
    <>
      <ServiceCard
        disabled={locked}
        name={client.name}
        description={client.description}
        enabled={client.enabled}
        onConfigure={handleCardClick}
        onToggle={() => onToggle(client)}
        compact={{
          list,
          icon: isRemote ? <Globe size={19} /> : <Terminal size={19} />,
          notice:
            !locked && isRemote && isOauthExpired ? (
              <button
                type="button"
                className={styles.expired}
                onClick={() => setOauthModalOpen(true)}
                aria-label={
                  client.name +
                  " · " +
                  t("mcp.oauth.expired") +
                  " · " +
                  t("mcp.oauth.manage")
                }
              >
                <ShieldAlert size={14} />
                {t("mcp.oauth.expired")}
              </button>
            ) : null,
        }}
        metadata={
          <>
            {[clientType, transportLabel(client.transport)]
              .filter(Boolean)
              .join(" · ")}
            {unconfirmed && (
              <span role="status"> · {t("tools.unverified")}</span>
            )}
            {!locked && client.connection_status && (
              <span role="status">
                {" "}
                · {t(`mcp.connection.${client.connection_status}`)}
                {client.connection_error && (
                  <> · {t(`mcp.connection.${client.connection_error}`)}</>
                )}
              </span>
            )}
          </>
        }
        actions={
          <>
            {!locked &&
              client.enabled &&
              onReconnect &&
              (client.connection_status === "failed" ||
                client.connection_status === "inactive") && (
                <Button
                  type="text"
                  title={t("mcp.connection.retry")}
                  aria-label={t("mcp.connection.retry")}
                  icon={<RefreshCw size={16} />}
                  onFocus={(event) => {
                    reconnectFocus.current = event.currentTarget;
                  }}
                  onBlur={() => {
                    reconnectFocus.current = null;
                  }}
                  onClick={() => void onReconnect(client.key)}
                />
              )}
            <Dropdown
              trigger={["click"]}
              placement="bottomRight"
              autoFocus
              disabled={locked}
              menu={{
                onClick: ({ domEvent }) => {
                  domEvent.preventDefault();
                  domEvent.stopPropagation();
                },
                items: [
                  {
                    key: "configure",
                    label: t("common.configure"),
                    icon: <Settings2 size={16} />,
                    onClick: handleCardClick,
                  },
                  {
                    key: "tools",
                    label: t("mcp.tools"),
                    icon: <ToolOutlined size={16} />,
                    onClick: () => {
                      setAccessModalOpen(true);
                      if (client.connection_status !== "inactive")
                        void onRefreshConnection?.(client);
                    },
                  },
                  ...(isRemote
                    ? [
                        {
                          key: "oauth",
                          label: t("mcp.oauth.manage"),
                          icon: isOauthAuthorized ? (
                            <ShieldCheck size={16} />
                          ) : isOauthExpired ? (
                            <ShieldAlert size={16} />
                          ) : (
                            <KeyRound size={16} />
                          ),
                          onClick: () => setOauthModalOpen(true),
                        },
                      ]
                    : []),
                  { type: "divider" },
                  {
                    key: "delete",
                    danger: true,
                    label: t("common.delete"),
                    icon: <Trash2 size={16} />,
                    onClick: () => setDeleteModalOpen(true),
                  },
                ],
              }}
            >
              <Button
                disabled={locked}
                type="text"
                id={actionsId}
                aria-label={client.name + " · " + t("common.actions")}
                icon={<Ellipsis size={17} />}
              />
            </Dropdown>
          </>
        }
      />

      {!locked && (
        <>
          <Modal
            title={`${t("confirmation.deleteClient")} · ${client.name}`}
            open={deleteModalOpen}
            onOk={confirmDelete}
            onCancel={() => setDeleteModalOpen(false)}
            okText={t("confirmation.deleteClient")}
            cancelText={t("common.cancel")}
            okButtonProps={{ danger: true }}
          >
            <p>{t("mcp.deleteConfirm")}</p>
          </Modal>

          <MCPAccessModal
            captureAccessError={captureAccessError}
            onRefreshConnection={onRefreshConnection}
            onReconnect={onReconnect}
            client={client}
            open={accessModalOpen}
            onClose={() => setAccessModalOpen(false)}
            afterClose={() => {
              if (document.activeElement === document.body)
                document
                  .getElementById(actionsId)
                  ?.focus({ preventScroll: true });
            }}
            // Revocation unmounts this editor. Its close guard no longer
            // has a pending draft, and must not re-offer the expired job.
            onSave={async (policy) =>
              (await save(() => onUpdatePolicy(client.key, policy))) ?? true
            }
          />

          {/* Dedicated OAuth modal — opened only via the Authorize button */}
          <Modal
            title={
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                {isOauthAuthorized ? (
                  <ShieldCheck
                    size={16}
                    style={{ color: "var(--app-success-text)" }}
                  />
                ) : isOauthExpired ? (
                  <ShieldAlert
                    size={16}
                    style={{ color: "var(--app-warning-text)" }}
                  />
                ) : (
                  <ShieldX
                    size={16}
                    style={{ color: "var(--app-text-tertiary)" }}
                  />
                )}
                {`${client.name} — ${t("mcp.oauth.manage")}`}
              </div>
            }
            open={oauthModalOpen}
            onCancel={() => setOauthModalOpen(false)}
            footer={
              <div style={{ textAlign: "right" }}>
                <Button onClick={() => setOauthModalOpen(false)}>
                  {t("common.close")}
                </Button>
              </div>
            }
            width={560}
          >
            <MCPOAuthSection
              url={client.url}
              clientKey={client.key}
              oauthEnabled
              currentOAuthStatus={oauthStatus}
              clientId={oauthClientId}
              scope={oauthScope}
              authEndpoint={oauthAuthEndpoint}
              tokenEndpoint={oauthTokenEndpoint}
              onClientIdChange={setOauthClientId}
              onScopeChange={setOauthScope}
              onAuthEndpointChange={setOauthAuthEndpoint}
              onTokenEndpointChange={setOauthTokenEndpoint}
              captureAccessError={captureAccessError}
              onAuthChanged={() => {
                onRefresh?.();
              }}
            />
          </Modal>
        </>
      )}
    </>
  );
});
