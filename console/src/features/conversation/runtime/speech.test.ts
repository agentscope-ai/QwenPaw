import { afterEach, describe, expect, it, vi } from "vitest";
import { TranscriptionError } from "../../../api/modules/agent";
import { createActivityGate } from "../../conversation-host/activityGate";
import { createSpeechInput, type BrowserRecognition } from "./speech";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
const scope = { agentId: "A", chatId: "chat" };
function setup(mode: "server" | "browser" = "server") {
  const gate = createActivityGate();
  const onText = vi.fn();
  const transcribe = vi.fn().mockResolvedValue({ text: "transcribed" });
  const options = {
    scope,
    mode,
    gate,
    onText,
    transcribe,
    language: "zh-CN",
    maxBytes: () => 100,
  };
  return { ...options, owner: createSpeechInput(options) };
}
class Recorder {
  static isTypeSupported = () => true;
  static last: Recorder;
  mimeType = "audio/webm";
  state = "inactive";
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => Promise<void>) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    Recorder.last = this;
  }
  start() {
    this.state = "recording";
  }
  stop = vi.fn(() => {
    this.state = "inactive";
  });
  async complete() {
    this.ondataavailable?.({ data: new Blob(["audio"]) });
    this.state = "inactive";
    await this.onstop?.();
  }
}
function microphone() {
  const stop = vi.fn();
  const stream = { getTracks: () => [{ stop }] } as unknown as MediaStream;
  const acquire = vi.fn().mockResolvedValue(stream);
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: acquire } });
  vi.stubGlobal("MediaRecorder", Recorder);
  return { stream, stop, acquire };
}
class Recognition implements BrowserRecognition {
  static last: Recognition;
  lang = "";
  continuous = false;
  interimResults = false;
  onstart: BrowserRecognition["onstart"] = null;
  onend: BrowserRecognition["onend"] = null;
  onresult: BrowserRecognition["onresult"] = null;
  onerror: BrowserRecognition["onerror"] = null;
  constructor() {
    Recognition.last = this;
  }
  start() {
    this.onstart?.();
  }
  stop = vi.fn();
  abort = vi.fn();
}
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("speech ownership", () => {
  it("holds admission during microphone permission and releases late acquired tracks after leaving", async () => {
    const mic = microphone();
    const permission = deferred<MediaStream>();
    mic.acquire.mockReturnValue(permission.promise);
    const { owner, gate, onText, transcribe } = setup();
    const opening = owner.start();
    expect(owner.getSnapshot().phase).toBe("acquiring");
    expect(gate.tryFreeze(scope)).toBeNull();
    owner.dispose();
    permission.resolve(mic.stream);
    expect(await opening).toBe(false);
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(gate.getOperations(scope)).toEqual([]);
    expect(transcribe).not.toHaveBeenCalled();
    expect(onText).not.toHaveBeenCalled();
  });

  it("blocks a frozen microphone start and permits retry after release", async () => {
    const mic = microphone();
    const { owner, gate } = setup();
    const permit = gate.tryFreeze(scope)!;
    expect(await owner.start()).toBe(false);
    expect(mic.acquire).not.toHaveBeenCalled();
    permit.release();
    expect(await owner.start()).toBe(true);
    owner.dispose();
    expect(mic.stop).toHaveBeenCalled();
  });

  it("transcribes after stopping and delivers text once before releasing admission", async () => {
    const mic = microphone();
    const { owner, gate, transcribe, onText } = setup();
    await owner.start();
    expect(await owner.start()).toBe(false);
    owner.stop();
    expect(owner.getSnapshot().phase).toBe("transcribing");
    expect(gate.tryFreeze(scope)).toBeNull();
    await Recorder.last.complete();
    expect(transcribe).toHaveBeenCalledWith(
      expect.any(Blob),
      expect.any(AbortSignal),
    );
    expect(onText).toHaveBeenCalledExactlyOnceWith("transcribed");
    expect(owner.getSnapshot().phase).toBe("idle");
    expect(gate.getOperations(scope)).toEqual([]);
    expect(mic.stop).toHaveBeenCalled();
    owner.dispose();
  });

  it("aborts canceled transcription and ignores a late result even after a new recording starts", async () => {
    microphone();
    const result = deferred<{ text: string }>();
    const { owner, transcribe, onText } = setup();
    transcribe.mockReturnValueOnce(result.promise);
    await owner.start();
    owner.stop();
    const completion = Recorder.last.complete();
    const signal = transcribe.mock.calls[0][1] as AbortSignal;
    owner.cancel();
    expect(signal.aborted).toBe(true);
    await owner.start();
    result.resolve({ text: "old conversation" });
    await completion;
    expect(onText).not.toHaveBeenCalled();
    expect(owner.getSnapshot().phase).toBe("recording");
    owner.dispose();
  });

  it("rejects oversized audio without uploading and stops on the duration limit", async () => {
    vi.useFakeTimers();
    microphone();
    const options = setup();
    options.owner.dispose();
    const owner = createSpeechInput({ ...options, maxBytes: () => 1 });
    await owner.start();
    vi.advanceTimersByTime(5 * 60 * 1000);
    expect(Recorder.last.stop).toHaveBeenCalledOnce();
    expect(owner.getSnapshot().durationLimitSeconds).toBe(300);
    await Recorder.last.complete();
    expect(owner.getSnapshot().error).toBeInstanceOf(Error);
    expect(owner.getSnapshot().failure).toEqual({
      kind: "fileTooLarge",
      size: 5,
      limit: 1,
    });
    expect(options.transcribe).not.toHaveBeenCalled();
    expect(options.gate.getOperations(scope)).toEqual([]);
    owner.dispose();
  });

  it.each([
    ["TRANSCRIPTION_DISABLED", "transcriptionDisabled"],
    ["FILE_TOO_LARGE", "fileTooLarge"],
    ["TRANSCRIPTION_UNAVAILABLE", "transcriptionFailed"],
  ] as const)("releases and allows retry after %s", async (code, kind) => {
    microphone();
    const { owner, gate, onText, transcribe } = setup();
    transcribe.mockRejectedValueOnce(
      new TranscriptionError(400, "detail", code),
    );
    await owner.start();
    await Recorder.last.complete();
    expect(owner.getSnapshot().failure).toEqual(
      kind === "fileTooLarge" ? { kind, size: 5, limit: 100 } : { kind },
    );
    expect(gate.getOperations(scope)).toEqual([]);
    expect(onText).not.toHaveBeenCalled();
    await owner.start();
    expect(owner.getSnapshot().failure).toBeUndefined();
    await Recorder.last.complete();
    expect(onText).toHaveBeenCalledExactlyOnceWith("transcribed");
    owner.dispose();
  });

  it("deduplicates native final results and detaches callbacks on completion", async () => {
    vi.stubGlobal("SpeechRecognition", Recognition);
    const { owner, gate, onText } = setup("browser");
    await owner.start();
    const recognition = Recognition.last;
    const event = {
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: "hello" } }],
    };
    recognition.onresult?.(event);
    recognition.onresult?.(event);
    owner.stop();
    expect(recognition.stop).toHaveBeenCalledOnce();
    expect(gate.tryFreeze(scope)).toBeNull();
    recognition.onend?.();
    expect(onText).toHaveBeenCalledExactlyOnceWith("hello");
    expect(recognition.onresult).toBeNull();
    expect(gate.getOperations(scope)).toEqual([]);
    owner.dispose();
  });

  it("drops already queued native events after disposal and releases despite abort errors", async () => {
    vi.stubGlobal("SpeechRecognition", Recognition);
    const { owner, gate, onText } = setup("browser");
    await owner.start();
    const recognition = Recognition.last;
    const result = recognition.onresult!;
    const end = recognition.onend!;
    recognition.abort.mockImplementation(() => {
      throw new DOMException("already ended", "InvalidStateError");
    });
    owner.dispose();
    result({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: "late" } }],
    });
    end();
    expect(onText).not.toHaveBeenCalled();
    expect(gate.getOperations(scope)).toEqual([]);
  });
});
