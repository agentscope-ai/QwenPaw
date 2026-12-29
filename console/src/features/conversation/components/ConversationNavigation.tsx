import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
import { createPortal } from "react-dom";
import { ArrowUp, ArrowDown, List } from "lucide-react";
import styles from "./ConversationNavigation.module.less";
import { Button } from "antd";
import {
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import type { ConversationRef, HistoryRecord } from "../domain/history";
import {
  projectNavigationItems,
  type NavigationItem,
} from "../domain/navigation";
import { createUserMessageIndex } from "../runtime/userMessageIndex";
import {
  conversationUserMessageIndexSource,
  type UserMessageIndexSource,
} from "../transport/history";

interface Props {
  incomplete?: boolean;
  olderRecords?: readonly HistoryRecord[];
  menuSlot?: HTMLElement | null;
  moreTrigger?: RefObject<HTMLButtonElement | null>;
  scope: ConversationRef;
  source?: UserMessageIndexSource;
  onNavigate(item: NavigationItem & { nearby?: boolean }): Promise<boolean>;
  onCancel(): void;
  activeMessageId?: string;
  interactionVersion?: number;
  records?: readonly HistoryRecord[];
  receipts?: readonly SteerReceipt[];
  activeRowKey?: string;
}
const emptyRecords: readonly HistoryRecord[] = [];

function Directory({
  index,
  onNavigate,
  onCancel,
  activeMessageId,
  interactionVersion = 0,
  incomplete,
  olderRecords,
  menuSlot,
  moreTrigger,
  records = emptyRecords,
  receipts,
  activeRowKey,
}: Props & { index: ReturnType<typeof createUserMessageIndex> }) {
  const { t } = useTranslation();
  const snapshot = useSyncExternalStore(index.subscribe, index.getSnapshot);
  const [open, setOpen] = useState(false);
  const directoryId = useId();
  const navigation = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const readControl = useRef<HTMLElement | null>(null);
  const readDirectory = (button: HTMLElement, older: boolean) => {
    if (index.getSnapshot().loading) return;
    readControl.current = button === document.activeElement ? button : null;
    if (older) void index.loadOlder();
    else void index.refresh();
  };
  useLayoutEffect(() => {
    if (!open) readControl.current = null;
    if (snapshot.loading) return;
    const button = readControl.current;
    readControl.current = null;
    // Only restore keyboard focus if this read removed the focused control.
    if (
      !button ||
      button.isConnected ||
      document.activeElement !== document.body
    )
      return;
    const target = panel.current?.querySelector<HTMLButtonElement>(
      snapshot.error ? '[role="alert"] button' : "ol button",
    );
    (target ?? trigger.current)?.focus();
  }, [open, snapshot]);
  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      if (
        event.target instanceof Node &&
        !navigation.current?.contains(event.target)
      )
        setOpen(false);
    };
    const dismissHover = (event: KeyboardEvent) => {
      if (
        event.key === "Escape" &&
        !event.defaultPrevented &&
        !navigation.current?.contains(document.activeElement)
      )
        setOpen(false);
    };
    document.addEventListener("keydown", dismissHover);
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("keydown", dismissHover);
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open]);
  const [selectedKey, setSelectedKey] = useState<string>();
  const [pendingKey, setPending] = useState<string>();
  const pending = pendingKey !== undefined;
  const [missing, setMissing] = useState(false);
  const intent = useRef(0);
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;
  useLayoutEffect(() => {
    setSelectedKey(undefined);
  }, [activeMessageId, activeRowKey, interactionVersion]);
  useLayoutEffect(() => {
    intent.current += 1;
    setPending(undefined);
    setMissing(false);
  }, [interactionVersion]);
  useEffect(
    () => () => {
      intent.current += 1;
      cancelRef.current();
    },
    [index],
  );
  function project(page: typeof snapshot.page) {
    // In an older window, a refreshed directory can have no overlap with
    // the loaded rows. Wait for their page instead of inventing a tail.
    if (olderRecords && page?.items.length) {
      const historical = new Set(olderRecords.map((row) => row.key));
      const ids = new Set(page.items.map((item) => item.message_id));
      return projectNavigationItems(
        page.items,
        records.filter(
          (row) =>
            !historical.has(row.key) ||
            (typeof row.message.id === "string" && ids.has(row.message.id)),
        ),
        receipts,
      );
    }
    return projectNavigationItems(page?.items ?? [], records, receipts);
  }
  const items = project(snapshot.page);
  const selectedPosition = selectedKey
    ? items.findIndex((item) => item.key === selectedKey)
    : -1;
  const position =
    selectedPosition >= 0
      ? selectedPosition
      : activeRowKey || activeMessageId
      ? items.findIndex((item) =>
          activeRowKey
            ? item.rowKey === activeRowKey
            : item.messageId === activeMessageId,
        )
      : items.length - 1;
  const isActive = (item: NavigationItem) => items[position] === item;
  const cancel = () => {
    intent.current += 1;
    onCancel();
    setPending(undefined);
  };
  const select = async (item: NavigationItem) => {
    cancel();
    const openedPanel = panel.current;
    const request = intent.current;
    setPending(item.key);
    setMissing(false);
    try {
      const firstLoaded = items.findIndex((entry) => entry.rowKey);
      const targetIndex = items.findIndex((entry) => entry.key === item.key);
      const nearby =
        targetIndex >= 0 &&
        targetIndex < firstLoaded &&
        items.length - targetIndex <= 5;
      const found = await onNavigate(nearby ? { ...item, nearby } : item);
      if (request !== intent.current) return;
      setMissing(!found);
      if (!found) return;
      setSelectedKey(item.key);
      if (
        openedPanel &&
        openedPanel === panel.current &&
        (menuSlot ||
          (incomplete === undefined &&
            window.matchMedia?.("(max-width: 640px)").matches))
      ) {
        if (openedPanel.contains(document.activeElement)) {
          (moreTrigger?.current ?? trigger.current)?.focus({
            preventScroll: true,
          });
        }
        setOpen(false);
      }
    } catch {
      if (request === intent.current) setMissing(true);
    } finally {
      if (request === intent.current) setPending(undefined);
    }
  };
  const adjacent = async (direction: -1 | 1) => {
    const request = intent.current;
    const current = items[position];
    const openedPanel = panel.current;
    if (!current || snapshot.loading || pending) return;
    if (direction < 0 && position === 0) {
      if (!snapshot.page && incomplete) await index.refresh();
      else if (snapshot.page?.has_more) await index.loadOlder();
    }
    if (request !== intent.current || panel.current !== openedPanel) return;
    const entries = project(index.getSnapshot().page);
    // A loaded row can gain its server directory key during pagination.
    const anchor = entries.findIndex((item) =>
      current.messageId
        ? item.messageId === current.messageId
        : current.rowKey
        ? item.rowKey === current.rowKey
        : item.key === current.key,
    );
    if (anchor < 0) return;
    const next = entries[anchor + direction];
    if (next) await select(next);
  };
  const probed = useRef(false);
  const insufficient = items.length < 2;
  useEffect(() => {
    if (
      !incomplete ||
      !insufficient ||
      snapshot.loading ||
      snapshot.page ||
      snapshot.error
    )
      return;
    probed.current = true;
    void index.refresh();
  }, [incomplete, insufficient, index, snapshot]);
  const floating = incomplete !== undefined && !menuSlot;
  const restore = () =>
    (menuSlot ? moreTrigger?.current : trigger.current)?.focus({
      preventScroll: true,
    });
  const reveal = () => {
    if (!open) {
      setOpen(true);
      if (!snapshot.loading && (!probed.current || snapshot.error))
        void index.refresh();
      probed.current = false;
    }
  };
  useLayoutEffect(() => {
    if (!open) return;
    const current = panel.current?.querySelector<HTMLButtonElement>(
      '[aria-current="true"]',
    );
    if (menuSlot) (current ?? panel.current)?.focus({ preventScroll: true });
    current?.scrollIntoView?.({ block: "nearest" });
  }, [open, menuSlot]);
  if (
    incomplete !== undefined &&
    insufficient &&
    !snapshot.error &&
    !snapshot.page?.has_more &&
    !open
  )
    return null;
  const more = snapshot.page?.has_more ?? incomplete;
  const count = `${items.length}${more ? "+" : ""}`;
  const dates = new Map(
    snapshot.page?.items.map((entry) => [entry.message_id, entry.created_at]),
  );
  const formatTime = new Intl.DateTimeFormat(undefined, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
  const label = t("chat.userDirectory", "用户消息目录");
  const control = (
    <button
      ref={trigger}
      className={styles.trigger}
      type="button"
      onPointerEnter={(event) => {
        if (floating && event.pointerType === "mouse") reveal();
      }}
      title={floating ? undefined : label}
      aria-label={label}
      aria-expanded={open}
      aria-controls={open ? directoryId : undefined}
      onClick={() => {
        if (!floating && open) setOpen(false);
        else reveal();
      }}
      onKeyDown={(event) => {
        if (
          floating &&
          (event.key === "ArrowDown" ||
            event.key === "Enter" ||
            event.key === " ")
        ) {
          event.preventDefault();
          reveal();
          panel.current?.focus({ preventScroll: true });
        }
      }}
    >
      <List size={16} aria-hidden="true" />
      {floating && <span aria-hidden="true">{count}</span>}
    </button>
  );
  const arrow = (direction: -1 | 1) => {
    const up = direction === -1;
    const title = up
      ? t("chat.previousUser", "上一条用户消息")
      : t("chat.nextUser", "下一条用户消息");
    const Icon = up ? ArrowUp : ArrowDown;
    return (
      <button
        className={styles.arrow}
        type="button"
        aria-label={title}
        title={title}
        aria-disabled={pending || snapshot.loading || undefined}
        disabled={
          position < 0 ||
          (up ? position === 0 && !more : position >= items.length - 1)
        }
        onClick={() => void adjacent(direction)}
      >
        <Icon size={16} aria-hidden="true" />
      </button>
    );
  };
  const previous = arrow(-1),
    next = arrow(1);
  return (
    <nav
      data-compact={Boolean(menuSlot)}
      onPointerLeave={() => {
        if (floating && !navigation.current?.contains(document.activeElement))
          setOpen(false);
      }}
      onFocus={(event) => {
        if (floating && event.target === trigger.current && !open) reveal();
      }}
      onPointerDown={(event) => event.stopPropagation()}
      onWheel={(event) => event.stopPropagation()}
      onTouchStart={(event) => event.stopPropagation()}
      ref={navigation}
      className={styles.navigation}
      aria-label={t("chat.userNavigation", "用户消息导航")}
      onKeyDown={(event) => {
        if (open && event.key === "Escape") {
          event.stopPropagation();
          setOpen(false);
          restore();
        }
      }}
    >
      {floating ? (
        <div className={styles.stack}>
          {previous}
          {control}
          {next}
        </div>
      ) : menuSlot ? (
        createPortal(control, menuSlot)
      ) : (
        control
      )}
      {open && (
        <div
          tabIndex={-1}
          ref={panel}
          id={directoryId}
          className={styles.panel}
        >
          <div className={styles.adjacent}>
            <strong>
              {label} ({count})
            </strong>
            {!floating &&
              (items.length > 1 || (items.length === 1 && more)) && (
                <>
                  {previous}
                  {next}
                </>
              )}
          </div>
          <ol>
            {items.map((item) => {
              const value = dates.get(item.messageId ?? "") || item.timestamp;
              const date = value ? new Date(value) : null;
              const preview =
                item.preview || t("chat.emptyUserPreview", "无文本预览");
              return (
                <li key={item.key}>
                  <Button
                    autoInsertSpace={false}
                    htmlType="button"
                    type="text"
                    aria-current={isActive(item) ? "true" : undefined}
                    aria-busy={pendingKey === item.key || undefined}
                    onClick={() => void select(item)}
                  >
                    <span className={styles.preview} title={preview}>
                      {item.steer && <strong>{t("chat.steer.user")} · </strong>}
                      {preview}
                    </span>
                    {date && Number.isFinite(date.getTime()) && (
                      <time dateTime={value} aria-hidden="true">
                        {formatTime.format(date)}
                      </time>
                    )}
                  </Button>
                </li>
              );
            })}
          </ol>
          {snapshot.page?.has_more && (
            <Button
              autoInsertSpace={false}
              htmlType="button"
              aria-disabled={snapshot.loading || undefined}
              onClick={(event) => readDirectory(event.currentTarget, true)}
            >
              {t("chat.olderUserIndex", "加载更早目录")}
            </Button>
          )}
          {Boolean(snapshot.error) && (
            <div role="alert">
              <Button
                autoInsertSpace={false}
                htmlType="button"
                aria-disabled={snapshot.loading || undefined}
                onClick={(event) => readDirectory(event.currentTarget, false)}
              >
                {t("chat.retryUserIndex", "目录读取失败，重新读取")}
              </Button>
            </div>
          )}
          {snapshot.loading && (
            <p role="status">{t("chat.loadingUserIndex", "正在读取目录")}</p>
          )}
        </div>
      )}
      {pending && (
        <Button autoInsertSpace={false} htmlType="button" onClick={cancel}>
          {t("chat.cancelLocate", "取消定位")}
        </Button>
      )}
      {missing && (
        <p role="status">
          {t("chat.userNotLocated", "未能定位该消息，可重新读取目录后重试。")}
        </p>
      )}
    </nav>
  );
}

export function ConversationNavigation(props: Props) {
  return (
    <ScopedDirectory
      key={JSON.stringify([props.scope.agentId, props.scope.chatId])}
      {...props}
    />
  );
}

function ScopedDirectory(props: Props) {
  const { scope, source = conversationUserMessageIndexSource } = props;
  const [index, setIndex] =
    useState<ReturnType<typeof createUserMessageIndex>>();
  useLayoutEffect(() => {
    const owner = createUserMessageIndex(
      { agentId: scope.agentId, chatId: scope.chatId },
      source,
    );
    setIndex(owner);
    return () => owner.dispose();
  }, [scope.agentId, scope.chatId, source]);
  return index ? <Directory {...props} index={index} /> : null;
}
