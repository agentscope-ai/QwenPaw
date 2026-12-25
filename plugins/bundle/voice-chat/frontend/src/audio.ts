import worklet from "./microphone.worklet.js?raw";

export const OUTPUT_SAMPLE_RATE = 24000;

/** Microphone audio as float chunks at the capture context's rate. */
export interface MicCapture {
  readonly sampleRate: number;
  onChunk?: (chunk: Float32Array) => void;
  /** The device was unplugged or its permission was withdrawn. */
  onEnded?: () => void;
  setMuted(muted: boolean): void;
  close(): void;
}

/**
 * Open the microphone. Aborting `signal` releases it at once, also while a
 * step of the setup is still waiting for the browser.
 */
export async function openMicCapture(
  signal?: AbortSignal,
): Promise<MicCapture> {
  if (
    !navigator.mediaDevices?.getUserMedia ||
    typeof AudioWorkletNode === "undefined"
  )
    throw new Error("unsupported");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
  });
  const [track] = stream.getAudioTracks();
  let ctx: AudioContext | undefined;
  let url: string | undefined; // of the worklet, until the browser has it
  let closed = false;
  // Runs once, though the end of the call and the step it cut off both ask.
  const close = () => {
    if (closed) return;
    closed = true;
    track.stop();
    void ctx?.close().catch(() => undefined);
    if (url) URL.revokeObjectURL(url);
  };
  try {
    signal?.throwIfAborted(); // the user left before allowing the microphone
    ctx = new AudioContext();
    // A step below may never end, so leaving cannot wait for it.
    signal?.addEventListener("abort", close);
    url = URL.createObjectURL(new Blob([worklet], { type: "text/javascript" }));
    await ctx.audioWorklet.addModule(url);
    signal?.throwIfAborted();
    URL.revokeObjectURL(url);
    url = undefined;
    const node = new AudioWorkletNode(ctx, "qwenpaw-mic-tap");
    ctx.createMediaStreamSource(stream).connect(node);
    node.connect(ctx.destination); // or the browser never runs the node
    await ctx.resume();
    signal?.throwIfAborted();
    const capture: MicCapture = {
      sampleRate: ctx.sampleRate,
      setMuted: (muted) => {
        track.enabled = !muted;
      },
      close: () => {
        node.port.onmessage = null;
        track.onended = null;
        close();
      },
    };
    node.port.onmessage = ({ data }) => capture.onChunk?.(data);
    track.onended = () => capture.onEnded?.();
    return capture;
  } catch (error) {
    close();
    throw error;
  } finally {
    signal?.removeEventListener("abort", close);
  }
}

/** Resample microphone audio linearly and cut 20 ms little-endian PCM16. */
export class Pcm16Framer {
  private readonly step: number;
  private readonly frame: Int16Array<ArrayBuffer>;
  private used = 0;
  private input = new Float32Array(0); // not consumed yet
  private position = 0; // read position in `input`

  constructor(inputRate: number, outputRate: number) {
    this.step = inputRate / outputRate;
    this.frame = new Int16Array(outputRate / 50);
  }

  push(chunk: Float32Array): ArrayBuffer[] {
    const input = new Float32Array(this.input.length + chunk.length);
    input.set(this.input);
    input.set(chunk, this.input.length);
    const frames: ArrayBuffer[] = [];
    let at = this.position;
    for (; at + 1 < input.length; at += this.step) {
      const i = Math.floor(at);
      const sample = input[i] + (input[i + 1] - input[i]) * (at - i);
      this.frame[this.used++] = Math.max(-1, Math.min(1, sample)) * 32767;
      if (this.used === this.frame.length) {
        frames.push(this.frame.slice().buffer);
        this.used = 0;
      }
    }
    const consumed = Math.min(Math.floor(at), input.length);
    this.input = input.slice(consumed);
    this.position = at - consumed;
    return frames;
  }

  reset(): void {
    this.used = this.position = 0;
    this.input = new Float32Array(0);
  }
}

/** How much of a segment came out of the speaker. */
export type Played = "all" | "part" | "none";

interface Clip {
  id: string;
  sources: Set<AudioBufferSourceNode>;
  startsAt: number;
  ended: boolean;
}

/** Play PCM segments in arrival order and report each of them once. */
export class PcmPlayer {
  private receiving?: Clip;
  private readonly clips = new Set<Clip>();
  private nextTime = 0;

  constructor(
    private readonly ctx: AudioContext,
    private readonly report: (id: string, played: Played) => void,
  ) {}

  get active(): boolean {
    return this.clips.size > 0;
  }

  begin(id: string): void {
    this.receiving = {
      id,
      sources: new Set(),
      startsAt: Infinity,
      ended: false,
    };
    this.clips.add(this.receiving);
  }

  /** Queue audio of the segment being received. */
  push(data: ArrayBuffer): void {
    const clip = this.receiving;
    if (!clip || !data.byteLength) return; // interrupted
    const pcm = new Int16Array(data);
    const buffer = this.ctx.createBuffer(1, pcm.length, OUTPUT_SAMPLE_RATE);
    buffer.getChannelData(0).set(Float32Array.from(pcm, (x) => x / 32768));
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.ctx.destination);
    const at = Math.max(this.ctx.currentTime + 0.03, this.nextTime);
    this.nextTime = at + buffer.duration;
    clip.startsAt = Math.min(clip.startsAt, at);
    clip.sources.add(source);
    source.onended = () => {
      clip.sources.delete(source);
      this.finish(clip);
    };
    source.start(at);
  }

  end(id: string): void {
    const clip = this.receiving;
    if (clip?.id !== id) return;
    this.receiving = undefined;
    clip.ended = true;
    this.finish(clip);
  }

  /** Stop the sound now and drop what is left of every segment. */
  interrupt(): void {
    this.receiving = undefined;
    this.nextTime = 0;
    for (const clip of this.clips) {
      this.clips.delete(clip);
      for (const source of clip.sources) {
        source.onended = null;
        source.stop();
      }
      const heard = this.ctx.currentTime > clip.startsAt;
      this.report(clip.id, heard ? "part" : "none");
    }
  }

  close(): void {
    this.interrupt();
    void this.ctx.close().catch(() => undefined);
  }

  private finish(clip: Clip): void {
    if (!clip.ended || clip.sources.size || !this.clips.delete(clip)) return;
    this.report(clip.id, clip.startsAt === Infinity ? "none" : "all");
  }
}
