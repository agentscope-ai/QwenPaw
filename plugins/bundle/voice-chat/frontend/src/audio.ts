import worklet from "./microphone.worklet.js?raw";

export const OUTPUT_SAMPLE_RATE = 24000;
const CAPTURE_SAMPLE_RATE = 48000; // as the voice processing of Codex

/** Microphone audio as float chunks at the capture context's rate. */
export interface MicCapture {
  readonly sampleRate: number;
  onChunk?: (chunk: Float32Array) => void;
  /** The browser paused capture. What follows does not join what was before. */
  onGap?: () => void;
  /** The device was unplugged or its permission was withdrawn. */
  onEnded?: () => void;
  /** No chunk from before a mute arrives after it, also not once unmuted. */
  setMuted(muted: boolean): void;
  close(): void;
}

function openSource(stream: MediaStream, options?: AudioContextOptions) {
  const ctx = new AudioContext(options);
  try {
    return { ctx, source: ctx.createMediaStreamSource(stream) };
  } catch (error) {
    void ctx.close().catch(() => undefined);
    throw error;
  }
}

/** Open at 48 kHz, or at the browser's own rate if it does not support that. */
function openCaptureSource(stream: MediaStream) {
  try {
    return openSource(stream, { sampleRate: CAPTURE_SAMPLE_RATE });
  } catch (error) {
    // Either the context cannot have this rate, or the microphone cannot be
    // converted to it.
    if ((error as Error).name !== "NotSupportedError") throw error;
    return openSource(stream);
  }
}

/** Listen to `source` until the returned function is called. */
function tapMic(
  ctx: AudioContext,
  source: MediaStreamAudioSourceNode,
  onChunk: (chunk: Float32Array) => void,
): () => void {
  const node = new AudioWorkletNode(ctx, "qwenpaw-mic-tap", {
    channelCount: 1, // the browser mixes down a device that ignores mono
    channelCountMode: "explicit",
  });
  node.port.onmessage = ({ data }) => onChunk(data);
  source.connect(node);
  node.connect(ctx.destination); // or the browser never runs the node
  return () => {
    node.port.onmessage = null; // drops chunks that are still on their way
    node.port.postMessage("stop"); // or the processor lives until the call ends
    source.disconnect();
    node.disconnect();
  };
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
    // Requests for the browser's own voice processing. How well it works, and
    // what it takes as the speaker's sound, is up to the browser and device.
    // Nothing here processes echo, noise or level a second time.
    audio: {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });
  const [track] = stream.getAudioTracks();
  if (!track) throw new Error("No microphone track");
  const checkTrack = () => {
    signal?.throwIfAborted();
    if (track.readyState === "ended") throw new Error("Microphone ended");
  };
  let context: AudioContext | undefined;
  let url: string | undefined; // of the worklet, until the browser has it
  let source: MediaStreamAudioSourceNode | undefined; // not tapped yet
  let untap: (() => void) | undefined;
  let closed = false;
  const release = () => {
    untap?.();
    source?.disconnect();
    untap = source = undefined;
  };
  // Runs once, though the end of the call and the step it cut off both ask.
  const close = () => {
    if (closed) return;
    closed = true;
    release();
    track.onended = null;
    track.stop();
    if (context) context.onstatechange = null;
    void context?.close().catch(() => undefined);
    if (url) URL.revokeObjectURL(url);
  };
  try {
    checkTrack();
    // A device can disappear while either browser operation is pending.
    const ended = new Promise<never>((_, reject) => {
      track.onended = () => reject(new Error("Microphone ended"));
    });
    const opened = openCaptureSource(stream);
    const ctx = (context = opened.ctx);
    source = opened.source; // the first stretch of listening uses it
    // A step below may never end, so leaving cannot wait for it.
    signal?.addEventListener("abort", close);
    url = URL.createObjectURL(new Blob([worklet], { type: "text/javascript" }));
    await Promise.race([ctx.audioWorklet.addModule(url), ended]);
    checkTrack();
    URL.revokeObjectURL(url);
    url = undefined;
    await Promise.race([ctx.resume(), ended]);
    checkTrack();
    let muted = false;
    // Each stretch of listening gets nodes of its own. Audio that the old ones
    // still hold, or have posted, cannot get into the next stretch.
    const update = () => {
      if (closed || muted || ctx.state !== "running") return release();
      if (untap) return;
      source ??= ctx.createMediaStreamSource(stream);
      untap = tapMic(ctx, source, (chunk) => capture.onChunk?.(chunk));
      source = undefined; // `untap` disconnects it from here on
    };
    const capture: MicCapture = {
      sampleRate: ctx.sampleRate,
      setMuted: (value) => {
        muted = value;
        track.enabled = !muted;
        update();
      },
      close,
    };
    ctx.onstatechange = () => {
      if (ctx.state !== "running") capture.onGap?.();
      update();
    };
    track.onended = () => capture.onEnded?.();
    update();
    return capture;
  } catch (error) {
    close();
    throw error;
  } finally {
    signal?.removeEventListener("abort", close);
  }
}

