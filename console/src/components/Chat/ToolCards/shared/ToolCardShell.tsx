/**
 * ToolCardShell — universal wrapper for tool cards.
 *
 * Renders the compact `<details>/<summary>` layout used by ChatV2 tool
 * blocks: icon + label on a single line, expandable body underneath.
 *
 * When a tool is actively running (status === "calling"), a gear button
 * appears in the header. The gear button toggles an offload banner
 * below the card that lets users control background execution.
 *
 * During execution, clicking the card expands a metadata panel showing
 * tool name, call ID, and parameters.
 */

import React, {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import { Settings } from "lucide-react";
import type { ToolCallContent } from "./types";
import DefaultBlock from "./DefaultBlock";
import { formatRawToolValue } from "./rawToolDisplay";
import { stringifyResult } from "./utils";
import { useToolCallSessionId } from "./ToolCallSessionContext";
import { useToolCallControl } from "../../../../hooks/useToolCallControl";
import {
  getToolDisplayPreference,
  subscribeChatDisplayPreference,
} from "@/utils/chatDisplayPreference";
import { OffloadBanner } from "./ToolCallControlPopover";
import styles from "./toolCards.module.less";
import bannerStyles from "./offloadBanner.module.less";

export interface ToolCardShellProps {
  /** Full ToolCallContent (name, params, result, status). */
  content: ToolCallContent;
  /** Whether the parent message is still streaming. */
  isStreaming?: boolean;
  /** Icon element (antd icon). */
  icon: React.ReactNode;
  /** Human-readable title to show in the summary line. */
  title: string;
  /** Optional inline result shown after the title when status === done. */
  inlineResult?: string | null;
  /** Optional badge elements (line counts, diff counts). */
  badges?: React.ReactNode;
  /** Optional compact action rendered immediately after the title. */
  summaryAction?: React.ReactNode;
  /** Expandable body content. */
  children?: React.ReactNode;
  /** Open the tool details when its user-facing result should be visible. */
  defaultExpanded?: boolean;
}

const AUTO_POPUP_TOTAL_SECS = 30;

const ToolCardShell: React.FC<ToolCardShellProps> = ({
  content,
  isStreaming = false,
  icon,
  title,
  inlineResult,
  badges,
  summaryAction,
  children,
  defaultExpanded = false,
}) => {
  const { t } = useTranslation();
  const sessionId = useToolCallSessionId();
  const toolDisplayPreference = useSyncExternalStore(
    subscribeChatDisplayPreference,
    getToolDisplayPreference,
    () => "current",
  );
  const showRawInputOutput = toolDisplayPreference === "raw-input-output";
  const initiallyExpanded = showRawInputOutput ? false : defaultExpanded;
  // Lazy-mount the expandable body: children stay unmounted until the
  // <details> is first opened, so collapsed cards never pay the render
  // cost of heavy result blocks.
  const [expanded, setExpanded] = useState(initiallyExpanded);
  const [bodyMounted, setBodyMounted] = useState(initiallyExpanded);
  const handleToggle = useCallback(
    (e: React.SyntheticEvent<HTMLDetailsElement>) => {
      setExpanded(e.currentTarget.open);
      if (e.currentTarget.open) setBodyMounted(true);
    },
    [],
  );
  const inputProgress = content.inputProgress;
  const inputPreview = inputProgress
    ? `${inputProgress.truncated ? "…\n" : ""}${inputProgress.preview}`
    : "";
  useEffect(() => {
    if (initiallyExpanded) {
      setExpanded(true);
      setBodyMounted(true);
    }
  }, [initiallyExpanded]);

  // Before executionStarted the backend has no coordinator entry yet,
  // so lifecycle queries and offload controls must stay off.
  const isExecuting =
    content.status === "calling" &&
    !inputProgress &&
    !!content.executionStarted;

  const control = useToolCallControl(
    sessionId,
    content.id,
    isExecuting,
    content.name || title,
  );
  // Only calls the backend coordinator knows can be controlled.
  const showGear = isExecuting && !!sessionId && !control.recordMissing;
  const isLoading = content.status === "calling" && isStreaming;
  const isInterrupted =
    content.status === "interrupted" || !!content.interrupted;
  const isError = content.status === "error" && !isInterrupted;
  const errorText = isError ? stringifyResult(content.result) : "";
  const interruptionOutput =
    isInterrupted && bodyMounted
      ? typeof content.result === "string"
        ? content.result
        : JSON.stringify(content.result ?? null, null, 2)
      : "";

  const gearDotClass = useMemo(() => {
    if (!control.bannerVisible) return "";
    return `${bannerStyles.show}`;
  }, [control.bannerVisible]);

  const hasKillCountdown = control.killRemaining !== null;
  const staticMetadata = useMemo(() => {
    if (!content.params || Object.keys(content.params).length === 0)
      return null;
    const lines: string[] = [];
    if (content.id) lines.push(`tool_call_id: ${content.id}`);
    if (content.name) lines.push(`tool: ${content.name}`);
    for (const [k, v] of Object.entries(content.params)) {
      if (k === "timeout" && hasKillCountdown) continue;
      const val = typeof v === "string" ? v : JSON.stringify(v, null, 2);
      lines.push(`${k}: ${val}`);
    }
    return lines.join("\n");
    // control.killRemaining only gates whether to hide static "timeout" param;
    // coerce to boolean so the memo doesn't rerun every second.
  }, [content.id, content.name, content.params, hasKillCountdown]);

  const dynamicMetadata = useMemo(() => {
    const lines: string[] = [];
    if (control.offloadRemaining !== null) {
      lines.push(`offload_remaining: ${Math.ceil(control.offloadRemaining)}s`);
    }
    if (control.killRemaining !== null) {
      lines.push(`timeout: ${Math.ceil(control.killRemaining)}s`);
    }
    return lines.length > 0 ? lines.join("\n") : null;
  }, [control.offloadRemaining, control.killRemaining]);
  const showRaw = expanded && showRawInputOutput;
  const shouldFormatRaw = bodyMounted && showRaw;
  const rawInput = useMemo(
    () =>
      shouldFormatRaw
        ? formatRawToolValue(content.rawInput ?? content.params)
        : "",
    [content.params, content.rawInput, shouldFormatRaw],
  );
  const rawOutput = useMemo(
    () =>
      shouldFormatRaw && content.result !== undefined
        ? formatRawToolValue(content.result)
        : "",
    [content.result, shouldFormatRaw],
  );

  return (
    <div className={styles.toolCallContainer}>
      <details
        open={expanded}
        className={`${styles.toolCallCompact} ${
          isLoading ? styles.toolCallCompactLoading : ""
        } ${isError ? styles.toolCallCompactError : ""}`}
        onToggle={handleToggle}
      >
        <summary className={styles.toolCallCompactSummary}>
          {isLoading ? (
            <span key="spinner" className={styles.toolCallSpinner} />
          ) : (
            <span
              key="icon"
              className={`${styles.toolCallIcon} ${
                isError ? styles.toolCallIconError : styles.toolCallIconSuccess
              }`}
            >
              {icon}
            </span>
          )}
          <span className={styles.toolCallLabel} title={title}>
            {title}
            {isLoading && ` ${t("tool.loading")}`}
          </span>
          {isInterrupted && (
            <span className={styles.toolCallInterruptedLabel}>
              {t("tool.interrupted")}
            </span>
          )}
          {!isInterrupted && summaryAction}
          {!isLoading && !isError && !isInterrupted && badges}
          {!isInterrupted && inlineResult && (
            <span className={styles.toolCallInlineResult} title={inlineResult}>
              {inlineResult}
            </span>
          )}

          {showGear && (
            <button
              className={`${bannerStyles.gearBtn} ${
                control.bannerVisible ? bannerStyles.active : ""
              }`}
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                control.toggleBanner();
              }}
              title={t("tool.control.manage")}
            >
              <Settings size={14} aria-hidden />
              <div className={`${bannerStyles.gearDot} ${gearDotClass}`} />
            </button>
          )}
        </summary>

        {bodyMounted &&
          (showRawInputOutput ? (
            <>
              <DefaultBlock title="Input" content={rawInput} />
              {content.result !== undefined && (
                <DefaultBlock title="Output" content={rawOutput} />
              )}
            </>
          ) : isInterrupted ? (
            <>
              <p className={styles.toolCallInterruption}>
                {t("tool.interruptedDescription")}
              </p>
              <DefaultBlock
                title="Input"
                content={JSON.stringify(content.params, null, 2)}
              />
              {content.result != null && interruptionOutput && (
                <details className={styles.toolCallDiagnostics}>
                  <summary>{t("tool.interruptedOutput")}</summary>
                  <DefaultBlock
                    title="Output"
                    content={interruptionOutput}
                    language="text"
                  />
                </details>
              )}
            </>
          ) : isError ? (
            <>
              <DefaultBlock
                title="Input"
                content={JSON.stringify(content.params, null, 2)}
              />
              {content.interrupted && (
                <DefaultBlock
                  title={t("tool.interruptedTitle")}
                  content={t("tool.interrupted")}
                />
              )}
              {errorText && <DefaultBlock title="Error" content={errorText} />}
            </>
          ) : (
            <>
              {isLoading && inputPreview && (
                <DefaultBlock
                  title={t("tool.rawInputPreview")}
                  content={inputPreview}
                />
              )}
              {isLoading && (staticMetadata || dynamicMetadata) && (
                <div className={styles.toolCallMetadata}>
                  {staticMetadata && (
                    <DefaultBlock title="Parameters" content={staticMetadata} />
                  )}
                  {dynamicMetadata && (
                    <DefaultBlock title="Runtime" content={dynamicMetadata} />
                  )}
                </div>
              )}
              {children}
            </>
          ))}
      </details>

      {control.bannerVisible && showGear && (
        <OffloadBanner
          sessionId={sessionId}
          toolCallId={content.id}
          toolName={content.name || title}
          offloadRemaining={control.offloadRemaining}
          killRemaining={control.killRemaining}
          totalSeconds={AUTO_POPUP_TOTAL_SECS}
          defaultPolicy={control.defaultPolicy}
          maxInternalTimeoutSecs={control.maxInternalTimeoutSecs}
          elapsed={control.elapsed}
          onClose={control.closeBanner}
          onUpdateRemaining={control.updateRemaining}
        />
      )}
    </div>
  );
};

export default ToolCardShell;
