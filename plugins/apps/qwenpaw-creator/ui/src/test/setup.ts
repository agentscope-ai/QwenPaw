import "@testing-library/jest-dom/vitest";
import { afterEach, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import i18n from "@/i18n";

await i18n.init();
await i18n.changeLanguage("zh");

// jsdom starts with an empty title, but production serves ui/index.html whose
// <title> is in place before any bundle module evaluates.  Components may
// capture the pristine title at module load, so mirror that ordering here.
document.title = "QwenPaw Creator";

// Node 22+ carries an experimental localStorage that stays unavailable unless
// the process was started with --localstorage-file, and that shadowed jsdom's.
// Restore a working in-memory Storage so persistence and quota paths are
// exercised instead of silently degrading.
if (!globalThis.localStorage) {
  const entries = new Map<string, string>();
  const memoryStorage: Storage = {
    get length() {
      return entries.size;
    },
    clear: () => entries.clear(),
    getItem: (key: string) => entries.get(String(key)) ?? null,
    key: (index: number) => [...entries.keys()][index] ?? null,
    removeItem: (key: string) => void entries.delete(String(key)),
    setItem: (key: string, value: string) =>
      void entries.set(String(key), String(value)),
  };
  Object.defineProperty(globalThis, "localStorage", {
    value: memoryStorage,
    configurable: true,
  });
}

// antd/rc-component need these browser APIs under jsdom; polyfill them.
if (!("ResizeObserver" in globalThis)) {
  class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver =
    ResizeObserver;
}

if (!window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList;
}

if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => undefined;
}

if (!Element.prototype.setPointerCapture) {
  Element.prototype.setPointerCapture = () => undefined;
  Element.prototype.releasePointerCapture = () => undefined;
  Element.prototype.hasPointerCapture = () => false;
}

if (!URL.createObjectURL) {
  URL.createObjectURL = () => "blob:mock";
  URL.revokeObjectURL = () => {};
}

// jsdom lacks HTMLMediaElement playback control; live-assembly preview
// tests need callable stubs.
if (typeof HTMLMediaElement !== "undefined") {
  HTMLMediaElement.prototype.play = function play() {
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  };
  HTMLMediaElement.prototype.pause = function pause() {
    this.dispatchEvent(new Event("pause"));
  };
}

class TestEventSource {
  static instances: TestEventSource[] = [];
  static readonly CLOSED = 2;
  readonly url: string;
  readonly withCredentials: boolean;
  readyState = 1;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, Set<EventListener>>();
  constructor(url: string | URL, init?: EventSourceInit) {
    this.url = String(url);
    this.withCredentials = Boolean(init?.withCredentials);
    TestEventSource.instances.push(this);
  }
  addEventListener(type: string, listener: EventListener) {
    const set = this.listeners.get(type) ?? new Set<EventListener>();
    set.add(listener);
    this.listeners.set(type, set);
  }
  removeEventListener(type: string, listener: EventListener) {
    this.listeners.get(type)?.delete(listener);
  }
  close() {
    this.readyState = TestEventSource.CLOSED;
  }
  emit(type: string, value: unknown) {
    const event = new MessageEvent(type, { data: JSON.stringify(value) });
    if (type === "message") this.onmessage?.(event);
    this.listeners.get(type)?.forEach((listener) => listener(event));
  }
  dispatchEvent() {
    return true;
  }
}
(globalThis as unknown as { EventSource: typeof TestEventSource }).EventSource =
  TestEventSource;
(
  globalThis as unknown as {
    __testEventSources: typeof TestEventSource.instances;
  }
).__testEventSources = TestEventSource.instances;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  TestEventSource.instances.splice(0);
});
