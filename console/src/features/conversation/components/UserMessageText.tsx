import { ChevronDown, ChevronUp } from "lucide-react";
import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { UserMessageContext } from "./plugins/userLineBreaks";
import styles from "./UserMessageText.module.less";

export function UserMessageText({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const id = useId();
  const body = useRef<HTMLDivElement>(null);
  const [overflow, setOverflow] = useState(false);
  const [expanded, setExpanded] = useState(false);
  useLayoutEffect(() => {
    const node = body.current!;
    const measure = () => {
      const line = parseFloat(getComputedStyle(node).lineHeight);
      setOverflow(node.getBoundingClientRect().height > line * 6 + 1);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const Icon = expanded ? ChevronUp : ChevronDown;
  const label = t(
    expanded ? "chat.collapseUserMessage" : "chat.expandUserMessage",
  );
  return (
    <div data-user-text="">
      <div
        id={id}
        className={styles.clip}
        data-folded={overflow && !expanded}
        onFocusCapture={(event) => {
          if (
            event.target.getBoundingClientRect().bottom >
            event.currentTarget.getBoundingClientRect().bottom
          )
            setExpanded(true);
        }}
      >
        <div className={styles.body} ref={body}>
          <UserMessageContext.Provider value={true}>
            {children}
          </UserMessageContext.Provider>
        </div>
      </div>
      {overflow && (
        <button
          className={styles.toggle}
          data-user-toggle=""
          type="button"
          aria-expanded={expanded}
          aria-controls={id}
          aria-label={label}
          title={label}
          onClick={() => setExpanded(!expanded)}
        >
          <Icon size={16} aria-hidden />
        </button>
      )}
    </div>
  );
}
