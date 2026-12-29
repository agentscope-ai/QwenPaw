import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { useAutoSave } from "@/hooks/useAutoSave";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { Button, Empty } from "@agentscope-ai/design";
import { useMemoizedFn } from "ahooks";
import { Spin } from "antd";
import { useTranslation } from "react-i18next";
import { parseErrorDetail } from "../../../../utils/error";
import api from "../../../../api";
import { useAppMessage } from "../../../../hooks/useAppMessage";
import type {
  MCPAccessEffect,
  MCPAccessPolicy,
  MCPAccessPrincipalOption,
  MCPAccessRule,
  MCPClientInfo,
  MCPToolAccessOverride,
  MCPToolInfo,
} from "../../../../api/types";
import {
  addClientRule,
  addToolRule,
  buildMCPAccessToolGroups,
  findMCPAccessPolicyWarning,
  getMCPChannelSourceValues,
  MCP_CHANNEL_SOURCE_VALUES,
  normalizeMCPAccessPolicy,
  removeClientRule,
  removeToolRule,
  upsertClientRule,
  upsertToolDefault,
  upsertToolRule,
  validateMCPAccessPolicy,
} from "../accessPolicy";
import styles from "../index.module.less";
import { MCPAccessClientPanel } from "./MCPAccessClientPanel";
import { MCPAccessToolPanel } from "./MCPAccessToolPanel";

interface MCPAccessModalProps {
  client: MCPClientInfo;
  open: boolean;
  onRefreshConnection?: (client: MCPClientInfo) => Promise<void>;
  onReconnect?: (key: string) => Promise<MCPClientInfo["connection_status"]>;
  onClose: () => void;
  afterClose?: () => void;
  captureAccessError?: (key?: string) => (error: unknown) => void;
  onSave: (policy: MCPAccessPolicy) => Promise<boolean>;
}

