import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import styles from "./RecordDetail.module.less";

export function DetailDescription({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const id = useId();
  const ref = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [long, setLong] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || expanded) return;
    // Never clip a keyboard target in a Markdown description.
    const measure = () =>
      setLong(
        !el.querySelector("a,button,input") &&
          el.scrollHeight > parseFloat(getComputedStyle(el).lineHeight) * 3 + 1,
      );
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [children, expanded]);
  return (
    <>
      <div
        id={id}
        ref={ref}
        className={styles.description}
        data-collapsed={long && !expanded}
      >
        {children}
      </div>
      {long && (
        <button
          className={styles.toggle}
          type="button"
          aria-expanded={expanded}
          aria-controls={id}
          onClick={() => setExpanded(!expanded)}
        >
          {t(expanded ? "cronJobs.historyCollapse" : "cronJobs.historyExpand")}
        </button>
      )}
    </>
  );
}
