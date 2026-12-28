import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "antd";
import dayjs from "dayjs";
import { useTranslation } from "react-i18next";
import styles from "../index.module.less";

// ── Helpers ───────────────────────────────────────────────────────────────

function escapeRegExp(input: string): string {
  return input.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightLine(line: string, needle: string): ReactNode {
  const q = needle.trim();
  if (!q) return line;
  const re = new RegExp(escapeRegExp(q), "ig");
  const parts: ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = re.exec(line))) {
    const start = match.index;
    const end = start + match[0].length;
    if (start > lastIndex) {
      parts.push(line.slice(lastIndex, start));
    }
    parts.push(
      <mark key={`${start}-${end}`} className={styles.highlight}>
        {line.slice(start, end)}
      </mark>,
    );
    lastIndex = end;
  }
  if (lastIndex < line.length) parts.push(line.slice(lastIndex));
  return parts;
}

// ── Component ─────────────────────────────────────────────────────────────

interface LogViewerProps {
  lines: string[];
  updatedAt?: number | null;
  refreshed?: boolean;
  copiedLines?: number;
  filtered?: boolean;
  emptyMessage?: string;
  onResume?: () => void;
  query: string;
  loading: boolean;
  newestFirst: boolean;
  onDisplayedLines: (lines: string[]) => void;
}

export function LogViewer({
  lines,
  updatedAt,
  refreshed,
  copiedLines = 0,
  filtered,
  emptyMessage,
  onResume,
  query,
  loading,
  newestFirst,
  onDisplayedLines,
}: LogViewerProps) {
  const { t } = useTranslation();
  const viewport = useRef<HTMLDivElement>(null);

  const [snapshot, setSnapshot] = useState<{
    lines: string[];
    updatedAt?: number | null;
  } | null>(null);
  const displayed = snapshot?.lines ?? lines;
  const timestamp = snapshot ? snapshot.updatedAt : updatedAt;
  const hasUpdates =
    snapshot &&
    (lines.length !== displayed.length ||
      lines.some((line, i) => line !== displayed[i]));
  const pinned = useRef(false);
  useLayoutEffect(
    () => onDisplayedLines(displayed),
    [onDisplayedLines, displayed],
  );
  useLayoutEffect(() => {
    const node = viewport.current!;
    function align() {
      if (!snapshot) node.scrollTop = newestFirst ? 0 : node.scrollHeight;
      else if (newestFirst && pinned.current)
        node.scrollTop = node.scrollHeight;
    }
    align();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(align);
    observer.observe(node);
    return () => observer.disconnect();
  }, [displayed, newestFirst, snapshot]);
  function resume() {
    setSnapshot(null);
    onResume?.();
  }
  return (
    <>
      <div className={styles.meta}>
        <span
          role="status"
          className={refreshed || copiedLines > 0 ? styles.success : undefined}
        >
          {filtered && !loading && (
            <>{t("debug.matches", { lines: displayed.length })} · </>
          )}
          {copiedLines > 0
            ? t("debug.copied", { lines: copiedLines })
            : refreshed
            ? t("debug.actions.refreshSuccess")
            : timestamp
            ? `${t(
                snapshot ? "debug.snapshot" : "debug.backend.updatedAt",
              )} ${dayjs(timestamp * 1000).format("YYYY-MM-DD HH:mm:ss")}`
            : t("debug.noTime")}
        </span>
        {snapshot && (
          <Button
            type="text"
            onClick={() => {
              resume();
              viewport.current?.focus();
            }}
          >
            {t(
              hasUpdates
                ? "debug.backend.newLogsAvailable"
                : "debug.backend.returnLatest",
            )}
          </Button>
        )}
      </div>
      <div
        ref={viewport}
        role="region"
        className={styles.logViewer}
        tabIndex={0}
        aria-label={t("debug.backend.title")}
        aria-busy={loading}
        onScroll={(event) => {
          const node = event.currentTarget;
          pinned.current =
            node.scrollHeight - node.clientHeight - node.scrollTop <= 4;
          const atLatest = newestFirst ? node.scrollTop <= 4 : pinned.current;
          if (atLatest && snapshot) resume();
          else if (!atLatest && !snapshot) setSnapshot({ lines, updatedAt });
        }}
      >
        {loading
          ? t("common.loading")
          : !displayed.length
          ? emptyMessage
          : displayed.map((line, index) => {
              const match =
                /^(?:(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?\s+))?(ERROR|WARNING|INFO|DEBUG)\b/.exec(
                  line,
                );
              return (
                <div
                  key={index}
                  className={styles.line}
                  data-level={match?.[2]}
                >
                  {match && !query.trim() ? (
                    <>
                      <time>{match[1]}</time>
                      <b>{match[2]}</b>
                      {line.slice(match[0].length)}
                    </>
                  ) : (
                    highlightLine(line, query)
                  )}
                </div>
              );
            })}
      </div>
    </>
  );
}