export const MCPAccessModal: React.FC<MCPAccessModalProps> = ({
  client,
  open,
  onRefreshConnection,
  onReconnect,
  onClose,
  afterClose,
  captureAccessError,
  onSave,
}) => {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const panel = useRef<HTMLDivElement>(null);
  const retryFocus = useRef<HTMLElement | null>(null);
  React.useLayoutEffect(() => {
    if (!open) retryFocus.current = null;
    if (retryFocus.current && !retryFocus.current.isConnected) {
      retryFocus.current = null;
      if (document.activeElement === document.body)
        panel.current?.focus({ preventScroll: true });
    }
  });

  const [policy, setPolicy] = useState<MCPAccessPolicy | null>(null);
  const [tools, setTools] = useState<MCPToolInfo[]>([]);
  const [principalOptions, setPrincipalOptions] = useState<
    MCPAccessPrincipalOption[]
  >([]);
  const [channelSourceValues, setChannelSourceValues] = useState<string[]>([
    ...MCP_CHANNEL_SOURCE_VALUES,
  ]);
  const [loading, setLoading] = useState(false);
  const [, setSaving] = useState(false);
  const [toolsError, setToolsError] = useState("");
  const [retryGeneration, setRetryGeneration] = useState(0);
  const [loadingTools, setLoadingTools] = useState(false);
  const [initialPolicySignature, setInitialPolicySignature] = useState("");

  // A list refresh can replace the callback without changing this editor.
  const beginRead = useMemoizedFn((key?: string) => captureAccessError?.(key));

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      setPrincipalOptions([]);
      setChannelSourceValues([...MCP_CHANNEL_SOURCE_VALUES]);
      const reportPolicy = beginRead(client.key);
      try {
        const [savedPolicy, availableChannelValues] = await Promise.all([
          api.getMCPPolicy(client.key),
          api.listChannelTypes().catch(() => []),
        ]);
        if (!cancelled) {
          const normalized = normalizeMCPAccessPolicy(savedPolicy);
          setPolicy(normalized);
          setInitialPolicySignature(policySignature(normalized));
          setChannelSourceValues(
            getMCPChannelSourceValues(normalized, availableChannelValues),
          );
        }

        if (cancelled) return;
        const reportPrincipals = beginRead();
        try {
          const principals = await api.listMCPAccessPrincipals();
          if (!cancelled) {
            setPrincipalOptions(principals);
          }
        } catch (error) {
          reportPrincipals?.(error);
          if (!cancelled) {
            setPrincipalOptions([]);
          }
        }
      } catch (error) {
        reportPolicy?.(error);
        if (!cancelled) {
          setPolicy(null);
          setInitialPolicySignature("");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, [open, client.key, beginRead]);

  const status = client.connection_status;
  const connecting = status === "connecting";
  const failed = status === "failed";
  const previousStatus = useRef(status);
  useEffect(() => {
    // Startup can finish between a timed-out tools request and the status read.
    if (
      open &&
      previousStatus.current === "inactive" &&
      status === "active" &&
      toolsError
    ) {
      setRetryGeneration((value) => value + 1);
    }
    previousStatus.current = open ? status : undefined;
  }, [open, status, toolsError]);

  // Listing tools starts a dormant workspace. Sync after that request so
  // the inactive-to-active transition does not fetch tools twice.
  const syncAfterStartup = useMemoizedFn(() => {
    if (client.connection_status === "inactive") {
      void onRefreshConnection?.(client);
    }
  });
  useEffect(() => {
    if (!open) return;
    setTools([]);
    setToolsError("");
    setLoadingTools(false);
    if (!client.enabled || connecting || failed) return;
    setLoadingTools(true);
    let cancelled = false;
    const reportTools = beginRead(client.key);
    api.listMCPTools(client.key).then(
      (items) => {
        if (cancelled) return;
        setTools(items);
        setLoadingTools(false);
        syncAfterStartup();
      },
      (error: unknown) => {
        reportTools?.(error);
        if (cancelled) return;
        setLoadingTools(false);
        syncAfterStartup();
        const detail = parseErrorDetail(error);
        setToolsError(
          typeof detail === "string"
            ? detail
            : (error instanceof Error && error.message) ||
                t("mcp.toolsLoadError"),
        );
      },
    );
    return () => {
      cancelled = true;
    };
  }, [
    open,
    client.key,
    client.enabled,
    connecting,
    failed,
    syncAfterStartup,
    retryGeneration,
    beginRead,
    t,
  ]);

  const toolsMessage = !client.enabled
    ? t("mcp.access.disabledTools")
    : failed
    ? t(`mcp.connection.${client.connection_error || status}`)
    : toolsError;

  const groups = useMemo(
    () => (policy ? buildMCPAccessToolGroups(tools, policy) : []),
    [tools, policy],
  );
  const isDirty = useMemo(
    () => Boolean(policy && policySignature(policy) !== initialPolicySignature),
    [policy, initialPolicySignature],
  );

  const effectLabel = (effect: MCPAccessEffect) =>
    t(`mcp.access.effect.${effect}`);

  const setDefaultEffect = (effect: MCPAccessEffect) => {
    setPolicy((prev) =>
      prev
        ? {
            ...prev,
            default_effect: effect,
          }
        : prev,
    );
  };

  const updateClientRule = (
    rule: MCPAccessRule,
    patch: Partial<MCPAccessRule>,
  ) => {
    const nextRule = withRuleDefaults(rule, patch);
    setPolicy((prev) =>
      prev
        ? upsertClientRule(prev, nextRule, {
            source_type: rule.source_type,
            source_value: rule.source_value,
            subject_type: rule.subject_type,
            subject_value: rule.subject_value,
          })
        : prev,
    );
  };

  const updateRule = (
    rule: MCPToolAccessOverride,
    patch: Partial<MCPAccessRule>,
  ) => {
    const nextRule = withRuleDefaults(rule, patch);
    setPolicy((prev) =>
      prev
        ? upsertToolRule(prev, nextRule, {
            tool_name: rule.tool_name,
            source_type: rule.source_type,
            source_value: rule.source_value,
            subject_type: rule.subject_type,
            subject_value: rule.subject_value,
          })
        : prev,
    );
  };

  const handleSave = async () => {
    if (!policy) return false;
    const validationError = validateMCPAccessPolicy(policy);
    if (validationError) {
      message.error(t(`mcp.access.validation.${validationError.reason}`));
      return false;
    }
    const validationWarning = findMCPAccessPolicyWarning(
      policy,
      principalOptions,
    );
    if (validationWarning) {
      message.warning(t(`mcp.access.validation.${validationWarning.reason}`));
    }
    setSaving(true);
    try {
      const ok = await onSave(policy);
      if (ok) {
        setInitialPolicySignature(policySignature(policy));
      }
      return ok;
    } finally {
      setSaving(false);
    }
  };

  const { schedule, requestClose } = useAutoSave(handleSave);
  useEffect(() => {
    if (open && !loading && isDirty) schedule();
  }, [open, loading, isDirty, policy, schedule]);
  const handleClose = () => {
    void requestClose(onClose);
  };

  return (
    <Modal
      title={`${client.name} - ${t("mcp.tools")}`}
      open={open}
      onCancel={handleClose}
      afterClose={afterClose}
      width="min(1040px, calc(100vw - 32px))"
      footer={null}
    >
      {loading && !policy ? (
        <div className={styles.toolsLoading}>
          <Spin />
        </div>
      ) : policy ? (
        <div
          className={styles.accessModalBody}
          ref={panel}
          tabIndex={-1}
          role="group"
          aria-label={t("mcp.tools")}
        >
          <MCPAccessClientPanel
            policy={policy}
            principalOptions={principalOptions}
            channelSourceValues={channelSourceValues}
            setDefaultEffect={setDefaultEffect}
            addClientAccessRule={() =>
              setPolicy((prev) => (prev ? addClientRule(prev) : prev))
            }
            updateClientRule={updateClientRule}
            setClientRuleEffect={(rule, effect) =>
              setPolicy((prev) =>
                prev ? upsertClientRule(prev, { ...rule, effect }) : prev,
              )
            }
            deleteClientRule={(rule) =>
              setPolicy((prev) => (prev ? removeClientRule(prev, rule) : prev))
            }
            effectLabel={effectLabel}
          />

          {connecting || loadingTools ? (
            <div className={styles.toolsLoading} role="status">
              <Spin size="small" />{" "}
              {connecting && t("mcp.connection.connecting")}
            </div>
          ) : toolsMessage ? (
            <div className={styles.toolsError} role="alert">
              {toolsMessage}
              {client.enabled && onReconnect && (
                <Button
                  type="link"
                  onFocus={(event) => {
                    retryFocus.current = event.currentTarget;
                  }}
                  onBlur={() => {
                    retryFocus.current = null;
                  }}
                  onClick={async () => {
                    const next = await onReconnect(client.key);
                    if (status === "active" && next === "active") {
                      setRetryGeneration((value) => value + 1);
                    }
                  }}
                >
                  {t("mcp.connection.retry")}
                </Button>
              )}
            </div>
          ) : null}

          {groups.length === 0 ? (
            !connecting &&
            !loadingTools &&
            !toolsMessage && <Empty description={t("mcp.noTools")} />
          ) : (
            <MCPAccessToolPanel
              groups={groups}
              principalOptions={principalOptions}
              channelSourceValues={channelSourceValues}
              setToolDefaultEffect={(toolName, effect) =>
                setPolicy((prev) =>
                  prev ? upsertToolDefault(prev, toolName, effect) : prev,
                )
              }
              addRule={(toolName) =>
                setPolicy((prev) => (prev ? addToolRule(prev, toolName) : prev))
              }
              updateRule={updateRule}
              setRuleEffect={(rule, effect) =>
                setPolicy((prev) =>
                  prev ? upsertToolRule(prev, { ...rule, effect }) : prev,
                )
              }
              deleteRule={(rule) =>
                setPolicy((prev) => (prev ? removeToolRule(prev, rule) : prev))
              }
              effectLabel={effectLabel}
            />
          )}
        </div>
      ) : (
        <div className={styles.toolsError}>{t("mcp.access.loadError")}</div>
      )}
    </Modal>
  );
};

function withRuleDefaults<Rule extends MCPAccessRule>(
  rule: Rule,
  patch: Partial<MCPAccessRule>,
): Rule {
  const nextRule = { ...rule, ...patch };
  if (patch.subject_type) {
    nextRule.subject_value = "";
  }
  if (
    (patch.source_type !== undefined || patch.source_value !== undefined) &&
    patch.subject_value === undefined &&
    nextRule.subject_type === "user"
  ) {
    nextRule.subject_value = "";
  }
  return nextRule;
}

function policySignature(policy: MCPAccessPolicy): string {
  return JSON.stringify(normalizeMCPAccessPolicy(policy));
}
