export interface ReadingAnchor {
  bottom: boolean;
  key?: string;
  offset?: number;
  scrollTop: number;
}

/** View-local geometry; no backend or SDK state is involved. */
export function createReadingPosition(
  viewport: HTMLElement,
  content: HTMLElement,
  canFollow = () => true,
) {
  let anchor: ReadingAnchor = { bottom: true, scrollTop: 0 };
  // Chrome may keep a highlighted range after Back to latest. Let that
  // specific selection remain copyable without suspending follow again.
  // Live ranges mutate when React replaces text. Compare immutable endpoints.
  let followedSelection: StaticRangeInit | undefined;
  const selectedRange = () => {
    const selection = content.ownerDocument.getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return;
    const range = selection.getRangeAt(0);
    if (range.intersectsNode(content)) return range;
  };
  let control:
    | { element: HTMLElement; offset: number; whileFocused: boolean }
    | undefined;
  const rows = () =>
    Array.from(
      content.querySelectorAll<HTMLElement>("[data-conversation-anchor]"),
    );
  const capture = (): ReadingAnchor => {
    const top = viewport.getBoundingClientRect().top;
    const row = rows().find(
      (element) => element.getBoundingClientRect().bottom > top,
    );
    return {
      // scrollHeight and clientHeight are rounded separately. At browser
      // zoom the bottom can still report a gap just over one CSS pixel.
      bottom:
        canFollow() &&
        viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 2,
      scrollTop: viewport.scrollTop,
      ...(row
        ? {
            key: row.dataset.conversationAnchor,
            offset: row.getBoundingClientRect().top - top,
          }
        : {}),
    };
  };
  const restore = (requested?: ReadingAnchor) => {
    if (
      requested ||
      (control?.whileFocused &&
        control.element !== content.ownerDocument.activeElement)
    )
      control = undefined;
    else if (anchor.bottom) {
      const range = selectedRange();
      if (
        !range ||
        range.startContainer !== followedSelection?.startContainer ||
        range.endContainer !== followedSelection.endContainer ||
        range.startOffset !== followedSelection.startOffset ||
        range.endOffset !== followedSelection.endOffset
      )
        followedSelection = undefined;
      if (range && !followedSelection) {
        // A reader selecting text has left follow mode once new output grows.
        anchor = capture();
        return;
      }
    }
    const next = requested ?? anchor;
    anchor = next;
    if (control?.element.isConnected && content.contains(control.element)) {
      const bounds = viewport.getBoundingClientRect();
      const rect = control.element.getBoundingClientRect();
      // The latest-message button can shrink the viewport after expansion.
      // Keep the summary and its focus ring inside the visible scroll area.
      const limit = Math.max(
        0,
        bounds.bottom - bounds.top - (rect.bottom - rect.top) - 4,
      );
      control.offset = Math.max(0, Math.min(control.offset, limit));
      viewport.scrollTop += rect.top - bounds.top - control.offset;
    } else if (next.bottom) {
      viewport.scrollTop = Math.max(
        0,
        viewport.scrollHeight - viewport.clientHeight,
      );
    } else {
      const row = rows().find(
        (element) => element.dataset.conversationAnchor === next.key,
      );
      if (row && next.offset !== undefined)
        viewport.scrollTop +=
          row.getBoundingClientRect().top -
          viewport.getBoundingClientRect().top -
          next.offset;
      else viewport.scrollTop = next.scrollTop;
    }
    anchor = capture();
  };
  return {
    activeUser() {
      const users = Array.from(
        content.querySelectorAll<HTMLElement>("[data-conversation-user]"),
      );
      if (capture().bottom)
        return users[users.length - 1]?.dataset.conversationUser;
      const top = viewport.getBoundingClientRect().top;
      // scrollTop can round down while row coordinates stay fractional.
      const current = [...users]
        .reverse()
        .find((row) => row.getBoundingClientRect().top < top + 1);
      return (current ?? users[0])?.dataset.conversationUser;
    },
    capture,
    restore,
    onSelectionStart() {
      followedSelection = undefined;
    },
    onScroll() {
      // A programmatic scroll can arrive after Markdown grows, before
      // ResizeObserver restores the bottom. The reader has not moved.
      if (
        anchor.bottom &&
        anchor.scrollTop > 0 &&
        viewport.scrollTop === anchor.scrollTop
      )
        return;
      // A scroll queued before the click may arrive after preserveControl.
      // Keep the anchor through subpixel rounding, not actual navigation.
      if (control && Math.abs(viewport.scrollTop - anchor.scrollTop) <= 1)
        return;
      control = undefined;
      anchor = capture();
    },
    preserveControl(element: HTMLElement, whileFocused = false) {
      control = {
        element,
        whileFocused,
        offset:
          element.getBoundingClientRect().top -
          viewport.getBoundingClientRect().top,
      };
      anchor = { ...capture(), bottom: false };
    },
    scrollToBottom() {
      const range = selectedRange();
      followedSelection = range && {
        startContainer: range.startContainer,
        startOffset: range.startOffset,
        endContainer: range.endContainer,
        endOffset: range.endOffset,
      };
      control = undefined;
      restore({ bottom: true, scrollTop: 0 });
    },
    locate(key: string) {
      const row = rows().find(
        (element) => element.dataset.conversationAnchor === key,
      );
      if (!row) return false;
      control = undefined;
      viewport.scrollTop +=
        row.getBoundingClientRect().top - viewport.getBoundingClientRect().top;
      anchor = capture();
      return true;
    },
  };
}