const gcd = (a: number, b: number): number => (b ? gcd(b, a % b) : a);

/**
 * Resample microphone audio and cut 20 ms little-endian PCM16.
 *
 * Web Audio has no resampler for a stream of chunks, so this filters with a
 * windowed sinc, the method Codex uses. Sounds above what the output rate can
 * carry are removed instead of folding back into the speech. It looks ahead by
 * 64 samples of the lower rate, 4 ms at 16 kHz. Equal rates pass unchanged.
 */
export class Pcm16Framer {
  private readonly up: number; // the output has `up` samples
  private readonly down: number; // for each `down` of the input
  private readonly half: number; // input samples used on each side
  private readonly phases: Float32Array[] = [];
  private readonly frame: Int16Array<ArrayBuffer>;
  private used = 0;
  private input: Float32Array; // still needed
  private position = 0; // of the next filter start in `input`, times `up`

  constructor(inputRate: number, outputRate: number) {
    const common = gcd(inputRate, outputRate);
    this.up = outputRate / common;
    this.down = inputRate / common;
    this.half =
      this.up === this.down
        ? 0
        : Math.ceil(64 * Math.max(1, this.down / this.up));
    this.input = new Float32Array(this.half); // silence before the start
    this.frame = new Int16Array(outputRate / 50);
  }

  push(chunk: Float32Array): ArrayBuffer[] {
    const input = new Float32Array(this.input.length + chunk.length);
    input.set(this.input);
    input.set(chunk, this.input.length);
    const frames: ArrayBuffer[] = [];
    let start = Math.floor(this.position / this.up);
    while (start + 2 * this.half < input.length) {
      const phase = this.position % this.up;
      const taps = (this.phases[phase] ??= this.filter(phase / this.up));
      let sample = 0;
      for (let i = 0; i < taps.length; i++) sample += input[start + i] * taps[i];
      this.frame[this.used++] = Math.round(
        Math.max(-1, Math.min(1, sample)) * 32767,
      );
      if (this.used === this.frame.length) {
        frames.push(this.frame.slice().buffer);
        this.used = 0;
      }
      this.position += this.down;
      start = Math.floor(this.position / this.up);
    }
    this.input = input.slice(start);
    this.position -= start * this.up;
    return frames;
  }

  reset(): void {
    this.used = this.position = 0;
    this.input = new Float32Array(this.half);
  }

  /** The filter for an output sample `offset` after an input sample. */
  private filter(offset: number): Float32Array {
    // With this window, the filter is closed where the lower rate ends.
    const cutoff = 0.9375 * Math.min(1, this.up / this.down);
    const taps = Float32Array.from({ length: 2 * this.half + 1 }, (_, i) => {
      const x = i - this.half - offset;
      const w = (Math.PI * x) / (this.half || 1);
      if (Math.abs(w) > Math.PI) return 0;
      const blackmanHarris =
        0.35875 +
        0.48829 * Math.cos(w) +
        0.14128 * Math.cos(2 * w) +
        0.01168 * Math.cos(3 * w);
      const angle = Math.PI * cutoff * x;
      return blackmanHarris * (angle ? Math.sin(angle) / angle : 1);
    });
    const sum = taps.reduce((total, tap) => total + tap, 0);
    return taps.map((tap) => tap / sum); // keeps the level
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
