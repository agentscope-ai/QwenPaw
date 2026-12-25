import { voiceApi, type VoiceCapabilities, type VoiceSession } from "./api";
import {
  openMicCapture,
  Pcm16Framer,
  PcmPlayer,
  type MicCapture,
} from "./audio";

export type VoiceFailure = "microphone" | "chat" | "session" | "closed";

export interface VoiceState {
  phase: "connecting" | "live" | "failed" | "ended";
  failure?: VoiceFailure;
  muted: boolean;
  speaking: boolean;
  /** Whether text typed in the chat can join this call. */
  acceptsText: boolean;
  /** Latest words of each speaker. The chat keeps the transcript. */
  user: string;
  assistant: string;
  notice?: string;
}

type ServerMessage =
  | { type: "ready"; text?: boolean }
  | { type: "history.changed" | "input.refused" }
  | { type: "input.final"; text: string; typed?: boolean }
  | { type: "output.start" | "output.end" | "output.stop"; id: string }
  | { type: "output.transcript"; id: string; text: string }
  | { type: "notice" | "error"; message: string };

export interface VoiceCallOptions {
  agentId: string;
  /** Return the open chat, or create one after the microphone is ready. */
  chat(): string | Promise<string>;
  capabilities: VoiceCapabilities;
  approvalLevel?: string;
  onHistoryChanged(chatId: string): void;
}

const READY_TIMEOUT = 20_000;
const MAX_BACKLOG = 32_000; // about a second of unsent audio

/** One call in one chat. It is never resumed: calling again starts anew. */
export class VoiceCall {
  chatId?: string;
  state: VoiceState = {
    phase: "connecting",
    muted: false,
    speaking: false,
    acceptsText: false,
    user: "",
    assistant: "",
  };
  private readonly listeners = new Set<() => void>();
  private readonly player: PcmPlayer;
  private mic?: MicCapture;
  /** Ends the microphone setup, which can wait for the browser. */
  private readonly setup = new AbortController();
  private framer?: Pcm16Framer;
  private socket?: WebSocket;
  private timer?: ReturnType<typeof setTimeout>;
  /** Typed text that the host has not answered yet. */
  private typed?: {
    resolve(taken: boolean): void;
    reject(error: Error): void;
  };

