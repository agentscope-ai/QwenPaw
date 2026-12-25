import { afterEach, expect, it, vi } from "vitest";
import { openMicCapture, Pcm16Framer, PcmPlayer } from "./audio";
import { fakeBrowser } from "./testFakes";

afterEach(() => vi.unstubAllGlobals());

it.each([16000, 24000, 44100, 48000])(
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
