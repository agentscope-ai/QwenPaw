import { createContext } from "react";
import type { Element, ElementContent, Root } from "hast";

export const UserMessageContext = createContext(false);

// Run after reference matching. Markdown inserts synthetic newlines after
// hard breaks and between blocks; only source text owns soft breaks.
export function userLineBreaks() {
  function visit(element: Element) {
    if (["code", "pre", "math"].includes(element.tagName)) return;
    element.children = element.children.flatMap((node): ElementContent[] => {
      if (node.type === "element") visit(node);
      if (
        node.type !== "text" ||
        (!node.position && node.value === "\n") ||
        !node.value.includes("\n")
      )
        return [node];
      return node.value
        .split(/\r?\n/)
        .flatMap((value, index): ElementContent[] => {
          const text = { type: "text" as const, value };
          return index
            ? [
                {
                  type: "element",
                  tagName: "br",
                  properties: {},
                  children: [],
                },
                text,
              ]
            : [text];
        });
    });
  }
  return (tree: Root) => {
    for (const child of tree.children)
      if (child.type === "element") visit(child);
  };
}
