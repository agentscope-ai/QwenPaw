import { createPortal } from "react-dom";
import { Mic, Square, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { agentApi } from "../../../../api/modules/agent";
import { useUploadLimitStore } from "../../../../stores/uploadLimitStore";
import type { ConversationScope } from "../../../conversation-host/activityGate";
import {
  browserRecognitionConstructor,
  createSpeechInput,
  type SpeechSnapshot,
} from "../../runtime/speech";

function isDialogShortcut(target: EventTarget | null) {
  if (!(target instanceof Element)) return false;
  if (target.closest('dialog, [role="dialog"], [role="alertdialog"]'))
    return true;
  // rc-drawer focuses the outer wrapper. Its Tab sentinels are siblings
  // of the dialog, so checking only dialog ancestors misses both cases.
  const wrapper = target.matches("[data-sentinel]")
    ? target.parentElement
    : target;
  return (
    wrapper?.matches('[tabindex="-1"]') &&
    !!wrapper.querySelector('[aria-modal="true"]')
  );
}

export function ConversationSpeechInput({
  className,
  scope,
  disabled,
  onText,
  onBusy,
  mode: requestedMode,
  compact = false,
  feedbackTarget,
}: {
  className?: string;
  compact?: boolean;
  feedbackTarget?: HTMLElement | null;
  scope: ConversationScope;
  disabled: boolean;
  onText(text: string): void;
  onBusy(busy: boolean): void;
  mode?: "server" | "browser";
}) {
  const { t, i18n } = useTranslation();
  const [mode, setMode] = useState<"server" | "browser" | undefined>(
    requestedMode === "browser" && !browserRecognitionConstructor()
      ? undefined
      : requestedMode,
  );
  const [snapshot, setSnapshot] = useState<SpeechSnapshot>({ phase: "idle" });
  const owner = useRef<ReturnType<typeof createSpeechInput>>();
  const latest = useRef({ disabled, onText, onBusy });
  latest.current = { disabled, onText, onBusy };
  useEffect(() => {
    if (requestedMode) {
      setMode(
        requestedMode === "browser" && !browserRecognitionConstructor()
          ? undefined
          : requestedMode,
      );
      return;
    }
    let current = true;
    const fallback = () => {
      if (current && browserRecognitionConstructor()) setMode("browser");
    };
    void agentApi
      .getTranscriptionProviderType()
      .then((config) => {
        if (!current) return;
        if (config.transcription_provider_type !== "disabled")
          setMode("server");
        else fallback();
      })
      .catch(fallback);
    return () => {
      current = false;
    };
  }, [requestedMode]);
  useLayoutEffect(() => {
    if (!mode) return;
    const speech = createSpeechInput({
      scope: { agentId: scope.agentId, chatId: scope.chatId },
      mode,
      language: i18n.language.startsWith("zh") ? "zh-CN" : i18n.language,
      maxBytes: () => {
        const maximum = useUploadLimitStore.getState().uploadMaxSizeMb;
        return maximum === null ? undefined : maximum * 1024 * 1024;
      },
      onText: (text) => latest.current.onText(text),
    });
    owner.current = speech;
    const changed = () => {
      const next = speech.getSnapshot();
      latest.current.onBusy(next.phase !== "idle");
      setSnapshot(next);
    };
    const unsubscribe = speech.subscribe(changed);
    changed();
    const toggle = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.repeat ||
        event.keyCode === 229 ||
        event.isComposing ||
        event.altKey ||
        !(event.ctrlKey || event.metaKey) ||
        !event.shiftKey ||
        event.key.toLowerCase() !== "m" ||
        isDialogShortcut(event.target)
      )
        return;
      const phase = speech.getSnapshot().phase;
      if (phase === "idle" && latest.current.disabled) return;
      event.preventDefault();
      if (phase === "idle") void speech.start();
      else if (phase === "recording") speech.stop();
      else speech.cancel();
    };
    document.addEventListener("keydown", toggle);
    return () => {
      document.removeEventListener("keydown", toggle);
      unsubscribe();
      speech.dispose();
      latest.current.onBusy(false);
      if (owner.current === speech) owner.current = undefined;
    };
  }, [mode, scope.agentId, scope.chatId, i18n.language]);
  if (!mode) return null;
  const busy = snapshot.phase !== "idle";
  const { failure, durationLimitSeconds } = snapshot;
  const recording = snapshot.phase === "recording";
  const cancelLabel = t("chat.speech.cancel", "取消语音输入");
  const label = recording
    ? t("chat.speech.stop", "结束录音并转写")
    : busy
    ? cancelLabel
    : t("chat.speech.start", "语音输入");
  const feedback = (
    <>
      {durationLimitSeconds && (
        <span role="status">
          {t("chat.speech.recordingTooLong", { limit: durationLimitSeconds })}
        </span>
      )}
      {failure && (
        <span role="alert">
          {failure.kind === "fileTooLarge"
            ? failure.limit === undefined
              ? t("chat.speech.recordingTooLarge")
              : t("chat.speech.fileTooLarge", {
                  size: (failure.size / 1024 / 1024).toFixed(1),
                  limit: failure.limit / 1024 / 1024,
                })
            : t(`chat.speech.${failure.kind}`)}
        </span>
      )}
    </>
  );
  const progress = busy && (
    <span role="status">
      {snapshot.phase === "acquiring"
        ? t("chat.speech.acquiring", "等待麦克风授权")
        : snapshot.phase === "recording"
        ? t("chat.speech.recording", "录音中")
        : t("chat.speech.transcribing", "转写中")}
    </span>
  );
  const progressInFeedback = compact && feedbackTarget;
  return (
    <div className={className}>
      <button
        type="button"
        aria-label={label}
        title={busy ? label : t("chat.speech.startRecording")}
        aria-keyshortcuts="Control+Shift+M Meta+Shift+M"
        disabled={!busy && disabled}
        onClick={() => {
          if (snapshot.phase === "recording") owner.current?.stop();
          else if (!busy && !disabled) void owner.current?.start();
          else owner.current?.cancel();
        }}
      >
        {!busy ? (
          <Mic size={18} aria-hidden="true" />
        ) : !compact ? (
          label
        ) : recording ? (
          <Square size={14} fill="currentColor" aria-hidden="true" />
        ) : (
          <X size={18} aria-hidden="true" />
        )}
      </button>
      {!progressInFeedback && progress}
      {recording && (
        <button
          type="button"
          aria-label={cancelLabel}
          title={cancelLabel}
          onClick={() => owner.current?.cancel()}
        >
          {compact ? <X size={18} aria-hidden="true" /> : cancelLabel}
        </button>
      )}
      {feedbackTarget
        ? createPortal(
            <>
              {progressInFeedback && progress}
              {feedback}
            </>,
            feedbackTarget,
          )
        : feedback}
    </div>
  );
}
