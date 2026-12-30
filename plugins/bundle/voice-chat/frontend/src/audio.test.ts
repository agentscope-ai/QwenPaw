import { afterEach, expect, it, vi } from "vitest";
import { openMicCapture, Pcm16Framer, PcmPlayer } from "./audio";
import worklet from "./microphone.worklet.js?raw";
import { fakeBrowser } from "./testFakes";

afterEach(() => vi.unstubAllGlobals());

const tone = (rate: number, hz: number) =>
  Float32Array.from(
    { length: rate / 2 },
    (_, i) => 0.5 * Math.sin((2 * Math.PI * hz * i) / rate),
  );
const samples = (frames: ArrayBuffer[]) =>
  frames.flatMap((frame) => [...new Int16Array(frame)]);

it.each([
  [44100, 16000],
  [48000, 16000],
  [96000, 16000],
  [44100, 24000],
  [48000, 24000],
])("keeps speech and removes what would alias, %i to %i Hz", (from, to) => {
  const speech = to * 0.4;
  const kept = samples(new Pcm16Framer(from, to).push(tone(from, speech)));
  expect(kept.length).toBeGreaterThan(to * 0.45);
  // The first samples still contain the silence before the start.
  kept.slice(64).forEach((sample, i) => {
    const ideal = Math.sin((2 * Math.PI * speech * (i + 64)) / to) * 0.5;
    expect(Math.abs(sample - ideal * 32767)).toBeLessThan(8);
  });
  const above = samples(new Pcm16Framer(from, to).push(tone(from, to * 0.625)));
  expect(above).toHaveLength(kept.length);
  above
    .slice(64)
    .forEach((sample) => expect(Math.abs(sample)).toBeLessThan(8));
});

it.each([44100, 48000])("starts anew after a reset at %i Hz", (rate) => {
  const used = new Pcm16Framer(rate, 16000);
  used.push(new Float32Array(1000).fill(1)); // leaves a partial frame
  used.reset();
  const next = tone(rate, 440);
  expect(samples(used.push(next))).toEqual(
    samples(new Pcm16Framer(rate, 16000).push(next)),
  );
});

it("cuts 20 ms chunks in the worklet until it is stopped", () => {
  type Tap = {
    port: { onmessage(): void };
    process(inputs: Float32Array[][]): boolean;
  };
  const chunks: number[][] = [];
  class Processor {
    port = {
      postMessage: (chunk: Float32Array) => chunks.push([...chunk]),
    };
  }
  let Registered!: new () => Tap;
  new Function(
    "AudioWorkletProcessor",
    "registerProcessor",
    "sampleRate",
    worklet,
  )(Processor, (_: string, type: new () => Tap) => (Registered = type), 48000);
  const tap = new Registered();
  let next = 0;
  const run = () =>
    tap.process([[Float32Array.from({ length: 128 }, () => next++)]]);
  for (let i = 0; i < 15; i++) expect(run()).toBe(true);
  expect(chunks.map((chunk) => chunk.length)).toEqual([960, 960]);
  expect(chunks.flat()).toEqual(Array.from({ length: 1920 }, (_, i) => i));
  tap.port.onmessage();
  for (let i = 0; i < 15; i++) expect(run()).toBe(false);
  expect(chunks).toHaveLength(2);
});

