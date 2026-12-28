import { afterEach, describe, expect, it, vi } from "vitest";
import { attachBottomFollow } from "./bottomFollow";
import {
  captureMessageScrollAnchor,
  getMessageScroller,
  getUnscrollableHistoryTarget,
  getUnscrollableNewerHistoryTarget,
  getNextReverseScrollTop,
  isOldestLoadedMessageVisible,
  needsHistoryFill,
  restoreMessageScrollAnchor,
  preserveReverseMessageViewport,
  scrollReverseMessageList,
} from "./messageScroll";

afterEach(() => {
  document.body.innerHTML = "";
});

describe("history viewport fill", () => {
  it("finds the runtime scroller and fills only a non-scrollable viewport", () => {
    const { root, scroller } = createReverseScroller();
    setElementMetrics(scroller, 500, 500);

    expect(getMessageScroller(root)).toBe(scroller);
    expect(needsHistoryFill(scroller)).toBe(true);

    setElementMetrics(scroller, 501.5, 500);
    expect(needsHistoryFill(scroller)).toBe(false);
  });

  it("does not fill a hidden zero-height viewport", () => {
    const scroller = document.createElement("div");
    setElementMetrics(scroller, 0, 0);

    expect(needsHistoryFill(scroller)).toBe(false);
  });
});

