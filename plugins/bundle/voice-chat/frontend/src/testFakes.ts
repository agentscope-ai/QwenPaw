import { vi } from "vitest";

/** Browser audio and sockets that the test drives by hand. */
export function fakeBrowser() {
  const sources: FakeSource[] = [];
  const contexts: FakeContext[] = [];
  const sockets: FakeSocket[] = [];
  const nodes: FakeNode[] = [];
  const micSources: Record<"connect" | "disconnect", () => void>[] = [];
  // The sound device, and whether the browser converts to another rate.
  const device = {
    sampleRate: 48000,
    converts: true,
    // What a context with a requested rate, or any microphone source, throws.
    contextError: undefined as Error | undefined,
    sourceError: undefined as Error | undefined,
  };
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
    sampleRate: number;
    state = "suspended";
    onstatechange: (() => void) | null = null;
    destination = {};
    audioWorklet = { addModule: () => steps.addModule() };
    close = vi.fn(async () => {});
    resume = async () => {
      await steps.resume();
      this.state = "running";
    };
    constructor(options?: { sampleRate?: number }) {
      if (options?.sampleRate && device.contextError) throw device.contextError;
      this.sampleRate = options?.sampleRate ?? device.sampleRate;
      contexts.push(this);
    }
    /** What the browser does, such as for a phone call. */
    change(state: string) {
      this.state = state;
      this.onstatechange?.();
    }
    createMediaStreamSource = () => {
      if (device.sourceError) throw device.sourceError;
      if (!device.converts && this.sampleRate !== device.sampleRate)
        throw new DOMException("Different rates", "NotSupportedError");
      const source = { connect: vi.fn(), disconnect: vi.fn() };
      micSources.push(source);
      return source;
    };
    createBufferSource = () => new FakeSource();
    createBuffer = (_channels: number, length: number, rate: number) => ({
      duration: length / rate,
      getChannelData: () => new Float32Array(length),
    });
  }
  class FakeNode {
    port = {
      onmessage: null as ((e: { data: unknown }) => void) | null,
      postMessage: vi.fn(),
    };
    connect = vi.fn();
    disconnect = vi.fn();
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
    nodes,
    micSources,
    device,
    steps,
    track,
    getUserMedia,
    /** Deliver a chunk of the newest node, or of an older one. */
    speak: (samples = 960, level = 0.5, node = nodes.at(-1)) =>
      node?.port.onmessage?.({
        data: new Float32Array(samples).fill(level),
      }),
  };
}

export const session = { session_id: "s1", token: "single-use" };

export const capabilities = {
  enabled: true,
  configured: true,
  provider_id: "openai",
  provider_name: "OpenAI",
  model: "gpt-live-1.2",
  models: [],
};

/** A Console with GPT-Live, whose audio has 24 kHz, or with another rate. */
export function fakeHost(overrides: object = {}, input_rate = 24_000) {
  const fetch = vi.fn(async (path: string, _init?: RequestInit) =>
    Response.json(
      path.split("?")[0].endsWith("/capabilities")
        ? capabilities
        : { ...session, input_rate },
    ),
  );
  const host = {
    fetch,
    useLocale: () => "en",
    getApiUrl: (path: string) => "https://example.test/api" + path,
    ...overrides,
  };
  return { host, fetch };
}
