import { createContext, type ReactNode } from "react";
import type { Element, ElementContent, Root } from "hast";
import type { FileReferenceSegment } from "../../../../pages/Chat/fileReferenceFormatting";

export const MessageReferences = createContext<{
  parts: FileReferenceSegment[];
  render: (index: number) => ReactNode;
} | null>(null);

// Match the original ranges only within prose. Never turn code examples,
// Math, or link labels into nested interactive controls.
export function referenceChips(parts: FileReferenceSegment[]) {
  return () => (tree: Root) => {
    let offset = 0;
    const ranges = parts.flatMap((part, index) => {
      const start = offset;
      offset += part.text.length;
      return part.reference
        ? [{ start, end: offset, index, raw: part.text }]
        : [];
    });
    let next = 0;
    function visit(element: Element) {
      if (["pre", "code", "a", "button"].includes(element.tagName)) return;
      element.children = element.children.flatMap((node): ElementContent[] => {
        if (node.type === "element") visit(node);
        const start = node.position?.start.offset;
        const end = node.position?.end.offset;
        if (node.type !== "text" || start === undefined || end === undefined)
          return [node];
        const result: ElementContent[] = [];
        let cursor = 0;
        while (next < ranges.length && ranges[next].start < end) {
          const range = ranges[next++];
          if (range.start < start || range.end > end) continue;
          // Markdown may decode escapes in JSON-quoted Windows paths.
          const raw = range.raw.replace(/\\([\\"])/g, "$1");
          const from = node.value.indexOf(raw, cursor);
          if (from < 0) continue;
          if (cursor < from)
            result.push({
              type: "text",
              value: node.value.slice(cursor, from),
            });
          result.push({
            type: "element",
            tagName: "button",
            properties: { value: String(range.index) },
            children: [],
          });
          cursor = from + raw.length;
        }
        if (!cursor) return [node];
        if (cursor < node.value.length)
          result.push({ type: "text", value: node.value.slice(cursor) });
        return result;
      });
    }
    for (const child of tree.children)
      if (child.type === "element") visit(child);
  };
}
