import type {} from "remark-parse";
import type { InlineMath } from "mdast-util-math";
import type { State, Tokenizer } from "micromark-util-types";
import { markdownLineEnding } from "micromark-util-character";
import type { Plugin } from "unified";

declare module "micromark-util-types" {
  interface TokenTypeMap {
    conversationMath: "conversationMath";
    conversationMathData: "conversationMathData";
  }
}

const tokenize: Tokenizer = (effects, ok, nok) => {
  let closing = 0;
  let length = 0;
  let dataOpen = false;
  const openData = () => {
    if (!dataOpen) effects.enter("conversationMathData");
    dataOpen = true;
  };
  const closeData = () => {
    if (dataOpen) effects.exit("conversationMathData");
    dataOpen = false;
  };
  return start;
  function start(code: number | null) {
    effects.enter("conversationMath");
    openData();
    effects.consume(code);
    return open;
  }
  function open(code: number | null) {
    if (code !== 40 && code !== 91) return nok(code);
    closing = code === 40 ? 41 : 93;
    effects.consume(code);
    return body;
  }
  function body(code: number | null): State | undefined {
    if (code === null) return nok(code);
    if (code === 92) {
      openData();
      effects.consume(code);
      return escaped;
    }
    if (++length > 10000) return nok(code);
    if (markdownLineEnding(code)) {
      closeData();
      effects.enter("lineEnding");
    } else openData();
    effects.consume(code);
    if (markdownLineEnding(code)) effects.exit("lineEnding");
    return body;
  }
  function escaped(code: number | null): State | undefined {
    if (code === closing) {
      if (!length) return nok(code);
      effects.consume(code);
      closeData();
      effects.exit("conversationMath");
      return ok;
    }
    if (code === null || (length += 2) > 10000) return nok(code);
    if (markdownLineEnding(code)) {
      closeData();
      effects.enter("lineEnding");
    } else openData();
    effects.consume(code);
    if (markdownLineEnding(code)) effects.exit("lineEnding");
    return body;
  }
};

/** Preserve source offsets and Markdown's code/link boundaries. */
const remarkMathDelimiters: Plugin = function () {
  const data = this.data();
  (data.micromarkExtensions ??= []).push({
    text: { 92: { name: "conversationMath", tokenize } },
  });
  (data.fromMarkdownExtensions ??= []).push({
    enter: {
      conversationMath(token) {
        const raw = this.sliceSerialize(token);
        const value = raw.slice(2, -2).trim();
        const node: InlineMath = {
          type: "inlineMath",
          value,
          data: {
            hName: "code",
            hProperties: {
              className: [
                "language-math",
                raw[1] === "[" ? "math-display" : "math-inline",
              ],
            },
            hChildren: [{ type: "text", value }],
          },
        };
        this.enter(node, token);
      },
    },
    exit: {
      conversationMath(token) {
        this.exit(token);
      },
    },
  });
};

export default remarkMathDelimiters;
