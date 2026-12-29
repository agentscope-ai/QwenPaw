import { useLayoutEffect, useRef, useState } from "react";
import { Dropdown } from "antd";
import { ChevronDown, Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import styles from "./ExtensionLayout.module.less";

export function SearchGlyph() {
  return (
    <Search
      className={styles.searchGlyph}
      size={16}
      strokeWidth={2}
      aria-hidden="true"
    />
  );
}

interface FilterProps {
  labels: string[];
  active: number;
  onChange: (index: number) => void;
  /** Null reserves the result slot while the total is unknown. */
  count?: number | null;
  busy?: boolean;
  label?: string;
}

// Keep the selected category visible even when it came from overflow.
export function Chips({
  labels,
  active,
  onChange,
  count,
  busy,
  label,
}: FilterProps) {
  const { t } = useTranslation();
  const total = useRef<HTMLSpanElement>(null);
  const withTotal = count !== undefined;
  const box = useRef<HTMLDivElement>(null);
  const gauge = useRef<HTMLDivElement>(null);
  const [limit, setLimit] = useState(labels.length);
  const signature = JSON.stringify(labels);
  const more = t("market.moreCategories");
  useLayoutEffect(() => {
    const el = box.current!,
      ruler = gauge.current!;
    const measure = () => {
      const gap = parseFloat(getComputedStyle(el).columnGap) || 0;
      // Round each slot up and reserve two pixels for font variations. This
      // keeps a fractional glyph width from clipping the last character.
      const sizes = Array.from(
        ruler.children,
        (node) => Math.ceil(node.getBoundingClientRect().width) + gap + 2,
      );
      const reserve = sizes.pop() || 0;
      const available =
        el.clientWidth +
        gap -
        (total.current ? total.current.offsetWidth + gap : 0);
      if (!el.clientWidth || sizes.reduce((a, b) => a + b, 0) <= available) {
        setLimit(sizes.length);
        return;
      }
      let used = reserve + (sizes[active] || 0),
        visible = 1;
      for (let i = 0; i < sizes.length; i++) {
        if (i === active) continue;
        used += sizes[i];
        if (used > available) break;
        visible++;
      }
      setLimit(visible);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    if (total.current) observer.observe(total.current);
    for (const child of ruler.children) observer.observe(child);
    return () => observer.disconnect();
  }, [signature, active, withTotal, more]);
  const indexes = labels.map((_, i) => i),
    visible = indexes.slice(0, limit);
  if (active >= limit && active < labels.length)
    visible[visible.length - 1] = active;
  const other = indexes.filter((i) => !visible.includes(i));
  const summary =
    count == null ? undefined : t("market.resultCount", { count });
  const overflow = (
    <>
      {more}
      <ChevronDown size={13} />
    </>
  );
  return (
    <div
      className={styles.chips}
      data-counted={withTotal || undefined}
      role="group"
      aria-label={label || t("appCenter.category")}
      ref={box}
    >
      {visible.map((i) => (
        <button
          type="button"
          key={i}
          title={labels[i]}
          className={styles.chip}
          disabled={busy}
          aria-pressed={active === i}
          onClick={() => onChange(i)}
        >
          <span>{labels[i]}</span>
        </button>
      ))}
      {!!other.length && (
        <Dropdown
          disabled={busy}
          autoFocus
          trigger={["click"]}
          menu={{
            items: other.map((i) => ({ key: String(i), label: labels[i] })),
            onClick: ({ key }) => onChange(Number(key)),
          }}
        >
          <button
            type="button"
            className={`${styles.chip} ${styles.more}`}
            aria-haspopup="menu"
          >
            {overflow}
          </button>
        </Dropdown>
      )}
      {withTotal && (
        <span
          ref={total}
          className={styles.total}
          role="status"
          aria-atomic="true"
          title={summary ? t("market.totalHint") : undefined}
        >
          {summary}
        </span>
      )}
      <div className={styles.gauge} ref={gauge} aria-hidden="true">
        {indexes.map((i) => (
          <span key={i} data-label={labels[i]} className={styles.chip} />
        ))}
        <span data-label={more} className={`${styles.chip} ${styles.more}`}>
          <ChevronDown size={13} />
        </span>
      </div>
    </div>
  );
}
