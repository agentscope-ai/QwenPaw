import type React from "react";

export interface TocItem {
  level: 2 | 3;
  text: string;
  id: string;
  /** 1-based line number of the heading in the source markdown. */
  line: number;
}

export interface FaqItem {
  question: string;
  answer: string;
}

/** Build URL-safe id from heading text (en + zh). */
export function slugifyHeading(text: string): string {
  const s = text
    .trim()
    .replace(/\s+/g, "-")
    .replace(/[^a-zA-Z0-9_\-\u4e00-\u9fa5]/g, "");
  return s || "section";
}

/**
 * Assign duplicate-safe ids to an ordered list of heading texts: the first
 * occurrence keeps the bare slug, later ones get a `-N` suffix. Pure, so it is
 * safe to call during render (and under React StrictMode's double render).
 */
export function assignHeadingIds(texts: readonly string[]): string[] {
  const counter = new Map<string, number>();
  return texts.map((text) => {
    const baseId = slugifyHeading(text);
    const count = (counter.get(baseId) ?? 0) + 1;
    counter.set(baseId, count);
    return count === 1 ? baseId : `${baseId}-${count}`;
  });
}

/** Extract h2/h3 from markdown in order, tagged with their 1-based source line. */
export function parseToc(md: string): TocItem[] {
  const headings: Array<{ level: 2 | 3; text: string; line: number }> = [];
  let fence: { marker: "`" | "~"; length: number } | null = null;

  for (const [index, line] of md.split("\n").entries()) {
    if (fence) {
      const closingFence = /^ {0,3}(`{3,}|~{3,})[ \t]*\r?$/.exec(line);
      if (
        closingFence &&
        closingFence[1][0] === fence.marker &&
        closingFence[1].length >= fence.length
      ) {
        fence = null;
      }
      continue;
    }

    const openingFence = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (openingFence) {
      const marker = openingFence[1][0] as "`" | "~";
      // CommonMark does not allow backticks in a backtick fence's info string.
      if (marker === "~" || !openingFence[2].includes("`")) {
        fence = { marker, length: openingFence[1].length };
        continue;
      }
    }

    const headingMatch = /^(#{2,3})\s+(.+)$/.exec(line);
    if (!headingMatch) continue;

    headings.push({
      level: headingMatch[1].length as 2 | 3,
      text: headingMatch[2].replace(/#+\s*$/, "").trim(),
      line: index + 1,
    });
  }

  const ids = assignHeadingIds(headings.map((h) => h.text));
  return headings.map((h, i) => ({
    level: h.level,
    text: h.text,
    id: ids[i],
    line: h.line,
  }));
}

/**
 * Map a heading's 1-based source line to its id, derived from parseToc so the
 * ids rendered in the article always match the table of contents. Pure — used
 * to give headings stable ids during render instead of a mutating counter.
 */
export function buildHeadingIdMap(md: string): Map<number, string> {
  const map = new Map<number, string>();
  for (const item of parseToc(md)) {
    map.set(item.line, item.id);
  }
  return map;
}

/** Flatten React children to string for slug. */
export function headingText(children: React.ReactNode): string {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(headingText).join("");
  if (children && typeof children === "object" && "props" in children)
    return headingText(
      (children as React.ReactElement).props.children as React.ReactNode,
    );
  return "";
}

export function parseFaqContent(md: string): {
  intro: string;
  items: FaqItem[];
} {
  const lines = md.split("\n");
  const introLines: string[] = [];
  const items: FaqItem[] = [];
  let currentQuestion: string | null = null;
  let currentAnswerLines: string[] = [];

  const flush = () => {
    if (!currentQuestion) return;
    items.push({
      question: currentQuestion,
      answer: currentAnswerLines.join("\n").trim(),
    });
    currentQuestion = null;
    currentAnswerLines = [];
  };

  for (const line of lines) {
    const m = line.match(/^###\s+(.+)$/);
    if (m) {
      flush();
      currentQuestion = m[1].trim();
      continue;
    }
    if (currentQuestion === null) introLines.push(line);
    else currentAnswerLines.push(line);
  }
  flush();

  return {
    intro: introLines.join("\n").trim(),
    items,
  };
}
