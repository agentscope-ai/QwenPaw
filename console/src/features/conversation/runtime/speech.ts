import { agentApi, TranscriptionError } from "../../../api/modules/agent";
import {
  conversationActivity,
  type ConversationScope,
  type createActivityGate,
} from "../../conversation-host/activityGate";

interface RecognitionResult {
  isFinal: boolean;
  [index: number]: { transcript: string };
}
interface RecognitionEvent {
  resultIndex: number;
  results: ArrayLike<RecognitionResult>;
}
export interface BrowserRecognition {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onstart: (() => void) | null;
  onend: (() => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onresult: ((event: RecognitionEvent) => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
export function browserRecognitionConstructor() {
  const browser = globalThis as typeof globalThis & {
    SpeechRecognition?: new () => BrowserRecognition;
    webkitSpeechRecognition?: new () => BrowserRecognition;
  };
  return browser.SpeechRecognition ?? browser.webkitSpeechRecognition;
}
const recordingLimitSeconds = 300;
type SpeechFailure =
  | {
      kind: "microphoneError" | "transcriptionDisabled" | "transcriptionFailed";
    }
  | { kind: "fileTooLarge"; size: number; limit?: number };

export interface SpeechSnapshot {
  phase: "idle" | "acquiring" | "recording" | "transcribing";
  error?: unknown;
  failure?: SpeechFailure;
  durationLimitSeconds?: number;
}

/** One composer owns the microphone, pending transcription and resulting text. */
export function createSpeechInput(options: {
  scope: ConversationScope;
  mode: "server" | "browser";
  language: string;
  maxBytes(): number | undefined;
  onText(text: string): void;
  gate?: ReturnType<typeof createActivityGate>;
  transcribe?: typeof agentApi.transcribeAudio;
}) {
  const scope = { ...options.scope };
  const gate = options.gate ?? conversationActivity;
  let snapshot: SpeechSnapshot = { phase: "idle" };
  let epoch = 0;
  let disposed = false;
  let lease: { release(): void } | undefined;
  let stream: MediaStream | undefined;
  let recorder: MediaRecorder | undefined;
  let recognition: BrowserRecognition | undefined;
  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const listeners = new Set<() => void>();
  const publish = (next: SpeechSnapshot) => {
    if (disposed) return;
    snapshot = next;
    listeners.forEach((listener) => listener());
  };
  const release = () => {
    clearTimeout(timer);
    timer = undefined;
    controller?.abort();
    controller = undefined;
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      if (recorder.state !== "inactive") {
        try {
          recorder.stop();
        } catch {
          /* The browser may already have ended capture. */
        }
      }
      recorder = undefined;
    }
    stream?.getTracks().forEach((track) => track.stop());
    stream = undefined;
    if (recognition) {
      recognition.onstart =
        recognition.onend =
        recognition.onresult =
        recognition.onerror =
          null;
      try {
        recognition.abort();
      } catch {
        /* Recognition may already have ended. */
      }
      recognition = undefined;
    }
    lease?.release();
    lease = undefined;
  };
  const finish = (visit: number, error?: unknown, failure?: SpeechFailure) => {
    if (disposed || visit !== epoch) return;
    epoch++;
    release();
    publish({
      phase: "idle",
      ...(error !== undefined || failure
        ? { error, failure: failure ?? { kind: "transcriptionFailed" } }
        : { durationLimitSeconds: snapshot.durationLimitSeconds }),
    });
  };
  const stop = (durationLimitSeconds?: number) => {
    if (snapshot.phase !== "recording") return;
    publish({ phase: "transcribing", durationLimitSeconds });
    try {
      if (recorder?.state === "recording") recorder.stop();
      recognition?.stop();
    } catch (error) {
      finish(epoch, error);
    }
  };
  const cancel = () => {
    epoch++;
    release();
    publish({ phase: "idle" });
  };
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    stop: () => stop(),
    cancel,
    async start() {
      if (disposed || snapshot.phase !== "idle") return false;
      lease = gate.begin(scope, "record") ?? undefined;
      if (!lease) return false;
      const visit = ++epoch;
      const current = () => !disposed && visit === epoch;
      publish({ phase: "acquiring" });
      timer = setTimeout(() => {
        if (snapshot.phase === "acquiring") cancel();
        else stop(recordingLimitSeconds);
      }, recordingLimitSeconds * 1000);
      try {
        if (options.mode === "browser") {
          const Recognition = browserRecognitionConstructor();
          if (!Recognition)
            throw new Error("Browser speech recognition is unavailable");
          const native = new Recognition();
          recognition = native;
          native.lang = options.language;
          native.continuous = false;
          native.interimResults = false;
          const results = new Map<number, string>();
          native.onstart = () => {
            if (current()) publish({ phase: "recording" });
          };
          native.onresult = (event) => {
            if (!current()) return;
            for (
              let index = event.resultIndex;
              index < event.results.length;
              index++
            )
              if (event.results[index].isFinal)
                results.set(index, event.results[index][0].transcript);
          };
          native.onerror = (event) =>
            finish(visit, new Error(event.error), {
              kind: ["not-allowed", "audio-capture"].includes(event.error)
                ? "microphoneError"
                : "transcriptionFailed",
            });
          native.onend = () => {
            if (!current()) return;
            const text = [...results.entries()]
              .sort(([a], [b]) => a - b)
              .map(([, value]) => value)
              .join(" ")
              .trim();
            try {
              if (text) options.onText(text);
            } finally {
              finish(visit);
            }
          };
          native.start();
        } else {
          const acquired = await navigator.mediaDevices.getUserMedia({
            audio: true,
          });
          if (!current()) {
            acquired.getTracks().forEach((track) => track.stop());
            return false;
          }
          stream = acquired;
          const mimeType = ["audio/webm", "audio/mp4"].find((type) =>
            MediaRecorder.isTypeSupported(type),
          );
          const audio = new MediaRecorder(
            acquired,
            mimeType ? { mimeType } : undefined,
          );
          recorder = audio;
          const chunks: Blob[] = [];
          audio.ondataavailable = (event) => {
            if (current() && event.data.size) chunks.push(event.data);
          };
          audio.onerror = () =>
            finish(visit, new Error("Audio recording failed"));
          audio.onstop = async () => {
            acquired.getTracks().forEach((track) => track.stop());
            if (!current()) return;
            clearTimeout(timer);
            const blob = new Blob(chunks, { type: audio.mimeType });
            const maximum = options.maxBytes();
            if (maximum !== undefined && blob.size > maximum) {
              finish(visit, new Error("Audio exceeds the upload size limit"), {
                kind: "fileTooLarge",
                size: blob.size,
                limit: maximum,
              });
              return;
            }
            if (!blob.size) {
              finish(visit);
              return;
            }
            publish({
              phase: "transcribing",
              durationLimitSeconds: snapshot.durationLimitSeconds,
            });
            const request = new AbortController();
            controller = request;
            try {
              const result = await (
                options.transcribe ?? agentApi.transcribeAudio
              )(blob, request.signal);
              if (current() && !request.signal.aborted && result.text)
                options.onText(result.text);
              finish(visit);
            } catch (error) {
              const code =
                error instanceof TranscriptionError ? error.code : undefined;
              finish(
                visit,
                error,
                code === "FILE_TOO_LARGE"
                  ? { kind: "fileTooLarge", size: blob.size, limit: maximum }
                  : {
                      kind:
                        code === "TRANSCRIPTION_DISABLED"
                          ? "transcriptionDisabled"
                          : "transcriptionFailed",
                    },
              );
            }
          };
          audio.start();
          publish({ phase: "recording" });
        }
        return true;
      } catch (error) {
        finish(visit, error, { kind: "microphoneError" });
        return false;
      }
    },
    dispose() {
      cancel();
      disposed = true;
      listeners.clear();
    },
  };
}
