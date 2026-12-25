import { vi } from "vitest";

/** Browser audio and sockets that the test drives by hand. */
export function fakeBrowser() {
  const sources: FakeSource[] = [];
  const contexts: FakeContext[] = [];
  const sockets: FakeSocket[] = [];
  const nodes: FakeNode[] = [];
  // What the browser does to set a context up. A test can hold a step back.
  const steps = { addModule: async () => {}, resume: async () => {} };
  const track = {
    enabled: true,
    stop: vi.fn(),
    onended: null as (() => void) | null,
  };

  class FakeSource {
    buffer?: { duration: number };
    onended: (() => void) | null = null;
    connect() {}
    start = vi.fn();
    stop = vi.fn();
    constructor() {
      sources.push(this);
    }
  }
  class FakeContext {
    currentTime = 0;
    sampleRate = 48000;
    destination = {};
    audioWorklet = { addModule: () => steps.addModule() };
    close = vi.fn(async () => {});
    resume = () => steps.resume();
    constructor() {
      contexts.push(this);
    }
    createMediaStreamSource = () => ({ connect() {} });
    createBufferSource = () => new FakeSource();
    createBuffer = (_channels: number, length: number, rate: number) => ({
      duration: length / rate,
      getChannelData: () => new Float32Array(length),
    });
  }
  class FakeNode {
    port = { onmessage: null as ((e: { data: unknown }) => void) | null };
    connect() {}
    constructor() {
      nodes.push(this);
    }
  }
  class FakeSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    readyState = 0;
    bufferedAmount = 0;
    sent: (string | ArrayBuffer)[] = [];
    onopen?: () => void;
    onmessage?: (event: { data: unknown }) => void;
    onclose?: () => void;
    constructor(readonly url: URL) {
      sockets.push(this);
    }
    send(data: string | ArrayBuffer) {
      this.sent.push(data);
    }
    open() {
      this.readyState = 1;
      this.onopen?.();
    }
    close() {
      this.readyState = 3;
      this.onclose?.();
    }
    receive(...messages: object[]) {
      for (const data of messages)
        this.onmessage?.({
          data: data instanceof ArrayBuffer ? data : JSON.stringify(data),
        });
    }
    json() {
      return this.sent.flatMap((data) =>
        typeof data === "string" ? [JSON.parse(data)] : [],
      );
    }
  }

  const getUserMedia = vi.fn(async () => ({ getAudioTracks: () => [track] }));
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  vi.stubGlobal("AudioContext", FakeContext);
  vi.stubGlobal("AudioWorkletNode", FakeNode);
  vi.stubGlobal("WebSocket", FakeSocket);
  URL.createObjectURL = () => "blob:test";
  URL.revokeObjectURL = () => {};
  return {
    sources,
    contexts,
    sockets,
    steps,
    track,
    getUserMedia,
    speak: (samples = 960, level = 0.5) =>
      nodes[0].port.onmessage?.({
        data: new Float32Array(samples).fill(level),
      }),
  };
}

export const session = {
  session_id: "s1",
  token: "single-use",
  input_rate: 16000,
};

export const capabilities = {
  enabled: true,
  configured: true,
  provider_id: "openai",
  provider_name: "OpenAI",
  model: "gpt-live-1.2",
  models: [],
};

export function fakeHost(overrides: object = {}) {
  const fetch = vi.fn(async (path: string, _init?: RequestInit) =>
    Response.json(path.endsWith("/capabilities") ? capabilities : session),
  );
  const host = {
    fetch,
    useLocale: () => "en",
    getApiUrl: (path: string) => "https://example.test/api" + path,
    ...overrides,
  };
  return { host, fetch };
}
