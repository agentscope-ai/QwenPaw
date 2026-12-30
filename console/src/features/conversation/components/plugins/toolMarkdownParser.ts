import { createContext } from "react";
import type { Parser, Plugin } from "unified";

export const ToolMarkdownParser = createContext<Plugin | undefined>(undefined);

// A short GFM table can have thousands of positioned nodes. Only retain
// sparse trees such as a formatted heading followed by a long log.
function isSparse(tree: ReturnType<Parser>) {
  const pending = [tree];
  let remaining = 256;
  while (pending.length) {
    const node = pending.pop()!;
    remaining--;
    if ("children" in node && Array.isArray(node.children)) {
      if (node.children.length + pending.length > remaining) return false;
      pending.push(...node.children);
    }
  }
  return true;
}

// One bounded entry per tool disclosure. Cache only syntax, never rendered
// elements, plugin state, DOM, or the processor that owns a render.
export function createToolMarkdownParser(): Plugin {
  let cached: { source: string; tree: ReturnType<Parser> } | undefined;
  return function reuseToolSyntax() {
    const parse = this.parser;
    if (!parse) return;
    this.parser = (source, file) => {
      if (source.length < 8192 || source.length > 131072)
        return parse(source, file);
      if (cached?.source === source) return structuredClone(cached.tree);
      const tree = parse(source, file);
      // Downstream transforms can mutate their input.
      cached = isSparse(tree)
        ? { source, tree: structuredClone(tree) }
        : undefined;
      return tree;
    };
  };
}
