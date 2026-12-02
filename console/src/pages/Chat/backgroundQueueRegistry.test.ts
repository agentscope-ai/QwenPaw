import { afterEach, describe, expect, it } from "vitest";
import {
  clearBackgroundAbortIfCurrent,
  hasBackgroundQueue,
  setBackgroundAbort,
  stopBackgroundQueue,
} from "./backgroundQueueRegistry";

describe("background queue registry", () => {
  afterEach(() => stopBackgroundQueue());

  it("stops and restarts one queue while the other keeps sending", () => {
    const first = new AbortController();
    const other = new AbortController();
    setBackgroundAbort("chat-a", first);
    setBackgroundAbort("chat-b", other);

    stopBackgroundQueue("chat-a");
    stopBackgroundQueue("chat-a");

    expect(first.signal.aborted).toBe(true);
    expect(hasBackgroundQueue("chat-a")).toBe(false);
    expect(other.signal.aborted).toBe(false);
    expect(hasBackgroundQueue("chat-b")).toBe(true);

    const next = new AbortController();
    setBackgroundAbort("chat-a", next);
    expect(hasBackgroundQueue("chat-a")).toBe(true);
    expect(next.signal.aborted).toBe(false);
    stopBackgroundQueue("chat-a");
    expect(next.signal.aborted).toBe(true);
  });

  it("stops and clears every sender when the page has no active chat", () => {
    const first = new AbortController();
    const second = new AbortController();
    setBackgroundAbort("chat-a", first);
    setBackgroundAbort("chat-b", second);

    stopBackgroundQueue();

    expect(first.signal.aborted).toBe(true);
    expect(second.signal.aborted).toBe(true);
    expect(hasBackgroundQueue("chat-a")).toBe(false);
    expect(hasBackgroundQueue("chat-b")).toBe(false);
  });

  it("keeps a replacement registered when the earlier sender finishes", () => {
    const first = new AbortController();
    const second = new AbortController();
    setBackgroundAbort("chat-a", first);
    stopBackgroundQueue("chat-a");
    setBackgroundAbort("chat-a", second);

    clearBackgroundAbortIfCurrent("chat-a", first);
    expect(hasBackgroundQueue("chat-a")).toBe(true);
    clearBackgroundAbortIfCurrent("chat-a", second);
    expect(hasBackgroundQueue("chat-a")).toBe(false);
  });
});