describe("preserveReverseMessageViewport", () => {
  function fixture() {
    const { root, scroller, content } = createReverseScroller();
    content.remove();
    let height = 1300;
    const rect = (top: number, size: number) => new DOMRect(0, top, 600, size);
    const addBubble = (id: string, fromBottom: number, size: number) => {
      const bubble = document.createElement("div");
      bubble.id = id;
      bubble.dataset.role = "assistant";
      bubble.getBoundingClientRect = () =>
        rect(500 - fromBottom - scroller.scrollTop, size);
      scroller.append(bubble);
      return bubble;
    };
    Object.defineProperty(scroller, "scrollHeight", { get: () => height });
    scroller.getBoundingClientRect = () => rect(0, 500);
    addBubble("newest", 500, 500);
    const anchor = addBubble("reading", 1000, 500);
    addBubble("oldest", 1300, 300);
    scroller.scrollTop = -450;

    let resize!: () => void;
    const observer = vi.mocked(ResizeObserver);
    observer.mockImplementationOnce(function (
      callback: ResizeObserverCallback,
    ) {
      resize = () => callback([], this);
      return { observe: vi.fn(), disconnect: vi.fn(), unobserve: vi.fn() };
    });
    const disconnect = preserveReverseMessageViewport(root);
    return {
      scroller,
      anchor,
      addBubble,
      disconnect,
      resize,
      setHeight: (next: number) => (height = next),
    };
  }

  it("yields to navigation until cancellation releases it", () => {
    const { scroller, anchor, resize, disconnect } = fixture();
    try {
      scroller.scrollTop = -200;
      scroller.dispatchEvent(new Event("chat-history-navigated"));
      resize();
      expect(scroller.scrollTop).toBe(-200);
      anchor.getBoundingClientRect = () =>
        new DOMRect(0, -700 - scroller.scrollTop, 600, 700);
      resize();
      expect(scroller.scrollTop).toBe(-200);
      scroller.dispatchEvent(new Event("chat-history-navigation-cancelled"));
      scroller.scrollTop = -350;
      scroller.dispatchEvent(new Event("scroll"));
      anchor.getBoundingClientRect = () =>
        new DOMRect(0, -750 - scroller.scrollTop, 600, 750);
      resize();
      expect(scroller.scrollTop).toBe(-400);
    } finally {
      disconnect();
    }
  });

  it("preserves the same bubble and offset after height changes and clamping", () => {
    const { scroller, anchor, resize, disconnect, setHeight } = fixture();
    try {
      expect(anchor.getBoundingClientRect().top).toBe(-50);
      setHeight(800);
      anchor.getBoundingClientRect = () =>
        new DOMRect(0, -scroller.scrollTop - 250, 600, 300);
      scroller.scrollTop = -300;
      scroller.dispatchEvent(new Event("scroll"));
      resize();
      expect(scroller.scrollTop).toBe(-200);
      expect(anchor.getBoundingClientRect().top).toBe(-50);
    } finally {
      disconnect();
    }
  });

  it("preserves a replaced bubble by ID but falls back when it disappears", async () => {
    const { scroller, anchor, addBubble, disconnect } = fixture();
    try {
      anchor.replaceWith(addBubble("reading", 950, 450));
      await Promise.resolve();
      expect(scroller.scrollTop).toBe(-400);
      scroller.children.namedItem("reading")?.remove();
      await Promise.resolve();
      expect(scroller.scrollTop).toBe(0);
    } finally {
      disconnect();
    }
  });

  it("preserves the reading offset when clearing a composer expands the viewport", () => {
    const { scroller, anchor, resize, disconnect } = fixture();
    let viewportHeight = 500;
    Object.defineProperty(scroller, "clientHeight", {
      get: () => viewportHeight,
    });
    scroller.getBoundingClientRect = () =>
      new DOMRect(0, 0, 600, viewportHeight);
    anchor.getBoundingClientRect = () =>
      new DOMRect(0, viewportHeight - 1000 - scroller.scrollTop, 600, 500);
    try {
      expect(anchor.getBoundingClientRect().top).toBe(-50);
      viewportHeight = 650;
      resize();
      expect(anchor.getBoundingClientRect().top).toBe(-50);
      expect(scroller.scrollTop).toBe(-300);
      // A subsequent user scroll replaces the old reading anchor.
      scroller.scrollTop = -350;
      scroller.dispatchEvent(new Event("scroll"));
      expect(anchor.getBoundingClientRect().top).toBe(0);
      viewportHeight = 500;
      resize();
      expect(anchor.getBoundingClientRect().top).toBe(0);
    } finally {
      disconnect();
    }
  });

  it("holds the current reading position across streamed text updates between wheel gestures", async () => {
    const { scroller, anchor, disconnect } = fixture();
    try {
      const text = document.createTextNode("first");
      scroller.firstElementChild!.append(text);
      await Promise.resolve();
      scroller.scrollTop = -500;
      scroller.dispatchEvent(new Event("scroll"));
      const offset = anchor.getBoundingClientRect().top;
      anchor.getBoundingClientRect = () =>
        new DOMRect(0, -scroller.scrollTop - 678, 600, 500);
      text.data += " next";
      await Promise.resolve();
      expect(anchor.getBoundingClientRect().top).toBe(offset);
    } finally {
      disconnect();
    }
  });

  it("honors return to latest before restored history changes the layout", async () => {
    const { scroller, addBubble, disconnect } = fixture();
    try {
      addBubble("newest-reply", 250, 250);
      scroller.scrollTop = 0;
      scroller.dispatchEvent(new Event("qwenpaw:chat-scroll-to-latest"));
      await Promise.resolve();
      expect(scroller.scrollTop).toBe(0);
    } finally {
      disconnect();
    }
  });

  it("releases the reading anchor before explicit bottom follow and new output", async () => {
    const { scroller, addBubble, disconnect } = fixture();
    const control = attachBottomFollow(scroller, vi.fn());
    try {
      scroller.dispatchEvent(new WheelEvent("wheel", { deltaY: -450 }));
      scroller.scrollTop = -450;
      scroller.dispatchEvent(new Event("scroll"));
      control.resume();
      addBubble("next-output", 250, 250);
      await Promise.resolve();
      expect(scroller.scrollTop).toBe(0);
    } finally {
      control.dispose();
      disconnect();
    }
  });

  it("keeps following the newest message after an explicit scroll to bottom", () => {
    const { scroller, resize, disconnect } = fixture();
    try {
      scroller.scrollTop = 0;
      scroller.dispatchEvent(new Event("scroll"));
      resize();
      expect(scroller.scrollTop).toBe(0);
    } finally {
      disconnect();
    }
  });
});

describe("getNextReverseScrollTop", () => {
  it("moves a reverse list toward the newest message", () => {
    expect(getNextReverseScrollTop(-420, 1200, 500, 120, 0)).toBe(-300);
  });

  it("clamps downward scrolling to the newest message", () => {
    expect(getNextReverseScrollTop(-40, 1200, 500, 120, 0)).toBe(0);
  });

  it("clamps upward scrolling to the oldest message", () => {
    expect(getNextReverseScrollTop(-650, 1200, 500, -120, 0)).toBe(-700);
  });

  it("normalizes line and page wheel deltas", () => {
    expect(getNextReverseScrollTop(-400, 1200, 500, 2, 1)).toBe(-368);
    expect(getNextReverseScrollTop(-600, 1200, 500, 1, 2)).toBe(-100);
  });
});