  /** Must run inside a click so that the browser allows sound. */
  constructor(private readonly options: VoiceCallOptions) {
    this.player = new PcmPlayer(new AudioContext(), (id, played) => {
      this.send({ type: "output.done", id, played });
      this.set({ speaking: this.player.active });
    });
    void this.connect();
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  getState = () => this.state;

  hangup(): void {
    this.finish({ phase: "ended", failure: undefined });
  }

  toggleMute(): void {
    const muted = !this.state.muted;
    this.mic?.setMuted(muted);
    this.framer?.reset();
    if (muted) this.send({ type: "input.discard" });
    this.set({ muted });
  }

  stopSpeaking(): void {
    this.player.interrupt();
    this.send({ type: "interrupt" });
  }

  /**
   * Say something by typing it. Resolves to true once the host has recorded
   * it, and to false if the chat has to take it, such as a long text. Rejects
   * if the call ended first, as the text may or may not have arrived.
   */
  sendText(text: string): Promise<boolean> {
    if (
      this.typed ||
      !this.state.acceptsText ||
      this.socket?.readyState !== WebSocket.OPEN
    )
      return Promise.reject(new Error("The call cannot take text now"));
    return new Promise((resolve, reject) => {
      this.typed = { resolve, reject };
      this.send({ type: "input.text", text });
    });
  }

  dismissNotice(): void {
    this.set({ notice: undefined });
  }

  /** Follow the policy chosen in Console. No voice event can change it. */
  setApprovalLevel(level?: string): void {
    this.options.approvalLevel = level;
    if (level && this.state.phase === "live")
      this.send({ type: "session.settings", approval_level: level });
  }

  private async connect(): Promise<void> {
    let step: VoiceFailure = "microphone";
    let session: VoiceSession;
    try {
      this.mic = await openMicCapture(this.setup.signal);
      if (this.finished) return this.mic.close();
      this.mic.onEnded = () => this.fail("microphone");
      this.mic.setMuted(this.state.muted);
      step = "chat";
      this.chatId = await this.options.chat();
      if (this.finished) return;
      step = "session";
      session = await voiceApi.createSession(
        this.options.agentId,
        this.chatId,
        this.options.capabilities,
      );
      if (this.finished) return;
    } catch (error) {
      // The user opened another chat while this one was being created.
      if (step === "chat" && (error as Error).name === "AbortError")
        this.hangup();
      else this.fail(step);
      return;
    }
    this.framer = new Pcm16Framer(this.mic.sampleRate, session.input_rate);
    this.timer = setTimeout(() => this.fail("session"), READY_TIMEOUT);
    const socket = (this.socket = voiceApi.openStream(session));
    socket.binaryType = "arraybuffer";
    socket.onopen = () => this.send({ type: "auth", token: session.token });
    socket.onmessage = ({ data }) => {
      if (this.finished) return;
      if (typeof data === "string") this.receive(JSON.parse(data));
      else this.player.push(data);
    };
    socket.onclose = () => {
      this.fail(this.state.phase === "live" ? "closed" : "session");
      // The host stores the last words before it closes the stream.
      this.historyChanged();
    };
  }

  private receive(message: ServerMessage): void {
    switch (message.type) {
      case "ready":
        clearTimeout(this.timer);
        this.set({ phase: "live", acceptsText: message.text === true });
        this.setApprovalLevel(this.options.approvalLevel);
        this.mic!.onChunk = (chunk) => this.upload(chunk);
        break;
      case "input.final":
        this.set({ user: message.text, notice: undefined });
        if (message.typed) this.settleText(true);
        break;
      case "input.refused":
        this.settleText(false);
        break;
      case "output.start":
        this.player.begin(message.id);
        this.set({ speaking: true, assistant: "" });
        break;
      case "output.transcript":
        this.set({ assistant: message.text });
        break;
      case "output.end":
        this.player.end(message.id);
        break;
      case "output.stop": // a newer input replaced all that is here
        this.player.interrupt();
        break;
      case "history.changed":
        this.historyChanged();
        break;
      case "notice":
      case "error":
        this.set({ notice: message.message });
    }
  }

  private upload(chunk: Float32Array): void {
    const { socket } = this;
    if (this.state.muted || socket?.readyState !== WebSocket.OPEN) return;
    // Behind, skip whole new frames only. The framer still takes every chunk,
    // so that no frame joins sound from before and after a gap.
    for (const frame of this.framer!.push(chunk))
      if (socket.bufferedAmount <= MAX_BACKLOG) socket.send(frame);
  }

  private settleText(taken: boolean): void {
    this.typed?.resolve(taken);
    this.typed = undefined;
  }

  private historyChanged(): void {
    this.options.onHistoryChanged(this.chatId!);
  }

  private send(message: object): void {
    if (this.socket?.readyState === WebSocket.OPEN)
      this.socket.send(JSON.stringify(message));
  }

  private get finished(): boolean {
    return this.state.phase === "failed" || this.state.phase === "ended";
  }

  private fail(failure: VoiceFailure): void {
    if (!this.finished) this.finish({ phase: "failed", failure });
  }

  private finish(patch: Partial<VoiceState>): void {
    const connecting = this.state.phase === "connecting";
    if (!this.finished) {
      clearTimeout(this.timer);
      this.setup.abort();
      this.mic?.close();
      this.player.close(); // reports what was heard before the stop frame
      this.send({ type: "stop" });
      this.typed?.reject(new Error("The call ended"));
      this.typed = undefined;
    }
    this.set({ notice: undefined, acceptsText: false, ...patch });
    // A live call is closed by the host, once it has stored the last words.
    // Before that there is nothing to store, so leave at once. The host then
    // stops setting the call up.
    if (connecting) this.socket?.close();
  }

  private set(patch: Partial<VoiceState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }
}