it("asks the browser for its voice processing and captures at 48 kHz", async () => {
  const { device, getUserMedia, contexts } = fakeBrowser();
  device.sampleRate = 44100;
  const mic = await openMicCapture();
  expect(getUserMedia).toHaveBeenCalledExactlyOnceWith({
    audio: {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });
  expect(mic.sampleRate).toBe(48000);
  expect(contexts).toHaveLength(1);
});

it("captures at the device's rate if the browser cannot convert it", async () => {
  const { device, contexts, track } = fakeBrowser();
  Object.assign(device, { sampleRate: 44100, converts: false });
  const mic = await openMicCapture();
  expect(mic.sampleRate).toBe(44100);
  expect(contexts).toHaveLength(2);
  expect(contexts[0].close).toHaveBeenCalledOnce();
  expect(contexts[1].close).not.toHaveBeenCalled();
  expect(track.stop).not.toHaveBeenCalled();
  mic.close();
  expect(contexts[1].close).toHaveBeenCalledOnce();
});

it("captures at the device's rate if no context can have 48 kHz", async () => {
  const { device, contexts, micSources, track } = fakeBrowser();
  device.sampleRate = 44100;
  device.contextError = new DOMException("Bad rate", "NotSupportedError");
  const mic = await openMicCapture();
  expect(mic.sampleRate).toBe(44100);
  expect(contexts).toHaveLength(1);
  expect(micSources).toHaveLength(1);
  expect(track.stop).not.toHaveBeenCalled();
  mic.close();
  expect(micSources[0].disconnect).toHaveBeenCalledOnce();
  expect(contexts[0].close).toHaveBeenCalledOnce();
});

it.each(["contextError", "sourceError"] as const)(
  "does not hide another failure behind the device's rate (%s)",
  async (step) => {
    const { device, contexts, track } = fakeBrowser();
    device[step] = new DOMException("Broken", "InvalidStateError");
    await expect(openMicCapture()).rejects.toBe(device[step]);
    expect(contexts).toHaveLength(step === "contextError" ? 0 : 1);
    contexts.forEach((ctx) => expect(ctx.close).toHaveBeenCalledOnce());
    expect(track.stop).toHaveBeenCalledOnce();
  },
);

it("releases the source when the setup is cancelled before listening", async () => {
  const { steps, micSources, nodes, contexts, track } = fakeBrowser();
  let loaded = () => {};
  steps.addModule = () => new Promise<void>((resolve) => (loaded = resolve));
  const setup = new AbortController();
  const opening = openMicCapture(setup.signal);
  await vi.waitFor(() => expect(micSources).toHaveLength(1));
  setup.abort();
  expect(micSources[0].disconnect).toHaveBeenCalledOnce();
  expect(contexts[0].close).toHaveBeenCalledOnce();
  expect(track.stop).toHaveBeenCalledOnce();
  loaded();
  await expect(opening).rejects.toThrow();
  expect(nodes).toHaveLength(0);
});

it("retires the nodes on a mute and listens with new ones", async () => {
  const { nodes, micSources, speak, track } = fakeBrowser();
  const mic = await openMicCapture();
  const levels: number[] = [];
  mic.onChunk = (chunk) => levels.push(chunk[0]);
  mic.setMuted(false); // already listening
  expect(nodes).toHaveLength(1);
  expect(micSources).toHaveLength(1);
  const old = nodes[0];
  const [oldSource] = micSources;
  expect(oldSource.connect).toHaveBeenCalledExactlyOnceWith(old);
  mic.setMuted(true);
  expect(track.enabled).toBe(false);
  expect(old.port.postMessage).toHaveBeenCalledOnce();
  expect(old.disconnect).toHaveBeenCalledOnce();
  expect(oldSource.disconnect).toHaveBeenCalledOnce();
  mic.setMuted(false);
  expect(track.enabled).toBe(true);
  expect(nodes).toHaveLength(2);
  expect(micSources).toHaveLength(2);
  expect(micSources[1].connect).toHaveBeenCalledExactlyOnceWith(nodes[1]);
  speak(960, 0.25, old); // was still queued at the mute
  speak(960, 0.5);
  expect(levels).toEqual([0.5]);
  mic.close();
  speak(960, 0.75);
  mic.setMuted(true);
  mic.setMuted(false);
  expect(nodes).toHaveLength(2);
  expect(levels).toEqual([0.5]);
});

it("listens anew after the browser paused capture, unless muted", async () => {
  const { nodes, contexts, speak } = fakeBrowser();
  const mic = await openMicCapture();
  const onGap = (mic.onGap = vi.fn());
  const onChunk = (mic.onChunk = vi.fn());
  contexts[0].change("interrupted");
  expect(onGap).toHaveBeenCalledOnce();
  speak(); // from before the pause
  expect(onChunk).not.toHaveBeenCalled();
  mic.setMuted(true);
  contexts[0].change("running");
  expect(nodes).toHaveLength(1);
  mic.setMuted(false);
  expect(nodes).toHaveLength(2);
  speak();
  expect(onChunk).toHaveBeenCalledOnce();
  expect(onGap).toHaveBeenCalledOnce();
});

it.each([8000, 16000, 24000, 44100, 48000])(
  "resamples %i Hz without gaps between chunks",
  (rate) => {
    const framer = new Pcm16Framer(rate, 16000);
    const ramp = Float32Array.from({ length: rate }, (_, i) => i / rate);
    const pcm: number[] = [];
    for (let i = 0; i < rate; i += 441)
      for (const frame of framer.push(ramp.slice(i, i + 441))) {
        expect(frame.byteLength).toBe(640); // 20 ms
        pcm.push(...new Int16Array(frame));
      }
    expect(pcm.length).toBeGreaterThan(15600);
    pcm.forEach((sample, i) =>
      expect(Math.abs(sample - (i / 16000) * 32767)).toBeLessThan(2),
    );
  },
);

it("clamps samples and forgets the rest after a mute", () => {
  const framer = new Pcm16Framer(16000, 16000);
  expect(framer.push(new Float32Array(200).fill(-2))).toEqual([]);
  framer.reset();
  const [frame] = framer.push(new Float32Array(321).fill(2));
  expect([...new Set(new Int16Array(frame))]).toEqual([32767]);
});

it("reports each segment once, by what was heard", () => {
  const { sources } = fakeBrowser();
  const report = vi.fn();
  const ctx = new AudioContext();
  const player = new PcmPlayer(ctx, report);
  const pcm = new ArrayBuffer(4800); // 100 ms
  player.begin("a");
  player.push(pcm);
  player.push(pcm);
  player.end("a");
  player.begin("empty");
  player.end("empty");
  expect(report.mock.calls).toEqual([["empty", "none"]]);
  player.begin("b");
  player.push(pcm);
  player.begin("c");
  player.push(pcm);
  const starts = sources.map((s) => vi.mocked(s.start).mock.calls[0][0]);
  [0.03, 0.13, 0.23, 0.33].forEach((at, i) =>
    expect(starts[i]).toBeCloseTo(at),
  );
  sources[0].onended!();
  sources[1].onended!();
  Object.assign(ctx, { currentTime: 0.25 });
  player.interrupt();
  player.push(pcm); // still on its way when the user stopped it
  expect(sources).toHaveLength(4);
  expect(player.active).toBe(false);
  expect(report.mock.calls.slice(1)).toEqual([
    ["a", "all"],
    ["b", "part"],
    ["c", "none"],
  ]);
});

it("releases the microphone when the audio cannot be set up", async () => {
  const { track } = fakeBrowser();
  const broken = class {
    constructor() {
      throw new Error("no audio");
    }
  };
  vi.stubGlobal("AudioContext", broken);
  await expect(openMicCapture()).rejects.toThrow("no audio");
  expect(track.stop).toHaveBeenCalledOnce();
});
