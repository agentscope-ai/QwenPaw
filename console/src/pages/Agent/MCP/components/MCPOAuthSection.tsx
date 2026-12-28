import React, { useState, useCallback, useEffect, useRef } from "react";
import { Button, Input, Tooltip } from "@agentscope-ai/design";
import { Popconfirm, Switch } from "antd";
import {
  ShieldCheck,
  ShieldX,
  ShieldAlert,
  KeyRound,
  Unlink,
  ExternalLink,
  Info,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { parseErrorDetail } from "../../../../utils/error";
import { isOAuthExpired } from "../oauthStatus";
import api from "../../../../api";
import type { MCPClientOAuthStatus } from "../../../../api/types";
import { openExternalLink } from "../../../../utils/openExternalLink";

interface MCPOAuthSectionProps {
  /** MCP server URL — used for OAuth discovery */
  url: string;
  /** Client key (must already exist for re-auth; leave blank for new client) */
  clientKey?: string;
  /** Called when OAuth auth state changes (authorized or revoked) */
  onAuthChanged?: () => void;
  captureAccessError?: (key?: string) => (error: unknown) => void;
  /** Whether this section is inside the "create" modal (no clientKey yet) */
  isNewClient?: boolean;
  /** Current OAuth status from the server (for existing clients) */
  currentOAuthStatus?: MCPClientOAuthStatus | null;
  /** Whether OAuth is toggled on */
  oauthEnabled?: boolean;
  /** External OAuth params controlled by parent */
  clientId?: string;
  scope?: string;
  authEndpoint?: string;
  tokenEndpoint?: string;
  onClientIdChange?: (v: string) => void;
  onScopeChange?: (v: string) => void;
  onAuthEndpointChange?: (v: string) => void;
  onTokenEndpointChange?: (v: string) => void;
}

type OAuthPhase =
  | "idle"
  | "starting"
  | "waiting"
  | "success"
  | "error"
  | "revoking";

export const MCPOAuthSection: React.FC<MCPOAuthSectionProps> = ({
  url,
  clientKey,
  onAuthChanged,
  captureAccessError,
  isNewClient = false,
  currentOAuthStatus,
  oauthEnabled = false,
  clientId = "",
  scope = "",
  authEndpoint = "",
  tokenEndpoint = "",
  onClientIdChange,
  onScopeChange,
  onAuthEndpointChange,
  onTokenEndpointChange,
}) => {
  const { t } = useTranslation();

  const [phase, setPhase] = useState<OAuthPhase>("idle");
  const [sessionId, setSessionId] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const requestGeneration = useRef(0);

  useEffect(() => {
    setPhase("idle");
    setSessionId("");
    return () => {
      requestGeneration.current += 1;
    };
  }, [clientKey]);

  // Poll backend every 2s when waiting, for existing clients
  useEffect(() => {
    if (phase !== "waiting" || !clientKey || !sessionId) return;
    let active = true;
    let settled = false;
    const timer = setInterval(async () => {
      const reportClient = captureAccessError?.(clientKey);
      const reportSession = captureAccessError?.();
      try {
        const st = await api.getOAuthStatus(clientKey, sessionId);
        if (!active || settled) return;
        if (st.attempt_status === "succeeded") {
          settled = true;
          setPhase("success");
          onAuthChanged?.();
        } else if (
          st.attempt_status === "failed" ||
          st.attempt_status === "expired"
        ) {
          settled = true;
          setPhase("error");
          setErrorMsg(t("mcp.oauth.attemptFailed"));
        }
      } catch (error) {
        // A missing OAuth session does not mean the client disappeared.
        const detail: unknown = parseErrorDetail(error);
        if (detail === "MCP client '" + clientKey + "' not found")
          reportClient?.(error);
        else if (active && !settled) reportSession?.(error);
      }
    }, 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [phase, clientKey, sessionId, onAuthChanged, captureAccessError, t]);

  // Determine combined authorized state
  const isAuthorized =
    phase === "success" ||
    (!isNewClient &&
      phase === "idle" &&
      currentOAuthStatus?.authorized === true);

  const isExpired =
    !isNewClient && phase === "idle" && isOAuthExpired(currentOAuthStatus);

  // A past deadline alone does not grant revocation.
  const isRevoking = phase === "revoking";
  const canRevoke =
    isAuthorized ||
    isRevoking ||
    (!isNewClient && currentOAuthStatus?.can_revoke);

  const handleStartOAuth = useCallback(async () => {
    if (!url.trim()) {
      setErrorMsg(t("mcp.oauth.noUrl"));
      return;
    }
    if (!clientKey) {
      setErrorMsg(t("mcp.oauth.noClientKey"));
      return;
    }

    setPhase("starting");
    setSessionId("");
    setErrorMsg("");
    const generation = ++requestGeneration.current;

    const report = captureAccessError?.(clientKey);
    try {
      const resp = await api.startOAuth(clientKey, {
        url,
        scope,
        client_id: clientId,
        auth_endpoint: authEndpoint,
        token_endpoint: tokenEndpoint,
      });

      if (generation !== requestGeneration.current) return;
      setSessionId(resp.session_id);
      setPhase("waiting");
      openExternalLink(resp.auth_url, "_blank", "popup,width=600,height=700");
      // The existing useEffect polls backend every 2s while phase === "waiting"
    } catch (err: unknown) {
      report?.(err);
      if (generation !== requestGeneration.current) return;
      const msg =
        err instanceof Error ? err.message : t("mcp.oauth.startFailed");
      if (
        msg.includes("authorization server") ||
        msg.includes("auth_endpoint")
      ) {
        setShowAdvanced(true);
      }
      setPhase("error");
      setErrorMsg(msg);
    }
  }, [
    url,
    clientKey,
    scope,
    clientId,
    authEndpoint,
    tokenEndpoint,
    captureAccessError,
    t,
  ]);

  const handleRevoke = useCallback(async () => {
    if (!clientKey) return;
    setErrorMsg("");
    setPhase("revoking");
    const generation = ++requestGeneration.current;
    const report = captureAccessError?.(clientKey);
    try {
      await api.revokeOAuth(clientKey);
      if (generation !== requestGeneration.current) return;
      setPhase("idle");
      onAuthChanged?.();
    } catch (error) {
      report?.(error);
      if (generation !== requestGeneration.current) return;
      setPhase("idle");
      setErrorMsg(t("mcp.oauth.failed"));
    }
  }, [clientKey, onAuthChanged, captureAccessError, t]);

  if (!oauthEnabled) {
    return null;
  }

  return (
    <div style={sectionStyle}>
      {/* Status badge */}
      <div style={statusRowStyle}>
        {isExpired ? (
          <OAuthBadge
            icon={<ShieldAlert size={14} />}
            label={t("mcp.oauth.expired")}
            color="color-mix(in srgb, var(--app-warning-text) 45%, var(--app-text))"
            background="var(--app-warning-bg)"
          />
        ) : isAuthorized ? (
          <OAuthBadge
            icon={<ShieldCheck size={14} />}
            label={t("mcp.oauth.authorized")}
            color="#27ae60"
          />
        ) : phase === "waiting" ? (
          <OAuthBadge
            icon={<KeyRound size={14} />}
            label={t("mcp.oauth.waiting")}
            color="#2980b9"
          />
        ) : phase === "error" ? (
          <OAuthBadge
            icon={<ShieldX size={14} />}
            label={t("mcp.oauth.failed")}
            color="#c0392b"
          />
        ) : (
          <OAuthBadge
            icon={<ShieldX size={14} />}
            label={t("mcp.oauth.notAuthorized")}
            color="#7f8c8d"
          />
        )}

        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {canRevoke && clientKey && (
            <Popconfirm
              key={clientKey}
              title={t("confirmation.revokeMcpOAuth")}
              description={t("confirmation.revokeMcpOAuthHint")}
              onConfirm={handleRevoke}
              okText={t("confirmation.revokeMcpOAuth")}
              cancelText={t("common.cancel")}
              okButtonProps={{ danger: true }}
            >
              <Button size="small" danger loading={isRevoking}>
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 4,
                  }}
                >
                  <Unlink size={12} />
                  {t("confirmation.revokeMcpOAuth")}
                </span>
              </Button>
            </Popconfirm>
          )}
          <Button
            size="small"
            type={isAuthorized && !isExpired ? "default" : "primary"}
            onClick={handleStartOAuth}
            loading={phase === "starting" || phase === "waiting"}
            disabled={!url.trim()}
          >
            <span
              style={{ display: "inline-flex", alignItems: "center", gap: 4 }}
            >
              <ExternalLink size={12} />
              {isAuthorized && !isExpired
                ? t("mcp.oauth.reauthorize")
                : t("mcp.oauth.authorize")}
            </span>
          </Button>
        </div>
      </div>

      {errorMsg && <p style={errorStyle}>{errorMsg}</p>}

      {/* Advanced fields (client_id, scope, manual endpoints) */}
      <div
        style={{ marginTop: 8, cursor: "pointer", color: "#888", fontSize: 12 }}
        onClick={() => setShowAdvanced((v) => !v)}
      >
        <Info size={11} style={{ verticalAlign: "middle", marginRight: 4 }} />
        {showAdvanced
          ? t("mcp.oauth.hideAdvanced")
          : t("mcp.oauth.showAdvanced")}
      </div>

      {showAdvanced && (
        <div style={advancedStyle}>
          <label style={labelStyle}>{t("mcp.oauth.clientId")}</label>
          <Input
            size="small"
            placeholder={t("mcp.oauth.clientIdPlaceholder")}
            value={clientId}
            onChange={(e) => onClientIdChange?.(e.target.value)}
          />

          <label style={{ ...labelStyle, marginTop: 8 }}>
            {t("mcp.oauth.scope")}
          </label>
          <Input
            size="small"
            placeholder={t("mcp.oauth.scopePlaceholder")}
            value={scope}
            onChange={(e) => onScopeChange?.(e.target.value)}
          />

          <Tooltip title={t("mcp.oauth.endpointHint")}>
            <label style={{ ...labelStyle, marginTop: 8 }}>
              {t("mcp.oauth.authEndpoint")}
            </label>
          </Tooltip>
          <Input
            size="small"
            placeholder="https://auth.example.com/authorize"
            value={authEndpoint}
            onChange={(e) => onAuthEndpointChange?.(e.target.value)}
          />

          <label style={{ ...labelStyle, marginTop: 8 }}>
            {t("mcp.oauth.tokenEndpoint")}
          </label>
          <Input
            size="small"
            placeholder="https://auth.example.com/token"
            value={tokenEndpoint}
            onChange={(e) => onTokenEndpointChange?.(e.target.value)}
          />
        </div>
      )}
    </div>
  );
};

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

interface OAuthBadgeProps {
  icon: React.ReactNode;
  label: string;
  color: string;
  background?: string;
}

const OAuthBadge: React.FC<OAuthBadgeProps> = ({
  icon,
  label,
  color,
  background = badgeStyle.background,
}) => (
  <span style={{ ...badgeStyle, color, borderColor: color, background }}>
    {icon}
    <span style={{ marginLeft: 4 }}>{label}</span>
  </span>
);

// Toggle row shown in the parent form to enable/disable OAuth
interface OAuthToggleRowProps {
  enabled: boolean;
  onChange: (v: boolean) => void;
  label?: string;
}

export const OAuthToggleRow: React.FC<OAuthToggleRowProps> = ({
  enabled,
  onChange,
  label,
}) => {
  const { t } = useTranslation();
  return (
    <div style={toggleRowStyle}>
      <KeyRound size={14} style={{ color: "#888" }} />
      <span style={{ marginLeft: 6, fontSize: 13, color: "#555" }}>
        {label ?? t("mcp.oauth.enableOAuth")}
      </span>
      <Switch
        size="small"
        checked={enabled}
        onChange={onChange}
        style={{ marginLeft: "auto" }}
      />
    </div>
  );
};

// ---------------------------------------------------------------------------
// Inline styles (keeps JSX concise, avoids extra CSS module entries)
// ---------------------------------------------------------------------------

const sectionStyle: React.CSSProperties = {
  background: "#f8f9fa",
  border: "1px solid #e9ecef",
  borderRadius: 8,
  padding: "12px 14px",
  marginTop: 8,
};

const statusRowStyle: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  gap: 8,
};

const badgeStyle: React.CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  fontSize: 12,
  padding: "2px 8px",
  borderRadius: 12,
  border: "1px solid",
  background: "white",
};

const errorStyle: React.CSSProperties = {
  color: "#c0392b",
  fontSize: 12,
  marginTop: 6,
  marginBottom: 0,
};

const advancedStyle: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: 4,
  marginTop: 10,
  padding: "10px 12px",
  background: "white",
  borderRadius: 6,
  border: "1px solid #e9ecef",
};

const labelStyle: React.CSSProperties = {
  fontSize: 11,
  color: "#888",
  marginBottom: 2,
};

const toggleRowStyle: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  padding: "6px 0",
};
