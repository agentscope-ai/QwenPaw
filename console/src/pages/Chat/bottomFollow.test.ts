import { afterEach, describe, expect, it, vi } from "vitest";
import { attachBottomFollow, distanceFromBottom } from "./bottomFollow";

describe("Chat bottom following", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.replaceChildren();
  });
  function setup(reverse = false) {
    const frames = new Map<number, FrameRequestCallback>();
    let id = 0;
    let changed = () => {};
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    vi.stubGlobal("requestAnimationFrame", (fn: FrameRequestCallback) => {
      frames.set(++id, fn);
      return id;
    });
    vi.stubGlobal("cancelAnimationFrame", (key: number) => frames.delete(key));
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(fn: () => void) {
          changed = fn;
        }
        observe() {}
        disconnect() {}
      },
    );
    const scroll = document.createElement("div");
    if (reverse) scroll.className = "bubble-list-order-desc";
    document.body.append(scroll);
    let height = 1000;
    Object.defineProperties(scroll, {
      clientHeight: { value: 400 },
      scrollHeight: { get: () => height },
    });
    const report = vi.fn();
    const control = attachBottomFollow(scroll, report);
    const flush = () => {
      const pending = [...frames.values()];
      frames.clear();
      pending.forEach((fn) => fn(now));
    };
    return {
      scroll,
      report,
      control,
      flush,
      grow: () => {
        height += 300;
        changed();
      },
      tick: () => {
        now += 300;
      },
      manual: (top: number) => {
        scroll.dispatchEvent(new WheelEvent("wheel", { deltaY: -100 }));
        scroll.scrollTop = top;
        scroll.dispatchEvent(new Event("scroll"));
        flush();
      },
    };
  }
  it.each([false, true])(
    "starts pinned and hides the button, reverse=%s",
    (reverse) => {
      const s = setup(reverse);
      s.flush();
      expect(distanceFromBottom(s.scroll)).toBe(0);
      expect(s.report).toHaveBeenLastCalledWith(false);
      s.grow();
      s.flush();
      expect(distanceFromBottom(s.scroll)).toBe(0);
      s.control.dispose();
    },
  );
  it("follows within 24px but detaches beyond it", () => {
    const s = setup();
    s.flush();
    s.manual(580);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(900);
    s.manual(850);
    s.tick();
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(850);
    expect(s.report).toHaveBeenLastCalledWith(true);
    s.control.resume();
    s.grow();
    s.flush();
    expect(distanceFromBottom(s.scroll)).toBe(0);
    s.control.dispose();
  });

  it("does not treat a composer pointer release as a manual return to latest", () => {
    const s = setup(true);
    s.manual(-200);
    s.tick();
    // The press belongs to the composer, outside the message scroller.
    const composer = document.createElement("button");
    document.body.append(composer);
    composer.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    composer.dispatchEvent(new Event("pointerup", { bubbles: true }));
    // Clearing the composer can clamp the list before resize delivery.
    s.scroll.scrollTop = 0;
    s.scroll.dispatchEvent(new Event("scroll"));
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(-200);
    expect(s.report).toHaveBeenLastCalledWith(true);
    s.control.resume();
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(0);
    s.control.dispose();
  });
  it("lets keyboard scrolling leave the bottom while content grows", () => {
    const s = setup(true);
    s.scroll.tabIndex = 0;
    s.scroll.focus();
    s.flush();

    const up = new KeyboardEvent("keydown", {
      key: "ArrowUp",
      cancelable: true,
    });
    s.scroll.dispatchEvent(up);
    expect(up.defaultPrevented).toBe(true);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(-40);

    const nextUp = new KeyboardEvent("keydown", {
      key: "ArrowUp",
      cancelable: true,
    });
    s.scroll.dispatchEvent(nextUp);
    expect(nextUp.defaultPrevented).toBe(false);
    s.tick();
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(-40);

    const end = new KeyboardEvent("keydown", { key: "End", cancelable: true });
    s.scroll.dispatchEvent(end);
    expect(end.defaultPrevented).toBe(true);
    expect(s.scroll.scrollTop).toBe(0);
    expect(s.report).toHaveBeenLastCalledWith(false);
    s.tick();
    s.scroll.scrollTop = -4;
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(0);
    s.control.dispose();
  });
  it("keeps following if an upward key does not move the viewport", () => {
    const s = setup();
    s.flush();
    const button = s.scroll.appendChild(document.createElement("button"));
    button.focus();
    const home = new KeyboardEvent("keydown", {
      key: "Home",
      bubbles: true,
      cancelable: true,
    });
    button.dispatchEvent(home);
    expect(home.defaultPrevented).toBe(false);
    s.flush();
    s.tick();
    s.grow();
    s.flush();
    expect(distanceFromBottom(s.scroll)).toBe(0);
    s.control.dispose();
  });
  it("jumps to the latest and follows growth on End from a message button", () => {
    const s = setup();
    s.flush();
    s.manual(100);
    s.tick();

    const copy = s.scroll.appendChild(document.createElement("button"));
    copy.focus();
    const end = new KeyboardEvent("keydown", {
      key: "End",
      bubbles: true,
      cancelable: true,
    });
    copy.dispatchEvent(end);
    expect(end.defaultPrevented).toBe(true);
    expect(s.scroll.scrollTop).toBe(600);
    expect(s.report).toHaveBeenLastCalledWith(false);

    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(900);
    s.control.dispose();
  });
  it("keeps End in a nested vertical scroller native", () => {
    const s = setup();
    s.flush();
    s.manual(100);

    const output = document.createElement("pre");
    output.tabIndex = 0;
    output.style.overflowY = "auto";
    Object.defineProperties(output, {
      clientHeight: { value: 300 },
      scrollHeight: { value: 2400 },
    });
    s.scroll.append(output);
    output.focus();

    const end = new KeyboardEvent("keydown", {
      key: "End",
      bubbles: true,
      cancelable: true,
    });
    output.dispatchEvent(end);

    expect(end.defaultPrevented).toBe(false);
    expect(s.scroll.scrollTop).toBe(100);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(100);
    expect(s.report).toHaveBeenLastCalledWith(true);
    s.control.dispose();
  });
  it("leaves modified End and End in an editor to the browser", () => {
    const s = setup();
    s.flush();
    s.manual(100);

    const shiftEnd = new KeyboardEvent("keydown", {
      key: "End",
      shiftKey: true,
      cancelable: true,
    });
    s.scroll.dispatchEvent(shiftEnd);
    expect(shiftEnd.defaultPrevented).toBe(false);

    const editor = s.scroll.appendChild(document.createElement("textarea"));
    editor.focus();
    const end = new KeyboardEvent("keydown", {
      key: "End",
      bubbles: true,
      cancelable: true,
    });
    editor.dispatchEvent(end);
    expect(end.defaultPrevented).toBe(false);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(100);
    s.control.dispose();
  });
  it("leaves modified navigation keys to the browser", () => {
    const s = setup(true);
    s.flush();
    s.scroll.focus();

    const commandUp = new KeyboardEvent("keydown", {
      key: "ArrowUp",
      metaKey: true,
      cancelable: true,
    });
    s.scroll.dispatchEvent(commandUp);
    expect(commandUp.defaultPrevented).toBe(false);
    expect(s.scroll.scrollTop).toBe(0);

    s.scroll.scrollTop = -400;
    s.scroll.dispatchEvent(new Event("scroll"));
    s.tick();
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(-400);
    s.control.dispose();
  });
  it("keeps Shift+Space as a manual page-up gesture", () => {
    const s = setup(true);
    s.flush();
    s.scroll.focus();

    const pageUp = new KeyboardEvent("keydown", {
      key: " ",
      shiftKey: true,
      cancelable: true,
    });
    s.scroll.dispatchEvent(pageUp);
    expect(pageUp.defaultPrevented).toBe(true);
    expect(s.scroll.scrollTop).toBe(-350);
    s.control.dispose();
  });
  it("rejects SDK insertion scroll while detached, including after completion", () => {
    const s = setup(true);
    s.flush();
    s.manual(-100);
    s.tick();
    s.scroll.scrollTop = 0;
    s.scroll.dispatchEvent(new Event("scroll"));
    expect(s.scroll.scrollTop).toBe(-100);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(-100);
    s.manual(0);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(0);
    s.control.dispose();
  });

  it("does not resume following when a message button causes a scroll", () => {
    const s = setup(true);
    s.flush();
    s.manual(-100);
    s.tick();
    const button = s.scroll.appendChild(document.createElement("button"));
    button.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
    document.dispatchEvent(new MouseEvent("pointerup"));
    s.scroll.scrollTop = 0;
    s.scroll.dispatchEvent(new Event("scroll"));
    expect(s.scroll.scrollTop).toBe(-100);
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(-100);
    s.control.dispose();
  });

  it("keeps following when a message button is clicked at the bottom", () => {
    const s = setup(true);
    s.flush();
    const button = s.scroll.appendChild(document.createElement("button"));
    button.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
    document.dispatchEvent(new MouseEvent("pointerup"));
    s.grow();
    s.flush();
    expect(s.report).toHaveBeenLastCalledWith(false);
    expect(s.scroll.scrollTop).toBe(0);
    s.control.dispose();
  });

  it("resumes following when a scrollbar drag reaches the bottom", () => {
    const s = setup(true);
    s.flush();
    s.manual(-100);
    s.tick();
    s.scroll.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
    s.scroll.scrollTop = 0;
    s.scroll.dispatchEvent(new Event("scroll"));
    document.dispatchEvent(new MouseEvent("pointerup"));
    s.grow();
    s.flush();
    expect(s.report).toHaveBeenLastCalledWith(false);
    expect(s.scroll.scrollTop).toBe(0);
    s.control.dispose();
  });
  it("keeps a directory target and cleans up pending frames", () => {
    const s = setup();
    s.flush();
    s.scroll.scrollTop = 100;
    s.scroll.dispatchEvent(new Event("chat-history-navigated"));
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(100);
    s.control.dispose();
    s.grow();
    s.flush();
    expect(s.scroll.scrollTop).toBe(100);
  });
});
