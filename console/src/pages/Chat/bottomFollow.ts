import { SCROLL_TO_LATEST_EVENT } from "./messageScroll";

export const BOTTOM_THRESHOLD_PX = 24;
const KEY_SCROLL_LINE_PX = 40;

export function distanceFromBottom(scroll: HTMLElement): number {
  return scroll.className.includes("bubble-list-order-desc")
    ? Math.max(0, -scroll.scrollTop)
    : Math.max(0, scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop);
}

function hasScrollableAncestor(
  target: HTMLElement,
  scroll: HTMLElement,
): boolean {
  let ancestor: HTMLElement | null = target;
  while (ancestor && ancestor !== scroll) {
    const overflowY = getComputedStyle(ancestor).overflowY;
    if (
      (overflowY === "auto" ||
        overflowY === "scroll" ||
        overflowY === "overlay") &&
      ancestor.clientHeight > 0 &&
      ancestor.scrollHeight > ancestor.clientHeight
    )
      return true;
    ancestor = ancestor.parentElement;
  }
  return false;
}

export type BottomFollowController = ReturnType<typeof attachBottomFollow>;

/** Own live following independently of SDK message insertion effects. */
export function attachBottomFollow(
  scroll: HTMLElement,
  onDistance: (away: boolean) => void,
) {
  let following = true;
  let savedTop = scroll.scrollTop;
  let manualUntil = 0;
  let pointerDown = false;
  let frame = 0;
  let disposed = false;
  const bottom = () => {
    scroll.scrollTop = scroll.className.includes("bubble-list-order-desc")
      ? 0
      : Math.max(0, scroll.scrollHeight - scroll.clientHeight);
    savedTop = scroll.scrollTop;
    onDistance(false);
  };
  const reconcile = () => {
    frame = 0;
    if (disposed) return;
    if (following) bottom();
    else onDistance(distanceFromBottom(scroll) > BOTTOM_THRESHOLD_PX);
  };
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(reconcile);
  };
  const resume = () => {
    following = true;
    manualUntil = 0;
    scroll.dispatchEvent(new Event(SCROLL_TO_LATEST_EVENT));
    bottom();
    schedule();
  };
  const input = () => {
    manualUntil = performance.now() + 250;
    // Pause before the browser applies the gesture. Its scroll event decides
    // whether the reader has actually left the 24px bottom zone.
    following = false;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      frame = 0;
      onScroll();
    });
  };
  const keydown = (event: KeyboardEvent) => {
    const { key, target, shiftKey } = event;
    if (
      event.defaultPrevented ||
      !(target instanceof HTMLElement) ||
      !scroll.contains(target)
    )
      return;
    const pageUp = key === "PageUp" || (key === " " && shiftKey);
    const away = key === "ArrowUp" || key === "Home" || pageUp;
    if (!away && !["ArrowDown", "PageDown", "End", " "].includes(key)) return;
    if (
      target !== scroll &&
      (target.isContentEditable ||
        target.closest("input, textarea, select, [contenteditable='true']"))
    )
      return;
    if (target !== scroll && hasScrollableAncestor(target, scroll)) return;

    const modified = event.altKey || event.ctrlKey || event.metaKey;
    if (key === "End" && !modified && !shiftKey) {
      // Layout changes can interrupt a native jump before it reaches bottom.
      event.preventDefault();
      resume();
      return;
    }
    input();
    if (
      target !== scroll ||
      modified ||
      (shiftKey && key !== " ") ||
      !away ||
      distanceFromBottom(scroll) > BOTTOM_THRESHOLD_PX
    )
      return;

    // Leave the follow zone before a streamed update can interrupt native
    // smooth scrolling. Outside this zone the browser handles the keys.
    const top = scroll.className.includes("bubble-list-order-desc")
      ? Math.min(0, scroll.clientHeight - scroll.scrollHeight)
      : 0;
    const step = pageUp ? scroll.clientHeight * 0.875 : KEY_SCROLL_LINE_PX;
    const next = key === "Home" ? top : Math.max(top, scroll.scrollTop - step);
    if (next >= scroll.scrollTop) return;
    event.preventDefault();
    scroll.scrollTop = next;
    onScroll();
  };
  const isManual = () => pointerDown || performance.now() < manualUntil;
  const onScroll = () => {
    const distance = distanceFromBottom(scroll);
    if (isManual()) {
      following = distance <= BOTTOM_THRESHOLD_PX;
      savedTop = scroll.scrollTop;
    } else if (
      !following &&
      distance <= BOTTOM_THRESHOLD_PX &&
      savedTop !== scroll.scrollTop
    ) {
      // The SDK may force the newest edge when a response card is inserted.
      // A detached reader must retain their position instead.
      scroll.scrollTop = savedTop;
      return;
    } else if (!following) {
      savedTop = scroll.scrollTop;
    }
    onDistance(!following && distanceFromBottom(scroll) > BOTTOM_THRESHOLD_PX);
  };
  const pointerStart = () => {
    pointerDown = true;
    input();
  };
  const pointerEnd = () => {
    if (!pointerDown) return;
    pointerDown = false;
    manualUntil = performance.now() + 250;
  };
  const navigate = () => {
    following = false;
    manualUntil = 0;
    savedTop = scroll.scrollTop;
    onScroll();
  };
  const resize = new ResizeObserver(schedule);
  const observeChildren = () => {
    resize.disconnect();
    resize.observe(scroll);
    Array.from(scroll.children).forEach((child) => resize.observe(child));
    schedule();
  };
  const mutations = new MutationObserver((records) => {
    if (records.some((record) => record.target === scroll)) observeChildren();
    else schedule();
  });
  mutations.observe(scroll, {
    childList: true,
    subtree: true,
    characterData: true,
  });
  scroll.addEventListener("scroll", onScroll);
  scroll.addEventListener("wheel", input, { passive: true });
  scroll.addEventListener("touchmove", input, { passive: true });
  scroll.addEventListener("pointerdown", pointerStart);
  document.addEventListener("pointerup", pointerEnd);
  document.addEventListener("pointercancel", pointerEnd);
  scroll.addEventListener("keydown", keydown);
  scroll.addEventListener("chat-history-navigated", navigate);
  observeChildren();
  bottom();
  return {
    resume,
    /** Capture listeners run before onScroll, so judge a live gesture here. */
    isFollowing(target: HTMLElement): boolean {
      if (disposed || target !== scroll) return false;
      return isManual()
        ? distanceFromBottom(scroll) <= BOTTOM_THRESHOLD_PX
        : following;
    },
    dispose() {
      disposed = true;
      cancelAnimationFrame(frame);
      resize.disconnect();
      mutations.disconnect();
      scroll.removeEventListener("scroll", onScroll);
      scroll.removeEventListener("wheel", input);
      scroll.removeEventListener("touchmove", input);
      scroll.removeEventListener("pointerdown", pointerStart);
      document.removeEventListener("pointerup", pointerEnd);
      document.removeEventListener("pointercancel", pointerEnd);
      scroll.removeEventListener("keydown", keydown);
      scroll.removeEventListener("chat-history-navigated", navigate);
    },
  };
}
