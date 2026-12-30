import { describe, expect, it } from "vitest";
import { createReadingPosition } from "./readingPosition";

function geometry() {
  const viewport = document.createElement("div");
  const content = document.createElement("div");
  viewport.append(content);
  document.body.append(viewport);
  let height = 1000;
  Object.defineProperties(viewport, {
    scrollHeight: { get: () => height },
    clientHeight: { get: () => 200 },
  });
  viewport.getBoundingClientRect = () => ({ top: 10, bottom: 210 }) as DOMRect;
  const offsets = new Map<string, number>();
  const add = (key: string, top: number) => {
    const row = document.createElement("section");
    row.dataset.conversationAnchor = key;
    offsets.set(key, top);
    row.getBoundingClientRect = () =>
      ({
        top: 10 + offsets.get(key)! - viewport.scrollTop,
        bottom: 110 + offsets.get(key)! - viewport.scrollTop,
      }) as DOMRect;
    content.append(row);
    return row;
  };
  add("first", 0);
  add("middle", 400);
  add("last", 900);
  return {
    viewport,
    content,
    offsets,
    add,
    setHeight(value: number) {
      height = value;
    },
    owner: createReadingPosition(viewport, content),
  };
}

describe("conversation reading position", () => {
  it("tracks the user turn preceding the viewport, including replies and the bottom", () => {
    const { owner, viewport, content } = geometry();
    const rows = content.querySelectorAll<HTMLElement>("section");
    rows[0].dataset.conversationUser = "user-first";
    rows[2].dataset.conversationUser = "user-last";
    try {
      viewport.scrollTop = 450;
      expect(owner.activeUser()).toBe("user-first");
      rows[1].dataset.conversationUser = "user-middle";
      viewport.scrollTop = 399.6;
      expect(owner.activeUser()).toBe("user-middle");
      rows[1].removeAttribute("data-conversation-user");
      viewport.scrollTop = 800;
      expect(owner.activeUser()).toBe("user-last");
      rows[2].remove();
      expect(owner.activeUser()).toBe("user-first");
      rows[0].removeAttribute("data-conversation-user");
      expect(owner.activeUser()).toBeUndefined();
    } finally {
      viewport.remove();
    }
  });

  it("keeps a selected reply in view during growth until explicitly returning to the latest message", () => {
    const { viewport, content, owner, setHeight } = geometry();
    const selection = window.getSelection()!;
    try {
      owner.restore();
      const reply = content.lastElementChild!;
      reply.textContent = "Selected reply";
      selection.selectAllChildren(reply);
      setHeight(1200);
      owner.restore();
      expect(viewport.scrollTop).toBe(800);
      selection.removeAllRanges();
      setHeight(1400);
      owner.restore();
      expect(viewport.scrollTop).toBe(800);
      owner.scrollToBottom();
      expect(viewport.scrollTop).toBe(1200);
      selection.selectAllChildren(reply);
      setHeight(1500);
      owner.scrollToBottom();
      expect(viewport.scrollTop).toBe(1300);
      // SelectableAnswer restores the same endpoints with a fresh Range.
      selection.selectAllChildren(reply);
      setHeight(1600);
      owner.restore();
      expect(viewport.scrollTop).toBe(1400);
      expect(selection.toString()).toBe("Selected reply");
      selection.setBaseAndExtent(reply.firstChild!, 0, reply.firstChild!, 8);
      expect(selection.toString()).toBe("Selected");
      setHeight(1700);
      owner.restore();
      expect(viewport.scrollTop).toBe(1400);
    } finally {
      selection.removeAllRanges();
      viewport.remove();
    }
  });

  it("does not pause following for a selection in the composer", () => {
    const { viewport, owner, setHeight } = geometry();
    const editor = document.createElement("div");
    editor.contentEditable = "true";
    editor.textContent = "draft";
    document.body.append(editor);
    const selection = window.getSelection()!;
    try {
      owner.restore();
      selection.selectAllChildren(editor);
      setHeight(1400);
      owner.restore();
      expect(viewport.scrollTop).toBe(1200);
      expect(selection.toString()).toBe("draft");
    } finally {
      selection.removeAllRanges();
      viewport.remove();
      editor.remove();
    }
  });

  it("starts at recent messages and follows growth only while the reader stays at the bottom", () => {
    const { owner, viewport, setHeight } = geometry();
    try {
      owner.restore();
      expect(viewport.scrollTop).toBe(800);
      setHeight(1200);
      owner.restore();
      expect(viewport.scrollTop).toBe(1000);
      viewport.scrollTop = 400;
      owner.onScroll();
      setHeight(1400);
      owner.restore();
      expect(viewport.scrollTop).toBe(400);
      owner.scrollToBottom();
      expect(viewport.scrollTop).toBe(1200);
    } finally {
      viewport.remove();
    }
  });

  it("tolerates rounded geometry at browser zoom without swallowing two-pixel navigation", () => {
    const { owner, viewport, setHeight } = geometry();
    try {
      owner.restore();
      viewport.scrollTop = 798.89;
      owner.onScroll();
      expect(owner.capture().bottom).toBe(true);
      setHeight(1200);
      owner.restore();
      expect(viewport.scrollTop).toBe(1000);
      viewport.scrollTop = 998;
      owner.onScroll();
      expect(owner.capture().bottom).toBe(false);
    } finally {
      viewport.remove();
    }
  });

  it("keeps following when a queued bottom scroll arrives after a table grows but before resize", () => {
    const { owner, viewport, setHeight } = geometry();
    try {
      owner.restore();
      setHeight(1400);
      owner.onScroll();
      owner.restore();
      expect(viewport.scrollTop).toBe(1200);
      viewport.scrollTop -= 2;
      owner.onScroll();
      setHeight(1500);
      owner.restore();
      expect(viewport.scrollTop).toBe(1198);
    } finally {
      viewport.remove();
    }
  });

  it("respects small upward scrolls through stream and composer resizes but tolerates fractional pixels", () => {
    const { owner, viewport, setHeight } = geometry();
    try {
      owner.restore();
      viewport.scrollTop = 776;
      owner.onScroll();
      expect(owner.capture().bottom).toBe(false);
      setHeight(1120);
      owner.restore();
      expect(viewport.scrollTop).toBe(776);
      viewport.scrollTop = 919.5;
      owner.onScroll();
      expect(owner.capture().bottom).toBe(true);
      setHeight(1200);
      owner.restore();
      expect(viewport.scrollTop).toBe(1000);
    } finally {
      viewport.remove();
    }
  });
  it("preserves the visible row offset when older messages are prepended", () => {
    const { owner, viewport, offsets, setHeight } = geometry();
    try {
      viewport.scrollTop = 430;
      owner.onScroll();
      for (const [key, top] of offsets) offsets.set(key, top + 300);
      setHeight(1300);
      owner.restore();
      expect(viewport.scrollTop).toBe(730);
      expect(owner.capture()).toMatchObject({
        key: "middle",
        offset: -30,
        bottom: false,
      });
    } finally {
      viewport.remove();
    }
  });

  it("keeps an explicitly expanded control visible instead of following the growing bottom", () => {
    const { owner, viewport, content, setHeight } = geometry();
    const control = document.createElement("summary");
    content.append(control);
    control.getBoundingClientRect = () =>
      ({
        top: 920 - viewport.scrollTop,
        bottom: 940 - viewport.scrollTop,
      }) as DOMRect;
    try {
      owner.restore();
      owner.preserveControl(control);
      setHeight(1600);
      owner.restore();
      expect(viewport.scrollTop).toBe(800);
      owner.scrollToBottom();
      expect(viewport.scrollTop).toBe(1400);
    } finally {
      viewport.remove();
    }
  });

  it("keeps the disclosure in view when the latest-message control reduces the viewport", () => {
    const { owner, viewport, content, setHeight } = geometry();
    const control = document.createElement("summary");
    content.append(control);
    let bottom = 210;
    viewport.getBoundingClientRect = () => ({ top: 10, bottom }) as DOMRect;
    control.getBoundingClientRect = () =>
      ({
        top: 970 - viewport.scrollTop,
        bottom: 998 - viewport.scrollTop,
      }) as DOMRect;
    try {
      owner.restore();
      owner.preserveControl(control);
      setHeight(1400);
      bottom = 174;
      owner.restore();
      expect(control.getBoundingClientRect().bottom).toBeLessThanOrEqual(
        bottom,
      );
      const applied = viewport.scrollTop;
      owner.restore();
      expect(viewport.scrollTop).toBe(applied);
    } finally {
      viewport.remove();
    }
  });

  it("keeps the focused tool in a shrinking viewport until blur or manual navigation", () => {
    const { owner, viewport, content } = geometry();
    const tool = document.createElement("section");
    tool.tabIndex = 0;
    content.append(tool);
    let bottom = 210;
    viewport.getBoundingClientRect = () => ({ top: 10, bottom }) as DOMRect;
    tool.getBoundingClientRect = () =>
      ({
        top: 535 - viewport.scrollTop,
        bottom: 615 - viewport.scrollTop,
      }) as DOMRect;
    try {
      viewport.scrollTop = 420;
      owner.onScroll();
      tool.focus();
      owner.preserveControl(tool, true);
      bottom = 110;
      owner.restore();
      expect(tool.getBoundingClientRect().bottom).toBe(106);
      tool.blur();
      bottom = 100;
      owner.restore();
      expect(viewport.scrollTop).toBe(509);
      tool.focus();
      owner.preserveControl(tool, true);
      viewport.scrollTop = 100;
      owner.onScroll();
      owner.restore();
      expect(viewport.scrollTop).toBe(100);
    } finally {
      viewport.remove();
    }
  });

  it("ignores a queued fractional scroll at disclosure time but releases the anchor for real scrolling", () => {
    const { owner, viewport, content, setHeight } = geometry();
    const control = document.createElement("summary");
    content.append(control);
    control.getBoundingClientRect = () =>
      ({
        top: 920 - viewport.scrollTop,
        bottom: 940 - viewport.scrollTop,
      }) as DOMRect;
    try {
      owner.restore();
      owner.preserveControl(control);
      viewport.scrollTop = 799.5;
      owner.onScroll();
      setHeight(1400);
      owner.restore();
      expect(viewport.scrollTop).toBeCloseTo(800, 0);
      viewport.scrollTop = 1200;
      owner.onScroll();
      setHeight(1500);
      owner.restore();
      expect(viewport.scrollTop).toBe(1300);
    } finally {
      viewport.remove();
    }
  });

  it("restores a captured anchor and locates only known stable keys", () => {
    const { owner, viewport } = geometry();
    try {
      viewport.scrollTop = 420;
      const anchor = owner.capture();
      owner.scrollToBottom();
      owner.restore(anchor);
      expect(viewport.scrollTop).toBe(420);
      expect(owner.locate("missing")).toBe(false);
      expect(viewport.scrollTop).toBe(420);
      expect(owner.locate("first")).toBe(true);
      expect(viewport.scrollTop).toBe(0);
    } finally {
      viewport.remove();
    }
  });
});