describe("durable history scroll anchors", () => {
  it("does not treat a virtualized window edge as the history edge", () => {
    const scroller = document.createElement("div");
    const oldest = document.createElement("div");
    scroller.getBoundingClientRect = () =>
      ({ top: 50, bottom: 550 }) as DOMRect;

    expect(isOldestLoadedMessageVisible(scroller, null)).toBe(false);

    scroller.append(oldest);
    oldest.getBoundingClientRect = () => ({ top: -20, bottom: 20 }) as DOMRect;
    expect(isOldestLoadedMessageVisible(scroller, oldest)).toBe(false);
  });

  it("detects when the oldest loaded message enters the viewport", () => {
    const scroller = document.createElement("div");
    const oldest = document.createElement("div");
    scroller.append(oldest);
    scroller.getBoundingClientRect = () =>
      ({ top: 50, bottom: 550 }) as DOMRect;
    oldest.getBoundingClientRect = () => ({ top: 166, bottom: 250 }) as DOMRect;

    expect(isOldestLoadedMessageVisible(scroller, oldest)).toBe(true);
  });

  it("waits for the top of a tall oldest message", () => {
    const scroller = document.createElement("div");
    const oldest = document.createElement("div");
    scroller.append(oldest);
    scroller.getBoundingClientRect = () =>
      ({ top: 50, bottom: 550 }) as DOMRect;
    oldest.getBoundingClientRect = () =>
      ({ top: -600, bottom: 300 }) as DOMRect;

    expect(isOldestLoadedMessageVisible(scroller, oldest)).toBe(false);
  });

  it("restores the same message viewport offset after prepend", () => {
    const scroller = document.createElement("div");
    const anchor = document.createElement("div");
    anchor.id = "message-1";
    anchor.dataset.role = "user";
    scroller.append(anchor);
    document.body.append(scroller);
    scroller.scrollTop = -650;
    scroller.getBoundingClientRect = () =>
      ({ top: 50, bottom: 550 }) as DOMRect;
    anchor.getBoundingClientRect = () => ({ top: 100, bottom: 140 }) as DOMRect;

    const captured = captureMessageScrollAnchor(scroller);
    expect(captured).toEqual({ id: "message-1", offsetTop: 50 });

    // The retained live tree can still own a bubble with this same ID.
    scroller.before(anchor.cloneNode());
    anchor.getBoundingClientRect = () => ({ top: 130, bottom: 170 }) as DOMRect;
    expect(restoreMessageScrollAnchor(scroller, captured!)).toBe(true);
    expect(scroller.scrollTop).toBe(-620);
  });
});

function setElementMetrics(
  element: HTMLElement,
  scrollHeight: number,
  clientHeight: number,
): void {
  Object.defineProperties(element, {
    scrollHeight: { configurable: true, value: scrollHeight },
    clientHeight: { configurable: true, value: clientHeight },
  });
}

function createReverseScroller(): {
  content: HTMLElement;
  root: HTMLElement;
  scroller: HTMLElement;
} {
  const root = document.createElement("div");
  const scroller = document.createElement("div");
  const content = document.createElement("div");

  scroller.className =
    "qwenpaw-bubble-list-order-desc " +
    "qwenpaw-chat-anywhere-message-list-bubble-scroll";
  scroller.append(content);
  root.append(scroller);
  document.body.append(root);
  setElementMetrics(scroller, 1200, 500);

  return { content, root, scroller };
}

