import { List } from "lucide-react";
import styles from "./ConversationNavigation.module.less";
import { Button } from "antd";
import {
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
  scope: ConversationRef;
  source?: UserMessageIndexSource;
  onNavigate(item: NavigationItem): Promise<boolean>;
  onCancel(): void;
  activeMessageId?: string;
  interactionVersion?: number;
  records?: readonly HistoryRecord[];
  activeRowKey?: string;
}
const emptyRecords: readonly HistoryRecord[] = [];

function Directory({
  index,
  onNavigate,
  onCancel,
  activeMessageId,
  interactionVersion = 0,
  records = emptyRecords,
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
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open]);
  const [active, setActive] = useState<string>();
  const [pending, setPending] = useState(false);
  const [missing, setMissing] = useState(false);
  const intent = useRef(0);
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;
  useLayoutEffect(() => {
    setActive(activeMessageId);
  }, [activeMessageId]);
  useLayoutEffect(() => {
    intent.current += 1;
    setPending(false);
    setMissing(false);
  }, [interactionVersion]);
  useEffect(
    () => () => {
      intent.current += 1;
      cancelRef.current();
    },
    [index],
  );
  const items = projectNavigationItems(snapshot.page?.items ?? [], records);
  const isActive = (item: NavigationItem) =>
    activeRowKey
      ? item.rowKey === activeRowKey
      : Boolean(active && (item.messageId === active || item.key === active));
  const position =
    active || activeRowKey ? items.findIndex(isActive) : items.length - 1;
  const cancel = () => {
    intent.current += 1;
    onCancel();
    setPending(false);
  };
  const select = async (item: NavigationItem) => {
    cancel();
    const openedPanel = panel.current;
    const request = intent.current;
    setPending(true);
    setMissing(false);
    try {
      const found = await onNavigate(item);
      if (request !== intent.current) return;
      setMissing(!found);
      if (!found) return;
      setActive(item.messageId ?? item.key);
      if (
        openedPanel &&
        openedPanel === panel.current &&
        window.matchMedia?.("(max-width: 640px)").matches
      ) {
        if (openedPanel.contains(document.activeElement)) {
          trigger.current?.focus({ preventScroll: true });
        }
        setOpen(false);
      }
    } catch {
      if (request === intent.current) setMissing(true);
    } finally {
      if (request === intent.current) setPending(false);
    }
  };
  const adjacent = async (direction: -1 | 1) => {
    const request = intent.current;
    const current = items[position];
    const openedPanel = panel.current;
    if (!current || !openedPanel || snapshot.loading || pending) return;
    if (direction < 0 && position === 0 && snapshot.page?.has_more)
      await index.loadOlder();
    if (request !== intent.current || panel.current !== openedPanel) return;
    const entries = projectNavigationItems(
      index.getSnapshot().page?.items ?? [],
      records,
    );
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
  return (
    <nav
      ref={navigation}
      className={styles.navigation}
      aria-label={t("chat.userNavigation", "用户消息导航")}
      onKeyDown={(event) => {
        if (open && event.key === "Escape") {
          event.stopPropagation();
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <Button
        autoInsertSpace={false}
        ref={trigger}
        type="text"
        icon={<List size={18} aria-hidden="true" />}
        title={t("chat.userDirectory", "用户消息目录")}
        aria-label={t("chat.userDirectory", "用户消息目录")}
        aria-controls={open ? directoryId : undefined}
        htmlType="button"
        aria-expanded={open}
        onClick={() => {
          setOpen(!open);
          if (!open) void index.refresh();
        }}
      />
      {open && (
        <div ref={panel} id={directoryId} className={styles.panel}>
          {(items.length > 1 ||
            (items.length === 1 && snapshot.page?.has_more)) && (
            <div className={styles.adjacent}>
              <Button
                autoInsertSpace={false}
                htmlType="button"
                aria-disabled={pending || snapshot.loading || undefined}
                disabled={
                  position < 0 || (position === 0 && !snapshot.page?.has_more)
                }
                onClick={() => void adjacent(-1)}
              >
                {t("chat.previousUser", "上一条用户消息")}
              </Button>
              <Button
                autoInsertSpace={false}
                htmlType="button"
                aria-disabled={pending || snapshot.loading || undefined}
                disabled={position < 0 || position >= items.length - 1}
                onClick={() => void adjacent(1)}
              >
                {t("chat.nextUser", "下一条用户消息")}
              </Button>
            </div>
          )}
          <ol>
            {items.map((item) => (
              <li key={item.key}>
                <Button
                  autoInsertSpace={false}
                  htmlType="button"
                  aria-current={isActive(item) ? "true" : undefined}
                  onClick={() => void select(item)}
                >
                  {item.preview || t("chat.emptyUserPreview", "无文本预览")}
                </Button>
              </li>
            ))}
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
