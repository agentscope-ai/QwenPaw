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
import { ArrowDown } from "lucide-react";
import {
  createReadingPosition,
  type ReadingAnchor,
} from "../runtime/readingPosition";
import styles from "./ConversationViewport.module.less";

export interface TimelineHandle {
  captureAnchor(): ReadingAnchor | undefined;
  restoreAnchor(anchor: ReadingAnchor): void;
  scrollToBottom(): void;
  /** Locate an already-loaded stable row key; does not fetch history. */
  locate(key: string): boolean;
}

export const ConversationViewport = forwardRef<
  TimelineHandle,
  {
    children: ReactNode;
    className?: string;
    onLatest?: () => Promise<boolean>;
    loading?: boolean;
    welcome?: boolean;
    onActiveUser?(key: string | undefined): void;
    onInteraction?(): void;
  }
>(function ConversationViewport(
  {
    children,
    className,
    onLatest,
    loading,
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
  const activeCallback = useRef(onActiveUser);
  activeCallback.current = onActiveUser;
  const activeKey = useRef<string>();
  const latestFocus = useRef<HTMLElement | null>(null);
  const interactions = useRef(0);
  const interact = () => {
    interactions.current += 1;
    onInteraction?.();
  };
  const sync = () => {
    const scroll = viewport.current;
    // The latest button occupies its own row. After a collapse it can be
    // the only reason the final message still overflows the scroll area.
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
    const owner = createReadingPosition(viewport.current!, content.current!);
    position.current = owner;
    const resize = () => {
      if (position.current !== owner) return;
      owner.restore();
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
        // Removing the latest row moves a bottom-aligned button mid-press.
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
        className={styles.scroll}
        role="region"
        tabIndex={-1}
        aria-label={t("chat.messages", "对话消息")}
        onScroll={() => {
          position.current?.onScroll();
          sync();
        }}
        onFocusCapture={({ target }) => {
          if (target.hasAttribute("data-tool-scroll"))
            position.current?.preserveControl(target, true);
        }}
        onClickCapture={(event) => {
          const summary =
            event.target instanceof Element
              ? event.target.closest("summary")
              : null;
          if (summary instanceof HTMLElement)
            position.current?.preserveControl(summary);
        }}
      >
        <div ref={content}>{children}</div>
      </div>
      {!welcome && (!atBottom || holdingLatest || onLatest) && (
        <Button
          className={styles.latest}
          type="text"
          icon={<ArrowDown size={14} aria-hidden />}
          htmlType="button"
          size="small"
          autoInsertSpace={false}
          aria-disabled={loading || undefined}
          onFocus={(event) => {
            latestFocus.current = event.currentTarget;
          }}
          onBlur={() => {
            latestFocus.current = null;
          }}
          onClick={() => {
            if (loading) return;
            if (onLatest) {
              const intent = interactions.current;
              void onLatest().then((ready) => {
                if (
                  !ready ||
                  !position.current ||
                  intent !== interactions.current
                )
                  return;
                position.current.scrollToBottom();
                sync();
              });
              return;
            }
            position.current?.scrollToBottom();
            sync();
          }}
        >
          {t("chat.backToLatest", "回到最新消息")}
        </Button>
      )}
    </div>
  );
});