describe("scrollReverseMessageList", () => {
  it("does not resolve styles for non-scrollable message ancestors", () => {
    const { content, root, scroller } = createReverseScroller();
    const getComputedStyleSpy = vi.spyOn(window, "getComputedStyle");
    scroller.scrollTop = -420;

    expect(scrollReverseMessageList(root, content, 100, 0)).toBe(true);
    expect(getComputedStyleSpy).not.toHaveBeenCalled();

    getComputedStyleSpy.mockRestore();
  });

  it("applies wheel movement to the SDK reverse scroller", () => {
    const { content, root, scroller } = createReverseScroller();
    scroller.scrollTop = -420;

    expect(scrollReverseMessageList(root, content, 120, 0)).toBe(true);
    expect(scroller.scrollTop).toBe(-300);
  });

  it("handles subpixel trackpad movement over SVG message content", () => {
    const { content, root, scroller } = createReverseScroller();
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    content.append(svg);
    scroller.scrollTop = -10;

    expect(scrollReverseMessageList(root, svg, 0.5, 0)).toBe(true);
    expect(scroller.scrollTop).toBe(-9.5);
  });

  it("does not capture wheel input already handled by a nested scroller", () => {
    const { content, root, scroller } = createReverseScroller();
    const nestedScroller = document.createElement("div");
    nestedScroller.style.overflowY = "auto";
    nestedScroller.append(content);
    scroller.append(nestedScroller);
    setElementMetrics(nestedScroller, 400, 200);
    nestedScroller.scrollTop = 50;
    scroller.scrollTop = -420;

    expect(scrollReverseMessageList(root, content, 100, 0)).toBe(false);
    expect(scroller.scrollTop).toBe(-420);
  });

  it("ignores wheel input outside the message scroller", () => {
    const { root, scroller } = createReverseScroller();
    const outside = document.createElement("div");
    root.append(outside);
    scroller.scrollTop = -420;

    expect(scrollReverseMessageList(root, outside, 100, 0)).toBe(false);
    expect(scroller.scrollTop).toBe(-420);
  });
});

describe("getUnscrollableHistoryTarget", () => {
  it("loads one older page when the visible history cannot scroll", () => {
    const { content, root, scroller } = createReverseScroller();
    const oldest = document.createElement("div");
    scroller.append(oldest);
    setElementMetrics(scroller, 500, 500);
    scroller.getBoundingClientRect = () => ({ top: 0, bottom: 500 }) as DOMRect;
    oldest.getBoundingClientRect = () => ({ top: 100, bottom: 200 }) as DOMRect;

    expect(getUnscrollableHistoryTarget(root, content, oldest, -120)).toBe(
      scroller,
    );
  });

  it("ignores the newest direction and an already scrollable list", () => {
    const { content, root, scroller } = createReverseScroller();
    const oldest = document.createElement("div");
    scroller.append(oldest);
    scroller.getBoundingClientRect = () => ({ top: 0, bottom: 500 }) as DOMRect;
    oldest.getBoundingClientRect = () => ({ top: 100, bottom: 200 }) as DOMRect;

    expect(getUnscrollableHistoryTarget(root, content, oldest, 120)).toBeNull();
    expect(
      getUnscrollableHistoryTarget(root, content, oldest, -120),
    ).toBeNull();
  });

  it("lets a nested scroller consume the history-direction wheel", () => {
    const { content, root, scroller } = createReverseScroller();
    const nestedScroller = document.createElement("div");
    const oldest = document.createElement("div");
    nestedScroller.style.overflowY = "auto";
    nestedScroller.append(content);
    scroller.append(nestedScroller, oldest);
    setElementMetrics(scroller, 500, 500);
    setElementMetrics(nestedScroller, 400, 200);
    nestedScroller.scrollTop = 50;
    scroller.getBoundingClientRect = () => ({ top: 0, bottom: 500 }) as DOMRect;
    oldest.getBoundingClientRect = () => ({ top: 100, bottom: 200 }) as DOMRect;

    expect(
      getUnscrollableHistoryTarget(root, content, oldest, -120),
    ).toBeNull();
  });
});

describe("getUnscrollableNewerHistoryTarget", () => {
  it("detects the newest edge of a reverse message list", () => {
    const { content, root, scroller } = createReverseScroller();
    const newest = document.createElement("div");
    scroller.append(newest);
    scroller.scrollTop = 0;
    scroller.getBoundingClientRect = () => ({ top: 0, bottom: 500 }) as DOMRect;
    newest.getBoundingClientRect = () => ({ top: 300, bottom: 400 }) as DOMRect;

    expect(getUnscrollableNewerHistoryTarget(root, content, newest, 120)).toBe(
      scroller,
    );
  });

  it("waits until the list reaches the newest edge", () => {
    const { content, root, scroller } = createReverseScroller();
    const newest = document.createElement("div");
    scroller.append(newest);
    scroller.scrollTop = -50;
    scroller.getBoundingClientRect = () => ({ top: 0, bottom: 500 }) as DOMRect;
    newest.getBoundingClientRect = () => ({ top: 300, bottom: 400 }) as DOMRect;

    expect(
      getUnscrollableNewerHistoryTarget(root, content, newest, 120),
    ).toBeNull();
    expect(
      getUnscrollableNewerHistoryTarget(root, content, newest, -120),
    ).toBeNull();
  });
});
