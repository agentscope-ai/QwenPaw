import { Button } from "antd";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ShieldAlert,
} from "lucide-react";
import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import styles from "./ConversationApprovals.module.less";

export function ConversationApprovalQueue<
  T extends { requestId: string; title: string },
>({
  items,
  renderItem,
  focusedRequestId,
  focusKey,
}: {
  items: readonly T[];
  renderItem(item: T): ReactNode;
  focusedRequestId?: string | null;
  focusKey?: string;
}) {
  const { t } = useTranslation();
  const id = useId();
  const [open, setOpen] = useState(true);
  const [selected, select] = useState({ id: items[0]?.requestId, index: 0 });
  const found = items.findIndex((item) => item.requestId === selected.id);
  const index = found >= 0 ? found : Math.min(selected.index, items.length - 1);
  const active = items[index];
  const queue = useRef<HTMLElement>(null);
  const current = useRef<HTMLDivElement>(null);
  const handled = useRef<{ id: string; key?: string }>();
  const needsFocus = useRef(false);
  const move = (next: number) => {
    const item = items[next];
    if (!item) return;
    needsFocus.current = true;
    select({ id: item.requestId, index: next });
    setOpen(true);
  };
  useLayoutEffect(() => {
    // Reopening should show the request context before its decision controls.
    if (open && current.current) current.current.scrollTop = 0;
  }, [open, active?.requestId]);
  useLayoutEffect(() => {
    if (!active) return;
    if (!focusedRequestId) handled.current = undefined;
    if (
      focusedRequestId &&
      (handled.current?.id !== focusedRequestId ||
        handled.current.key !== focusKey)
    ) {
      const next = items.findIndex(
        (item) => item.requestId === focusedRequestId,
      );
      if (next >= 0) {
        handled.current = { id: focusedRequestId, key: focusKey };
        needsFocus.current = true;
        if (!open || next !== index) {
          setOpen(true);
          select({ id: focusedRequestId, index: next });
          return;
        }
      }
    }
    if (selected.id !== active.requestId || selected.index !== index) {
      select({ id: active.requestId, index });
      if (selected.id !== active.requestId) needsFocus.current = true;
    }
    if (open && needsFocus.current && current.current) {
      needsFocus.current = false;
      current.current.scrollTop = 0;
      // A linked request can arrive after the user has started editing a draft.
      const focused = document.activeElement;
      if (focused === document.body || queue.current?.contains(focused))
        current.current.focus();
    }
  }, [active, items, index, selected, focusedRequestId, focusKey, open]);
  if (!active) return null;
  return (
    <aside
      ref={queue}
      className={styles.approvals}
      aria-label={t("chat.approvals.region")}
    >
      <section aria-label={t("approval.queue.title")}>
        <div className={styles.queueHeader}>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={id}
            onClick={() => setOpen(!open)}
            title={active.title}
          >
            <ShieldAlert size={16} aria-hidden />
            <strong>{active.title}</strong>
            <ChevronDown size={14} aria-hidden />
          </button>
          {items.length > 1 && (
            <>
              <Button
                type="text"
                htmlType="button"
                aria-label={t("approval.queue.previous")}
                disabled={index === 0}
                icon={<ChevronLeft size={16} />}
                onClick={() => move(index - 1)}
              />
              <span aria-live="polite">
                {t("approval.queue.position", {
                  current: index + 1,
                  total: items.length,
                })}
              </span>
              <Button
                type="text"
                htmlType="button"
                aria-label={t("approval.queue.next")}
                disabled={index === items.length - 1}
                icon={<ChevronRight size={16} />}
                onClick={() => move(index + 1)}
              />
            </>
          )}
        </div>
        {/* Keep plugin state and pending decisions alive across navigation. */}
        <div id={id} hidden={!open}>
          {items.map((item) => (
            <div
              key={item.requestId}
              data-approval-id={item.requestId}
              hidden={item !== active}
              ref={item === active ? current : undefined}
              tabIndex={0}
              role="group"
              aria-label={item.title}
              className={styles.body}
            >
              <p className={styles.notice}>
                {t("chat.approvals.ownershipNotice")}
              </p>
              {renderItem(item)}
            </div>
          ))}
        </div>
      </section>
    </aside>
  );
}
