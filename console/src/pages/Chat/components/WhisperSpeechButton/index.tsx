import React, {
  useCallback,
  useRef,
  useState,
  forwardRef,
  useImperativeHandle,
  useEffect,
} from "react";
import { IconButton } from "@agentscope-ai/design";
import { Mic as SparkMicLine } from "lucide-react";
import { Tooltip, message } from "antd";
import { LoaderCircle as LoadingOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import { agentApi, TranscriptionError } from "@/api/modules/agent";
import { useUploadLimitStore } from "@/stores/uploadLimitStore";
import {
  conversationActivity,
  type ConversationScope,
} from "@/features/conversation-host/activityGate";

const MAX_RECORDING_DURATION_MS = 5 * 60 * 1000; // 5 minutes

export interface WhisperSpeechButtonRef {
  toggleRecording: () => void;
  isRecording: () => boolean;
  isLoading: () => boolean;
}

interface WhisperSpeechButtonProps {
  scope: ConversationScope;
  disabled?: boolean;
  onTranscription: (text: string) => void;
}

// Original recording icon animation from @agentscope-ai/chat
const SIZE = 1000;
const COUNT = 4;
const RECT_WIDTH = 140;
const RECT_RADIUS = RECT_WIDTH / 2;
const RECT_HEIGHT_MIN = 250;
const RECT_HEIGHT_MAX = 500;
const DURATION = 0.8;

const RecordingIcon: React.FC<{ className?: string }> = ({ className }) => (
  <svg
    viewBox={`0 0 ${SIZE} ${SIZE}`}
    xmlns="http://www.w3.org/2000/svg"
    className={className}
    style={{
      color: "var(--app-accent-text)",
      height: "1.2em",
      width: "1.2em",
      verticalAlign: "top",
    }}
  >
    <title>Speech Recording</title>
    {Array.from({ length: COUNT }).map((_, index) => {
      const dest = (SIZE - RECT_WIDTH * COUNT) / (COUNT - 1);
      const x = index * (dest + RECT_WIDTH);
      const yMin = SIZE / 2 - RECT_HEIGHT_MIN / 2;
      const yMax = SIZE / 2 - RECT_HEIGHT_MAX / 2;

      return (
        <rect
          fill="currentColor"
          rx={RECT_RADIUS}
          ry={RECT_RADIUS}
          height={RECT_HEIGHT_MIN}
          width={RECT_WIDTH}
          x={x}
          y={yMin}
          key={index}
        >
          <animate
            attributeName="height"
            values={`${RECT_HEIGHT_MIN}; ${RECT_HEIGHT_MAX}; ${RECT_HEIGHT_MIN}`}
            keyTimes="0; 0.5; 1"
            dur={`${DURATION}s`}
            begin={`${(DURATION / COUNT) * index}s`}
            repeatCount="indefinite"
          />
          <animate
            attributeName="y"
            values={`${yMin}; ${yMax}; ${yMin}`}
            keyTimes="0; 0.5; 1"
            dur={`${DURATION}s`}
            begin={`${(DURATION / COUNT) * index}s`}
            repeatCount="indefinite"
          />
        </rect>
      );
    })}
  </svg>
);

const WhisperSpeechButton = forwardRef<
  WhisperSpeechButtonRef,
  WhisperSpeechButtonProps
>(({ disabled, onTranscription, scope }, ref) => {
  const { t } = useTranslation();
  const [recording, setRecording] = useState(false);
  const [loading, setLoading] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const internalRecordingRef = useRef(false);
  const recordingTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const operation = useRef<{
    controller: AbortController;
    release(): void;
    stream?: MediaStream;
  }>();
  const [acquiring, setAcquiring] = useState(false);
  useEffect(
    () => () => {
      const current = operation.current;
      current?.controller.abort();
      current?.stream?.getTracks().forEach((track) => track.stop());
      if (internalRecordingRef.current) mediaRecorderRef.current?.stop();
      internalRecordingRef.current = false;
      if (recordingTimerRef.current) clearTimeout(recordingTimerRef.current);
      current?.release();
      operation.current = undefined;
    },
    [scope.agentId, scope.chatId],
  );

  const stopRecording = useCallback(() => {
    if (mediaRecorderRef.current && internalRecordingRef.current) {
      mediaRecorderRef.current.stop();
      internalRecordingRef.current = false;
      setRecording(false);
    }
  }, []);

  const startRecording = useCallback(async () => {
    if (
      disabled ||
      operation.current ||
      internalRecordingRef.current ||
      loading
    )
      return;
    const lease = conversationActivity.begin(scope, "record");
    if (!lease) return;
    const current = {
      ...lease,
      controller: new AbortController(),
      stream: undefined as MediaStream | undefined,
    };
    operation.current = current;
    const finish = () => {
      current.release();
      if (operation.current !== current) return;
      operation.current = undefined;
      setAcquiring(false);
      setLoading(false);
    };
    setAcquiring(true);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (current.controller.signal.aborted) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      current.stream = stream;
      setAcquiring(false);
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "audio/mp4";
      const recorder = new MediaRecorder(stream, { mimeType });
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) {
          chunksRef.current.push(e.data);
        }
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        if (recordingTimerRef.current) {
          clearTimeout(recordingTimerRef.current);
          recordingTimerRef.current = null;
        }
        if (current.controller.signal.aborted) return;
        const blob = new Blob(chunksRef.current, { type: mimeType });

        // File size validation
        const sizeMb = blob.size / 1024 / 1024;
        const uploadLimit = useUploadLimitStore.getState().uploadMaxSizeMb;
        if (uploadLimit !== null && sizeMb > uploadLimit) {
          message.error(
            t("chat.speech.fileTooLarge", {
              size: sizeMb.toFixed(1),
              limit: uploadLimit,
            }),
          );
          finish();
          return;
        }

        setLoading(true);
        try {
          const result = await agentApi.transcribeAudio(
            blob,
            current.controller.signal,
          );
          if (!current.controller.signal.aborted && result.text) {
            onTranscription(result.text);
          }
        } catch (err) {
          if (current.controller.signal.aborted) return;
          if (err instanceof TranscriptionError) {
            switch (err.code) {
              case "TRANSCRIPTION_DISABLED":
                message.warning(t("chat.speech.transcriptionDisabled"));
                break;
              case "FILE_TOO_LARGE":
                message.error(
                  t("chat.speech.fileTooLarge", {
                    size: sizeMb.toFixed(1),
                    limit: uploadLimit ?? "?",
                  }),
                );
                break;
              default:
                message.error(t("chat.speech.transcriptionFailed"));
            }
          } else {
            message.error(t("chat.speech.transcriptionFailed"));
          }
          console.error("Transcription error:", err);
        } finally {
          finish();
        }
      };

      recorder.start();
      mediaRecorderRef.current = recorder;
      internalRecordingRef.current = true;
      setRecording(true);

      // Auto-stop after max duration
      recordingTimerRef.current = setTimeout(() => {
        if (internalRecordingRef.current) {
          message.warning(
            t("chat.speech.recordingTooLong", {
              limit: MAX_RECORDING_DURATION_MS / 1000,
            }),
          );
          stopRecording();
        }
      }, MAX_RECORDING_DURATION_MS);
    } catch (err) {
      current.stream?.getTracks().forEach((track) => track.stop());
      finish();
      if (current.controller.signal.aborted) return;
      console.error("Microphone access error:", err);
      message.error(t("chat.speech.microphoneError"));
    }
  }, [disabled, scope, onTranscription, t, loading, stopRecording]);

  const toggleRecording = useCallback(() => {
    if (loading) return;
    if (internalRecordingRef.current) {
      stopRecording();
    } else {
      startRecording();
    }
  }, [loading, startRecording, stopRecording]);

  // Expose methods via ref
  useImperativeHandle(
    ref,
    () => ({
      toggleRecording,
      isRecording: () => internalRecordingRef.current,
      isLoading: () => loading || acquiring,
    }),
    [toggleRecording, loading, acquiring],
  );

  const isDisabled = disabled || loading || acquiring;
  const accessibleLabel = loading
    ? t("chat.speech.transcribing")
    : recording
    ? t("chat.speech.stopRecording")
    : t("chat.speech.startRecording");

  return (
    <Tooltip title={accessibleLabel} mouseEnterDelay={0.5}>
      <IconButton
        aria-label={accessibleLabel}
        data-composer-tool="speech"
        bordered={false}
        icon={
          loading ? (
            <LoadingOutlined size="1em" style={{ fontSize: "1.2em" }} />
          ) : recording ? (
            <RecordingIcon />
          ) : (
            <SparkMicLine size="1em" />
          )
        }
        onClick={toggleRecording}
        disabled={isDisabled}
        style={{
          color: recording || loading ? "var(--app-accent-text)" : undefined,
        }}
      />
    </Tooltip>
  );
});

WhisperSpeechButton.displayName = "WhisperSpeechButton";

export default WhisperSpeechButton;
