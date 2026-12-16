import { useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { useScrollEdges } from "./useScrollEdges";
import styles from "./ConversationRichMarkdown.module.less";
import katex from "katex";

/** Loaded only for mathematical content; never trusts content-provided HTML. */
export default function ConversationMath({
  source,
  displayMode,
}: {
  source: string;
  displayMode: boolean;
}) {
  const html = useMemo(() => {
    try {
      return katex.renderToString(source.replace(/\{align\*\}/g, "{aligned}"), {
        displayMode,
        throwOnError: false,
        trust: false,
        maxExpand: 1000,
      });
    } catch {
      return undefined;
    }
  }, [source, displayMode]);
  if (html === undefined) return <code>{source}</code>;
  if (!displayMode)
    return (
      <span
        className={styles.inlineMath}
        dangerouslySetInnerHTML={{ __html: html }}
      />
    );
  return <ScrollableFormula html={html} />;
}

function ScrollableFormula({ html }: { html: string }) {
  const { t } = useTranslation();
  const viewport = useRef<HTMLSpanElement>(null);
  const content = useRef<HTMLSpanElement>(null);
  const edges = useScrollEdges(viewport, content);
  return (
    <span className={styles.mathFrame} data-edges={edges}>
      <span
        ref={viewport}
        className={styles.mathScroll}
        role={edges ? "group" : undefined}
        aria-label={edges ? t("chat.scrollableFormula") : undefined}
        tabIndex={edges ? 0 : undefined}
      >
        <span
          ref={content}
          className={styles.mathContent}
          dangerouslySetInnerHTML={{ __html: html }}
        />
      </span>
    </span>
  );
}
