import {
  forwardRef,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { Button } from "antd";
import { ArrowDown, ArrowUp, LoaderCircle, RotateCw } from "lucide-react";
import type { HistoryWindowSnapshot } from "../runtime/historyWindow";
import {
  createReadingPosition,
  type ReadingAnchor,
} from "../runtime/readingPosition";
import styles from "./ConversationViewport.module.less";

export function HistoryButton({
  direction,
  history,
  onClick,
  onFocus,
  onBlur,
}: {
  direction: "older" | "newer" | "latest";
  history: Pick<HistoryWindowSnapshot, "phase" | "operation">;
  onClick(): void;
  onFocus?(event: React.FocusEvent<HTMLButtonElement>): void;
  onBlur?(): void;
}) {
  const { t } = useTranslation();
  const label = {
    older: t("chat.loadMore", "加载更早消息"),
    newer: t("chat.loadNewer", "加载较新消息"),
    latest: t("chat.backToLatest", "回到最新消息"),
  }[direction];
  const disabled = history.phase === "loading";
  const busy = disabled && history.operation === direction;
  const failed = history.phase === "error" && history.operation === direction;
  const Icon = busy
    ? LoaderCircle
    : failed
    ? RotateCw
    : direction === "older"
    ? ArrowUp
    : ArrowDown;
  const text = busy ? t("common.loading") : failed ? t("common.retry") : label;
  return (
    <Button
      className={`${styles.pill} ${styles[direction]}`}
      type="text"
      htmlType="button"
      autoInsertSpace={false}
      aria-label={label}
      aria-description={text === label ? undefined : text}
      aria-busy={busy || undefined}
      aria-disabled={disabled || undefined}
      onFocus={onFocus}
      onBlur={onBlur}
      onClick={() => {
        if (!disabled) onClick();
      }}
    >
      <Icon size={15} aria-hidden="true" />
      <span className={styles.caption} data-label={label}>
        <span>{text}</span>
      </span>
    </Button>
  );
}

export interface TimelineHandle {
  captureAnchor(): ReadingAnchor | undefined;
  restoreAnchor(anchor: ReadingAnchor): void;
  scrollToBottom(): void;
  /** Locate an already-loaded stable row key; does not fetch history. */
  locate(key: string): boolean;
  locateTool(instanceId: string): boolean;
}

export const ConversationViewport = forwardRef<
  TimelineHandle,
  {
    children: ReactNode;
    directory?: ReactNode;
    onOlder?: () => void;
    onNewer?: () => void;
    fillTarget?: string;
    className?: string;
    onLatest?: () => Promise<boolean>;
    loading?: boolean;
    history?: HistoryWindowSnapshot;
    welcome?: boolean;
    onActiveUser?(key: string | undefined): void;
    onInteraction?(): void;
  }
>(function ConversationViewport(
  {
    children,
    directory,
    onOlder,
    onNewer,
    fillTarget,
    className,
    onLatest,
    loading,
    history,
    welcome = false,
    onActiveUser,
    onInteraction,
  },
  ref,
) {
  const { t } = useTranslation();
  const viewport = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const position = useRef<ReturnType<typeof createReadingPosition>>();
  const [atBottom, setAtBottom] = useState(true);
  const [holdingLatest, setHoldingLatest] = useState(false);
  useLayoutEffect(() => {
    if (!holdingLatest) return;
    const release = () => setHoldingLatest(false);
    window.addEventListener("pointerup", release, true);
    window.addEventListener("pointercancel", release, true);
    window.addEventListener("blur", release);
    return () => {
      window.removeEventListener("pointerup", release, true);
      window.removeEventListener("pointercancel", release, true);
      window.removeEventListener("blur", release);
    };
  }, [holdingLatest]);
  const fillCount = useRef(0);
  const target = useRef(fillTarget);
  const lastTop = useRef(0);
  const hasNewer = useRef(false);
  const canLoadNewer = useRef(false);
  useLayoutEffect(() => {
    const node = viewport.current!;
    const body = content.current!;
    // Removing the paging control can clamp scrollTop before restore.
    if (
      canLoadNewer.current &&
      !history?.canLoadNewer &&
      history?.hasNewer &&
      lastTop.current > 0
    ) {
      const edge = lastTop.current + node.clientHeight;
      if (node.scrollHeight < edge) body.style.minHeight = `${edge}px`;
    } else if (history?.canLoadNewer || !history?.hasNewer || welcome) {
      body.style.minHeight = "";
    }
    canLoadNewer.current = !!history?.canLoadNewer;
    hasNewer.current = !!history?.hasNewer;
  }, [history?.canLoadNewer, history?.hasNewer, welcome]);
  useLayoutEffect(() => {
    target.current = fillTarget;
    fillCount.current = 0;
  }, [fillTarget]);
  useLayoutEffect(() => {
    const node = viewport.current;
    if (!node || !fillTarget || loading || !node.clientHeight) return;
    const frame = requestAnimationFrame(() => {
      if (!position.current?.locate(fillTarget)) return;
      sync();
      lastTop.current = node.scrollTop;
      if (
        onNewer &&
        fillCount.current < 2 &&
        node.scrollHeight - node.clientHeight - node.scrollTop < 2
      ) {
        fillCount.current++;
        onNewer();
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [fillTarget, loading, onNewer]);
  const activeCallback = useRef(onActiveUser);
  activeCallback.current = onActiveUser;
  const activeKey = useRef<string>();
  const latestFocus = useRef<HTMLElement | null>(null);
  const interactions = useRef(0);
  const interact = () => {
    target.current = undefined;
    interactions.current += 1;
    onInteraction?.();
  };
  const sync = () => {
    const scroll = viewport.current;
    const bottom = position.current?.capture().bottom ?? true;
    const fitsWithoutButton =
      scroll?.parentElement &&
      scroll.scrollHeight <= scroll.parentElement.clientHeight;
    setAtBottom(bottom || !!fitsWithoutButton);
    const key = position.current?.activeUser();
    if (key !== activeKey.current) {
      activeKey.current = key;
      activeCallback.current?.(key);
    }
  };
  const returnToLatest = () => {
    if (loading) return;
    if (onLatest) {
      const intent = interactions.current;
      void onLatest().then((ready) => {
        if (!ready || !position.current || intent !== interactions.current)
          return;
        position.current.scrollToBottom();
        sync();
      });
      return;
    }
    position.current?.scrollToBottom();
    sync();
  };
  useImperativeHandle(
    ref,
    () => ({
      captureAnchor: () => position.current?.capture(),
      restoreAnchor: (anchor) => {
        position.current?.restore(anchor);
        sync();
      },
      scrollToBottom: () => {
        position.current?.scrollToBottom();
        sync();
      },
      locate: (key) => {
        const found = position.current?.locate(key) ?? false;
        sync();
        return found;
      },
      locateTool: (instanceId) => {
        const tools = Array.from(
          content.current?.querySelectorAll<HTMLDetailsElement>(
            "[data-background-instance]",
          ) ?? [],
        );
        const matches = tools.filter(
          (tool) => tool.dataset.backgroundInstance === instanceId,
        );
        if (matches.length !== 1) return false;
        const tool = matches[0];
        const process = tool.closest<HTMLDetailsElement>(
          "details[data-turn-process]",
        );
        const summary = tool.querySelector<HTMLElement>(":scope > summary");
        if (!process || !summary) return false;
        process.open = true;
        requestAnimationFrame(() => {
          if (!summary.isConnected || !process.open) return;
          summary.scrollIntoView({ block: "nearest" });
          summary.focus({ preventScroll: true });
        });
        return true;
      },
    }),
    [],
  );
  useLayoutEffect(() => {
    // A welcome panel (including plugin content) reads from the top. Let
    // the browser preserve manual scrolling while the composer resizes.
    if (welcome) {
      viewport.current!.scrollTop = 0;
      sync();
      return;
    }
    const owner = createReadingPosition(
      viewport.current!,
      content.current!,
      () => !hasNewer.current,
    );
    position.current = owner;
    const resize = () => {
      if (position.current !== owner) return;
      const node = viewport.current!;
      node.style.setProperty(
        "--scrollbar",
        node.offsetWidth - node.clientWidth + "px",
      );
      // A collapsed tool group or deferred Markdown can change height
      // after the final fill. Keep the selected row until user interaction.
      if (!target.current || !owner.locate(target.current)) owner.restore();
      lastTop.current = viewport.current!.scrollTop;
      sync();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(content.current!);
    observer.observe(viewport.current!);
    resize();
    return () => {
      observer.disconnect();
      position.current = undefined;
    };
  }, [welcome]);
  useLayoutEffect(() => {
    position.current?.restore();
    // Restoring a prepended page can move scrollTop to the opposite edge.
    // Its queued scroll event must not immediately undo the page change.
    lastTop.current = viewport.current!.scrollTop;
    sync();
    // Loading newer history can remove the button before onLatest resolves.
    const button = latestFocus.current;
    if (button && !button.isConnected) {
      latestFocus.current = null;
      if (welcome || document.activeElement !== document.body) return;
      const rows = content.current?.querySelectorAll<HTMLElement>(
        "[data-conversation-anchor]",
      );
      const target = rows?.length ? rows[rows.length - 1] : viewport.current;
      target?.focus({ preventScroll: true });
    }
  });
  return (
    <div
      className={[styles.root, className].filter(Boolean).join(" ")}
      onWheel={interact}
      onTouchStart={interact}
      onPointerDown={({ target }) => {
        // Keep the pressed control mounted until pointer release.
        if (!atBottom && target instanceof Element && target.closest("button"))
          setHoldingLatest(true);
        // The browser can scroll a control into view before dispatching
        // scroll. Use its current position for the interaction render.
        position.current?.onScroll();
        interact();
      }}
      onKeyDown={interact}
    >
      <div
        ref={viewport}
        data-code-scroll-root=""
        onPointerDown={() => position.current?.onSelectionStart()}
        className={styles.scroll}
        role="region"
        tabIndex={0}
        onKeyDown={(event) => {
          if (
            event.defaultPrevented ||
            event.altKey ||
            event.ctrlKey ||
            event.metaKey ||
            event.shiftKey
          )
            return;
          const node = event.currentTarget;
          const origin = event.target;
          if (!(origin instanceof HTMLElement)) return;
          if (
            origin !== node &&
            !(
              event.key === "End" &&
              origin.hasAttribute("data-conversation-anchor")
            ) &&
            (!origin.closest("button") ||
              origin.closest(
                "pre, [data-tool-scroll], [contenteditable], [role=textbox]",
              ))
          )
            return;
          const move = (offset: number) => {
            node.scrollTop = offset;
            // React can restore the previous anchor before the scroll event.
            position.current?.onScroll();
            sync();
            if (loading) return;
            if (offset <= 0) onOlder?.();
            else if (offset >= node.scrollHeight - node.clientHeight)
              onNewer?.();
          };
          if (event.key === "End") {
            event.preventDefault();
            interact();
            returnToLatest();
            event.stopPropagation();
          } else if (event.key === "Home") {
            event.preventDefault();
            move(0);
          } else if (
            ["ArrowUp", "ArrowDown", "PageUp", "PageDown"].includes(event.key)
          ) {
            event.preventDefault();
            const up = event.key.endsWith("Up");
            const amount = event.key.startsWith("Page")
              ? node.clientHeight * 0.9
              : 40;
            move(node.scrollTop + (up ? -amount : amount));
          }
        }}
        aria-label={t("chat.messages", "对话消息")}
        onWheel={(event) => {
          const node = event.currentTarget;
          if (loading || !node.clientHeight) return;
          // Chrome can apply the wheel delta before delivering scroll.
          // Capture that movement before a loading render restores the row.
          const movedDown = node.scrollTop > lastTop.current;
          if (node.scrollTop !== lastTop.current) position.current?.onScroll();
          const gap = node.scrollHeight - node.clientHeight - node.scrollTop;
          if (event.deltaY > 0 && gap < (movedDown ? 48 : 2) && onNewer) {
            lastTop.current = node.scrollTop;
            onNewer();
          }
          if (event.deltaY < 0 && node.scrollTop < 2) onOlder?.();
        }}
        onScroll={(event) => {
          const node = event.currentTarget;
          const delta = node.scrollTop - lastTop.current;
          const body = content.current!;
          if (body.style.minHeight && delta < 0) {
            const edge = node.scrollTop + node.clientHeight;
            body.style.minHeight = "";
            if (node.scrollHeight < edge) body.style.minHeight = `${edge}px`;
          }
          lastTop.current = node.scrollTop;
          position.current?.onScroll();
          sync();
          if (!loading && !fillTarget && node.clientHeight) {
            if (delta < 0 && node.scrollTop < 48) onOlder?.();
            if (
              delta > 0 &&
              node.scrollHeight - node.clientHeight - node.scrollTop < 48
            )
              onNewer?.();
          }
        }}
        onFocusCapture={({ target }) => {
          if (target.hasAttribute("data-tool-scroll"))
            position.current?.preserveControl(target, true);
        }}
        onClickCapture={(event) => {
          // React also captures clicks from popovers mounted outside the viewport.
          if (!event.currentTarget.contains(event.target as Node)) return;
          if (
            event.target instanceof Element &&
            !event.currentTarget.contains(
              event.target.closest(
                "a,button,input,textarea,select,summary,pre,[tabindex]:not([data-code-scroll-root]):not([data-conversation-anchor]),[contenteditable]",
              ),
            ) &&
            window.getSelection()?.isCollapsed
          )
            event.currentTarget.focus({ preventScroll: true });
          const summary =
            event.target instanceof Element
              ? event.target.closest("summary,[data-user-toggle]")
              : null;
          if (summary instanceof HTMLElement)
            position.current?.preserveControl(summary);
        }}
      >
        <div ref={content}>{children}</div>
      </div>
      {directory}
      {!welcome && (!atBottom || holdingLatest || onLatest) && (
        <HistoryButton
          direction="latest"
          history={history ?? { phase: loading ? "loading" : "ready" }}
          onFocus={(event) => {
            latestFocus.current = event.currentTarget;
          }}
          onBlur={() => {
            latestFocus.current = null;
          }}
          onClick={() => {
            returnToLatest();
          }}
        />
      )}
    </div>
  );
});
