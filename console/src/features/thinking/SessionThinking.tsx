import { ModelPickerPopover } from "../../pages/Chat/ModelSelector/ModelPickerPopover";
import { useEffect, useRef, useState } from "react";
import { Spin, Tooltip } from "antd";
import { ChevronDown, ArrowLeft, RotateCcw, Plug } from "lucide-react";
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
import { ProviderIcon } from "../../pages/Settings/Models/components/ProviderIconComponent";
import { useTurnUsageStore } from "../../pages/Chat/turnUsageStore";
import {
  enqueueSessionThinkingWrite,
  sessionThinkingScope,
  waitForSessionThinkingWrites,
} from "./sessionThinkingWrites";
import styles from "./thinking.module.less";

export function SessionThinking({
  agentId,
  sessionId,
  chatId,
  compact = false,
  onDecisionConfiguredChange,
}: {
  agentId: string;
  sessionId: string;
  chatId?: string | null;
  compact?: boolean;
  onDecisionConfiguredChange?: (configured: boolean | undefined) => void;
}) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [resolved, setResolved] = useState<{
    agentId: string;
    identity: string | null;
    view: ThinkingView;
  }>();
  const [open, setOpen] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [preview, setPreview] = useState<ThinkingPreference>();
  const [busy, setBusy] = useState(true);
  const [saving, setSaving] = useState(false);
  const generation = useRef(0);
  const previewRevision = useRef(0);
  const revision = useRef(0);
  const identity = JSON.stringify([agentId, sessionId, chatId ?? null]);
  // Only the current chat can supply editable settings. Keep the last
  // same-agent result for the trigger alone while its replacement loads.
  const view = resolved?.identity === identity ? resolved.view : undefined;
  const trigger = resolved?.agentId === agentId ? resolved.view : undefined;
  const pending = !view && (busy || !!resolved);
  function setView(next: ThinkingView) {
    setResolved({ agentId, identity, view: next });
  }
  const scope = sessionThinkingScope(agentId, sessionId, chatId);
  const identityRef = useRef(identity);
  identityRef.current = identity;
  useEffect(() => {
    generation.current += 1;
    onDecisionConfiguredChange?.(undefined);
    setOpen(false);
    setChoosing(false);
    setResolved((last) =>
      last?.agentId === agentId ? { ...last, identity: null } : undefined,
    );
    setPreview(undefined);
    setBusy(false);
    setSaving(false);
    revision.current += 1;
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
  }, [agentId, identity, onDecisionConfiguredChange]);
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
        setResolved((last) => (last?.identity === identity ? last : undefined));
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
    setBusy(true);
    try {
      await resetSessionModel(agentId, { sessionId, chatId });
      if (identityRef.current !== identity) return;
      setChoosing(false);
      await load();
      window.dispatchEvent(new Event("session-model-changed"));
    } catch (error) {
      if (identityRef.current === identity) message.error(String(error));
    } finally {
      if (identityRef.current === identity) setBusy(false);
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
  const triggerValue = view ? displayedValue : trigger?.value;
  const display =
    triggerValue?.level === "inherit" ? trigger?.effective : triggerValue;
  const modelLabel =
    trigger?.model_name ||
    (trigger?.provider_id !== "hub-managed" ? trigger?.model : undefined) ||
    (pending ? t("common.loading") : t("modelSelector.selectModel"));
  const showPicker = choosing || !view?.model;
  return (
    <ModelPickerPopover
      picker={showPicker}
      open={open && !pending}
      onOpenChange={(next) => {
        if (next && pending) return;
        setOpen(next);
        if (!next) {
          setChoosing(false);
          if (!saving) setPreview(undefined);
        }
        if (next) void load();
      }}
      content={
        <div className={showPicker ? styles.picker : styles.popover}>
          {showPicker ? (
            <>
              {(view?.model || canReset) && (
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
      }
    >
      <button
        type="button"
        className={`${styles.trigger} ${compact ? styles.triggerCompact : ""}`}
        aria-expanded={open && !pending}
        aria-busy={pending}
        disabled={pending}
        aria-label={t("thinkingControl.title")}
        title={pending ? t("common.loading") : compact ? modelLabel : undefined}
      >
        {trigger?.provider_id && (
          <ProviderIcon providerId={trigger.provider_id} size={16} />
        )}
        {(!trigger?.provider_id || !trigger.model) && (
          <Plug size={16} aria-hidden="true" />
        )}
        {!compact && (
          <>
            <span
              data-composer-collapse-content
              className={pending && !trigger ? styles.loadingLabel : undefined}
            >
              {modelLabel}
            </span>
            {trigger?.model && display && display.level !== "inherit" && (
              <span data-composer-collapse-content>
                <ThinkingIndicator control={trigger.control} value={display} />
              </span>
            )}
            <ChevronDown data-composer-collapse-content size={12} />
          </>
        )}
      </button>
    </ModelPickerPopover>
  );
}
