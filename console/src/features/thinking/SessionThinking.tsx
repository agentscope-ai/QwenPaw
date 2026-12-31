import { useEffect, useRef, useState } from "react";
import { Spin, Tooltip } from "antd";
import { AlertTriangle, ArrowLeft, RotateCcw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "@/hooks/useAppMessage";
import { ThinkingIndicator } from "./ThinkingIndicator";
import { ThinkingControl } from "./ThinkingControl";
import {
  readPendingThinking,
  sessionThinkingApi,
  setPendingThinking,
} from "./sessionThinkingApi";
import type { ThinkingPreference, ThinkingView } from "./types";
import {
  readPendingModel,
  resetSessionModel,
} from "../session-settings/sessionModel";
import { isSessionModelChangedFor } from "../session-settings/sessionModelEvents";
import ModelSelector from "../../pages/Chat/ModelSelector";
import { useTurnUsageStore } from "../../pages/Chat/turnUsageStore";
import {
  enqueueSessionThinkingWrite,
  sessionThinkingScope,
  waitForSessionThinkingWrites,
} from "./sessionThinkingWrites";
import styles from "./thinking.module.less";

export interface SessionThinkingScope {
  agentId: string;
  sessionId: string;
  chatId?: string | null;
  onDecisionConfiguredChange?: (configured: boolean | undefined) => void;
}

export function useSessionThinking(
  {
    agentId,
    sessionId,
    chatId,
    onDecisionConfiguredChange,
  }: SessionThinkingScope,
  enabled: boolean,
) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [view, setView] = useState<ThinkingView | null>();
  const [choosing, setChoosing] = useState(false);
  const [preview, setPreview] = useState<ThinkingPreference>();
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const generation = useRef(0);
  const previewRevision = useRef(0);
  const revision = useRef(0);
  const identity = JSON.stringify([agentId, sessionId, chatId ?? null]);
  const scope = sessionThinkingScope(agentId, sessionId, chatId);
  const identityRef = useRef(identity);
  identityRef.current = identity;
  // Keep this chat's last confirmed model visible while switching back.
  useEffect(() => setView(undefined), [identity]);
  useEffect(() => {
    generation.current += 1;
    if (enabled) onDecisionConfiguredChange?.(undefined);
    setChoosing(false);
    setPreview(undefined);
    setBusy(true);
    setSaving(false);
    revision.current += 1;
    if (!enabled) return;
    void load();
    const refresh = (event: Event) => {
      if (isSessionModelChangedFor(event, { agentId, sessionId, chatId }))
        void load();
    };
    window.addEventListener("session-model-changed", refresh);
    return () => {
      generation.current += 1;
      revision.current += 1;
      window.removeEventListener("session-model-changed", refresh);
    };
  }, [identity, onDecisionConfiguredChange, enabled]);
  async function load() {
    const version = ++revision.current;
    setBusy(true);
    try {
      const pendingWrites = waitForSessionThinkingWrites(scope);
      if (pendingWrites) {
        await pendingWrites;
        if (identityRef.current !== identity || revision.current !== version)
          return;
      }
      const next = await sessionThinkingApi.get(agentId, chatId, sessionId);
      if (identityRef.current !== identity || revision.current !== version)
        return;
      if (!chatId || readPendingModel(agentId, sessionId))
        next.value =
          readPendingThinking(agentId, sessionId, next.model_key) ?? next.value;
      setPreview(undefined);
      setView(next);
      onDecisionConfiguredChange?.(next.decision_model_configured);
      useTurnUsageStore
        .getState()
        .setActiveMaxInputLength(next.effective_max_input_length ?? null);
    } catch (error) {
      if (identityRef.current === identity && revision.current === version) {
        setView((current) => current ?? null);
        message.error(String(error));
      }
    } finally {
      if (identityRef.current === identity && revision.current === version) {
        setBusy(false);
        setSaving(false);
      }
    }
  }
  function updatePreview(value: ThinkingPreference) {
    previewRevision.current += 1;
    setPreview(value);
  }
  async function save(value: ThinkingPreference) {
    if (!view || busy) return;
    updatePreview(value);
    const edit = previewRevision.current;
    const owner = generation.current;
    const version = ++revision.current;
    if (!chatId) {
      setPendingThinking(agentId, sessionId, value, view.model_key);
      setView({ ...view, value, reason: null });
      setPreview(undefined);
      return;
    }
    setSaving(true);
    try {
      const next = await enqueueSessionThinkingWrite(scope, async () => {
        const result = await sessionThinkingApi.set(
          agentId,
          chatId,
          value,
          view.model_key,
        );
        setPendingThinking(agentId, sessionId, null, view.model_key);
        return result;
      });
      if (generation.current === owner && identityRef.current === identity) {
        setView(next);
        onDecisionConfiguredChange?.(next.decision_model_configured);
      }
    } catch (error) {
      if (generation.current === owner && identityRef.current === identity)
        message.error(String(error));
    } finally {
      if (
        generation.current === owner &&
        identityRef.current === identity &&
        revision.current === version
      ) {
        setSaving(false);
        if (previewRevision.current === edit) setPreview(undefined);
      }
    }
  }
  const canReset =
    !!view &&
    (view.model_source === "session" || view.value.level !== "inherit");
  async function resetModel() {
    if (busy || saving || !canReset) return;
    const owner = generation.current;
    const current = () =>
      generation.current === owner && identityRef.current === identity;
    setBusy(true);
    try {
      await resetSessionModel(agentId, { sessionId, chatId });
      if (!current()) return;
      setChoosing(false);
      await load();
      if (current()) window.dispatchEvent(new Event("session-model-changed"));
    } catch (error) {
      if (current()) message.error(String(error));
    } finally {
      if (current()) setBusy(false);
    }
  }
  const resetModelButton = (
    <Tooltip title={t("thinkingControl.resetModel")}>
      <button
        type="button"
        className={styles.iconButton}
        aria-label={t("thinkingControl.resetModel")}
        disabled={busy || saving || !canReset}
        onClick={() => void resetModel()}
      >
        <RotateCcw size={15} />
      </button>
    </Tooltip>
  );
  const value = view?.value ?? { level: "inherit" as const };
  const displayedValue = preview ?? value;
  const display =
    displayedValue.level === "inherit"
      ? view?.effective ?? displayedValue
      : displayedValue;
  const isUnavailableOverride =
    view?.model_source === "session" && !view?.model;
  const modelLabel =
    view?.model_name ||
    (view?.provider_id !== "hub-managed" ? view?.model : undefined) ||
    (isUnavailableOverride
      ? t("thinkingControl.modelUnavailable")
      : t("modelSelector.selectModel"));
  // Mounting the full catalog also publishes a model change. Wait until the
  // active model lookup has finished before offering the empty-state picker.
  const showPicker = choosing || (view !== undefined && !view?.model);
  return {
    label: modelLabel,
    warning: isUnavailableOverride
      ? view.unavailable_reason || modelLabel
      : undefined,
    indicator:
      view?.model && display.level !== "inherit" ? (
        <ThinkingIndicator control={view.control} value={display} />
      ) : null,
    popover: {
      picker: showPicker,
      onOpenChange: (next: boolean) => {
        if (!next) {
          setChoosing(false);
          if (!saving) setPreview(undefined);
        }
        if (next) void load();
      },
      content: (
        <div className={showPicker ? styles.picker : styles.popover}>
          {showPicker ? (
            <>
              {isUnavailableOverride ? (
                <div className={styles.unavailableNotice} role="status">
                  <div className={styles.unavailableHeader}>
                    <AlertTriangle size={15} aria-hidden="true" />
                    <div className={styles.unavailableText}>
                      <div className={styles.unavailableTitle}>
                        {t("thinkingControl.unavailableOverrideTitle")}
                      </div>
                      {view?.unavailable_model && (
                        <div className={styles.unavailableModel}>
                          {view.unavailable_model}
                        </div>
                      )}
                      <div className={styles.unavailableReason}>
                        {view?.unavailable_reason ||
                          t("thinkingControl.unavailableOverrideHint")}
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    className={styles.unavailableReset}
                    disabled={busy || saving || !canReset}
                    onClick={() => void resetModel()}
                  >
                    <RotateCcw size={14} aria-hidden="true" />
                    <span>{t("thinkingControl.resetModel")}</span>
                  </button>
                </div>
              ) : (
                (view?.model || canReset) && (
                  <div className={styles.back}>
                    {view?.model && (
                      <button
                        type="button"
                        className={styles.iconButton}
                        aria-label={t("common.back")}
                        onClick={() => setChoosing(false)}
                      >
                        <ArrowLeft size={17} />
                      </button>
                    )}
                    {resetModelButton}
                  </div>
                )
              )}
              <ModelSelector
                embedded
                sessionId={sessionId}
                chatId={chatId}
                onSelected={() => {
                  setChoosing(false);
                  void load();
                }}
              />
            </>
          ) : (
            <Spin spinning={busy && !view}>
              {view?.model && (
                <ThinkingControl
                  control={view.control}
                  value={displayedValue}
                  effective={view.effective}
                  modelLabel={
                    view.model_name ||
                    (view.provider_id === "hub-managed"
                      ? undefined
                      : view.model) ||
                    t("modelSelector.selectModel")
                  }
                  resetAction={resetModelButton}
                  onChooseModel={() => setChoosing(true)}
                  onPreview={updatePreview}
                  onChange={(next) => void save(next)}
                  disabled={busy}
                />
              )}
            </Spin>
          )}
        </div>
      ),
    },
  };
}
