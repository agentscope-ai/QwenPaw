/**
 * themeTokenValidation.ts — value grammar for the shape / depth / focus roles.
 *
 * The first two token slices accepted any non-empty string. Shape roles feed
 * lengths, box-shadows and focus rings, and the console writes each value
 * verbatim into the managed <style> element, so a value is validated against
 * the kind its role accepts and characters that could end a declaration are
 * rejected.
 */
import {
  isTokenCloseCurly,
  isTokenCloseParen,
  isTokenCloseSquare,
  isTokenColon,
  isTokenComma,
  isTokenDelim,
  isTokenFunction,
  isTokenIdent,
  isTokenOpenCurly,
  isTokenOpenParen,
  isTokenOpenSquare,
  isTokenSemicolon,
  isTokenWhiteSpaceOrComment,
  tokenize,
  type CSSToken,
} from "@csstools/css-tokenizer";
import {
  COLOUR_THEME_TOKENS,
  SHAPE_COLOUR_THEME_TOKENS,
  SHAPE_LENGTH_THEME_TOKENS,
  SHAPE_SHADOW_THEME_TOKENS,
} from "./registry/slotKeys";

const MAX_VALUE_LENGTH = 256;
const UNSAFE_CHARACTERS = /[;{}<>\n\r]|\/\*/;
const NON_ASCII_WHITESPACE =
  /[\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]/;
const NUMBER = String.raw`(?:\d+(?:\.\d+)?|\.\d+)`;
const HEX_COLOUR = /^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const COLOUR_FUNCTION = /^(rgb|rgba|hsl|hsla|oklch|oklab)\(([^()]*)\)$/;
const COLOUR_FUNCTION_CHARS = /^[0-9a-zA-Z%.,+\-/\s]+$/;
const COLOUR_NUMBER = new RegExp(`^[+-]?${NUMBER}$`);
const COLOUR_PERCENTAGE = new RegExp(`^[+-]?${NUMBER}%$`);
const COLOUR_ANGLE = new RegExp(`^[+-]?${NUMBER}(?:deg|rad|grad|turn)$`, "i");
const VAR_REFERENCE = /^var\(--app-([a-z0-9-]+)\)$/;
const LENGTH_WITH_UNIT = new RegExp(`^${NUMBER}(?:px|rem|em|ch|vw|vh|%)$`);
const LENGTH_WITHOUT_PERCENT = new RegExp(`^${NUMBER}(?:px|rem|em|ch|vw|vh)$`);
const PX_LENGTH = new RegExp(`^(${NUMBER})px$`);
const SHADOW_LENGTH = new RegExp(
  `^[+-]?(?:0|${NUMBER}(?:px|rem|em|ch|vw|vh))$`,
);
const NAMED_COLOURS: ReadonlySet<string> = new Set(
  [
    "aliceblue",
    "antiquewhite",
    "aqua",
    "aquamarine",
    "azure",
    "beige",
    "bisque",
    "black",
    "blanchedalmond",
    "blue",
    "blueviolet",
    "brown",
    "burlywood",
    "cadetblue",
    "chartreuse",
    "chocolate",
    "coral",
    "cornflowerblue",
    "cornsilk",
    "crimson",
    "currentcolor",
    "cyan",
    "darkblue",
    "darkcyan",
    "darkgoldenrod",
    "darkgray",
    "darkgreen",
    "darkgrey",
    "darkkhaki",
    "darkmagenta",
    "darkolivegreen",
    "darkorange",
    "darkorchid",
    "darkred",
    "darksalmon",
    "darkseagreen",
    "darkslateblue",
    "darkslategray",
    "darkslategrey",
    "darkturquoise",
    "darkviolet",
    "deeppink",
    "deepskyblue",
    "dimgray",
    "dimgrey",
    "dodgerblue",
    "firebrick",
    "floralwhite",
    "forestgreen",
    "fuchsia",
    "gainsboro",
    "ghostwhite",
    "gold",
    "goldenrod",
    "gray",
    "green",
    "greenyellow",
    "grey",
    "honeydew",
    "hotpink",
    "indianred",
    "indigo",
    "ivory",
    "khaki",
    "lavender",
    "lavenderblush",
    "lawngreen",
    "lemonchiffon",
    "lightblue",
    "lightcoral",
    "lightcyan",
    "lightgoldenrodyellow",
    "lightgray",
    "lightgreen",
    "lightgrey",
    "lightpink",
    "lightsalmon",
    "lightseagreen",
    "lightskyblue",
    "lightslategray",
    "lightslategrey",
    "lightsteelblue",
    "lightyellow",
    "lime",
    "limegreen",
    "linen",
    "magenta",
    "maroon",
    "mediumaquamarine",
    "mediumblue",
    "mediumorchid",
    "mediumpurple",
    "mediumseagreen",
    "mediumslateblue",
    "mediumspringgreen",
    "mediumturquoise",
    "mediumvioletred",
    "midnightblue",
    "mintcream",
    "mistyrose",
    "moccasin",
    "navajowhite",
    "navy",
    "oldlace",
    "olive",
    "olivedrab",
    "orange",
    "orangered",
    "orchid",
    "palegoldenrod",
    "palegreen",
    "paleturquoise",
    "palevioletred",
    "papayawhip",
    "peachpuff",
    "peru",
    "pink",
    "plum",
    "powderblue",
    "purple",
    "rebeccapurple",
    "red",
    "rosybrown",
    "royalblue",
    "saddlebrown",
    "salmon",
    "sandybrown",
    "seagreen",
    "seashell",
    "sienna",
    "silver",
    "skyblue",
    "slateblue",
    "slategray",
    "slategrey",
    "snow",
    "springgreen",
    "steelblue",
    "tan",
    "teal",
    "thistle",
    "tomato",
    "transparent",
    "turquoise",
    "violet",
    "wheat",
    "white",
    "whitesmoke",
    "yellow",
    "yellowgreen",
  ].map((name) => name.toLowerCase()),
);

const COLOUR_TOKEN_NAMES: ReadonlySet<string> = new Set(
  Object.values(COLOUR_THEME_TOKENS),
);
const SHAPE_COLOUR_TOKEN_NAMES: ReadonlySet<string> = new Set(
  Object.values(SHAPE_COLOUR_THEME_TOKENS),
);
const LENGTH_TOKEN_NAMES: ReadonlySet<string> = new Set(
  Object.values(SHAPE_LENGTH_THEME_TOKENS),
);
const SHADOW_TOKEN_NAMES: ReadonlySet<string> = new Set(
  Object.values(SHAPE_SHADOW_THEME_TOKENS),
);

/**
 * Built-in `var()` references between `--app-*` custom properties declared
 * in `console/src/styles/tokens.css` (light and dark blocks combined).
 *
 * The table covers every property whose value references another token, not
 * only the overridable roles: internal aliases such as `state-active-bg`
 * (-> `fill`) or `nav-selected-bg` (-> `accent-soft`) are valid `var()`
 * targets for an override, so a cycle can close through them
 * (`surface -> state-active-bg -> fill -> surface`).  An override replaces
 * one role's declaration; every other property keeps its built-in value, so
 * these edges are always possible in the effective graph and the cycle check
 * has to include them too.  The rejection rule built on top of this table is
 * limited to cycles that contain a new Group 2 colour role (see
 * `assertThemeTokenReferenceAcyclic`), so keeping the full built-in
 * information does not narrow the historical behaviour of the 37 old roles.
 * Kept in sync with the stylesheet by `themeTokenValidation.test.ts`.
 */
export const BUILTIN_THEME_TOKEN_REFERENCES: Readonly<
  Record<string, readonly string[]>
> = {
  "accent-active": ["accent"],
  "accent-border": ["accent"],
  "accent-faint": ["accent"],
  "accent-ring": ["accent"],
  "accent-soft": ["accent"],
  "accent-soft-hover": ["accent-hover"],
  "accent-text": ["accent"],
  "focus-ring": ["accent-text"],
  "font-body": ["font-scale"],
  "font-caption": ["font-scale"],
  "font-secondary": ["font-scale"],
  "font-subtitle": ["font-scale"],
  "font-title": ["font-scale"],
  glass: ["surface"],
  "hit-target": ["hit-desktop", "hit-touch"],
  "icon-box": ["font-scale"],
  "icon-button": ["font-scale"],
  "icon-default": ["font-scale"],
  "icon-lg": ["font-scale"],
  "icon-md": ["font-scale"],
  "icon-sm": ["font-scale"],
  "icon-xs": ["font-scale"],
  "nav-selected-bg": ["accent-soft"],
  "nav-selected-bg-hover": ["accent-soft-hover"],
  "nav-selected-text": ["accent", "accent-text"],
  "selected-bg": ["accent-soft"],
  "selected-bg-hover": ["accent-soft-hover"],
  "selected-border": ["accent-border"],
  "state-active-bg": ["fill"],
  "state-hover-bg": ["fill-subtle"],
  "state-selected-bg": ["selected-bg"],
  "state-selected-border": ["selected-border"],
};

/** Index of the first token at or after `index` that carries content. */
function nextTokenIndex(tokens: CSSToken[], index: number): number {
  let cursor = index;
  while (cursor < tokens.length && isTokenWhiteSpaceOrComment(tokens[cursor])) {
    cursor += 1;
  }
  return cursor;
}

/**
 * Every `--app-<role>` name referenced by a value, parsed with the CSS Syntax
 * tokenizer and a small recursive walk over the grammar the browser applies:
 * comments and quoted strings are not references, function names are
 * case-insensitive and may be escaped (`VAR(`, `v\61 r(`), identifier escapes
 * decode inside custom-property names (`var(\2d -app-fill)` and a hex escape
 * closed by a newline both reach `--app-fill`), and `#var(` / `x\+var(` are a
 * hash token and another function name rather than `var()`.
 *
 * `if()` adds the custom properties its condition queries: `style()` tests
 * with nested boolean groups (`style(((--app-text) and (--app-fill)))`),
 * negation (`style(not (--app-fill: red))`) and any number of parentheses.
 * Comparisons keep their evaluated text: `style(--app-text: var(--app-fill))`
 * and range comparisons (`style(var(--app-fill) = 1)`,
 * `style(calc(var(--app-fill)) > 0)`, `style(if(style(--app-fill): 1) = 1)`)
 * depend on what their operands evaluate, while a function standing alone in
 * a boolean test (`style(var(--app-fill))`) does not.  A `style()` in a
 * branch value or
 * inside another `style()`'s comparison text is not a query, and a
 * `supports()` declaration is never evaluated —
 * `supports(--flag: var(--app-fill))` reads nothing.
 * Custom-property names are case-sensitive, so `var(--app-Fill)` matches
 * nothing.  Fallbacks and `if()` branches stay in the token stream, so a
 * nested reference still participates in the cycle check.
 */
export function findThemeTokenReferences(value: string): string[] {
  const tokens = tokenize({ css: value });
  const references: string[] = [];
  const addReference = (name: string): void => {
    if (name.startsWith("--app-") && /^[a-z0-9-]+$/.test(name.slice(6))) {
      references.push(name.slice(6));
    }
  };
  collectValueReferences(tokens, 0, tokens.length, addReference);
  return references;
}

/** Kind of a component value block opened (or closed) by a token. */
type BlockKind = "paren" | "square" | "curly";

function openerBlockKind(token: CSSToken): BlockKind | null {
  if (isTokenFunction(token) || isTokenOpenParen(token)) return "paren";
  if (isTokenOpenSquare(token)) return "square";
  if (isTokenOpenCurly(token)) return "curly";
  return null;
}

function closerBlockKind(token: CSSToken): BlockKind | null {
  if (isTokenCloseParen(token)) return "paren";
  if (isTokenCloseSquare(token)) return "square";
  if (isTokenCloseCurly(token)) return "curly";
  return null;
}

function isBlockOpener(token: CSSToken): boolean {
  return openerBlockKind(token) !== null;
}

/**
 * Index of the token closing the block or function at `index`; the end if
 * none.  Brackets and braces nest alongside parentheses so a colon inside
 * `[x:y]` stays interior to its block.
 */
function matchingCloseParen(tokens: CSSToken[], index: number): number {
  const stack: BlockKind[] = [];
  const first = openerBlockKind(tokens[index]);
  if (first === null) return index;
  stack.push(first);
  for (let cursor = index + 1; cursor < tokens.length; cursor += 1) {
    const token = tokens[cursor];
    const open = openerBlockKind(token);
    if (open !== null) {
      stack.push(open);
      continue;
    }
    const close = closerBlockKind(token);
    if (close === null) continue;
    if (stack[stack.length - 1] === close) stack.pop();
    else {
      const matching = stack.lastIndexOf(close);
      stack.length = matching === -1 ? 0 : matching;
    }
    if (stack.length === 0) return cursor;
  }
  return tokens.length;
}

/**
 * References in an evaluated value range: `var()` names, plus everything an
 * `if()` condition and its branches evaluate.  Other functions are walked
 * transparently, so `calc(1px + var(--app-fill))` and a `var()` fallback that
 * holds an `if()` are both covered.
 */
function collectValueReferences(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  for (let index = start; index < end; index += 1) {
    const token = tokens[index];
    if (!isTokenFunction(token)) continue;
    const name = token[4].value.toLowerCase();
    if (name === "var") {
      const nameIndex = nextTokenIndex(tokens, index + 1);
      const property = tokens[nameIndex];
      if (isTokenIdent(property)) {
        const terminator = tokens[nextTokenIndex(tokens, nameIndex + 1)];
        if (isTokenComma(terminator) || isTokenCloseParen(terminator)) {
          addReference(property[4].value);
        }
      }
    } else if (name === "if") {
      collectIfReferences(tokens, index, addReference);
      index = matchingCloseParen(tokens, index);
    }
  }
}

/** `if( <condition> : <value> ; … )` — split the branches and walk both. */
function collectIfReferences(
  tokens: CSSToken[],
  ifIndex: number,
  addReference: (name: string) => void,
): void {
  const close = matchingCloseParen(tokens, ifIndex);
  let segmentStart = ifIndex + 1;
  let index = ifIndex + 1;
  while (index < close) {
    const token = tokens[index];
    if (isBlockOpener(token)) {
      index = matchingCloseParen(tokens, index) + 1;
      continue;
    }
    if (isTokenSemicolon(token)) {
      collectIfBranch(tokens, segmentStart, index, addReference);
      segmentStart = index + 1;
    }
    index += 1;
  }
  collectIfBranch(tokens, segmentStart, close, addReference);
}

/** One `condition : value` (or `else : value`) branch of an `if()`. */
function collectIfBranch(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  let colon = -1;
  let index = start;
  while (index < end) {
    const token = tokens[index];
    if (isBlockOpener(token)) {
      index = matchingCloseParen(tokens, index) + 1;
      continue;
    }
    if (isTokenColon(token)) {
      colon = index;
      break;
    }
    index += 1;
  }
  if (colon === -1) return;
  const first = nextTokenIndex(tokens, start);
  const isElse =
    first < colon &&
    isTokenIdent(tokens[first]) &&
    tokens[first][4].value.toLowerCase() === "else";
  if (!isElse) collectConditionReferences(tokens, start, colon, addReference);
  collectValueReferences(tokens, colon + 1, end, addReference);
}

/**
 * The condition of an `if()` holds `style()` queries and other tests.
 * `supports()` declarations (and `media()` queries) are syntax checks, not
 * evaluated values, so nothing inside them is a reference.
 */
function collectConditionReferences(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  let index = start;
  while (index < end) {
    const token = tokens[index];
    if (!isTokenFunction(token)) {
      index += 1;
      continue;
    }
    const name = token[4].value.toLowerCase();
    if (name === "style") {
      collectStyleQueryProperties(tokens, index, addReference);
    }
    index = matchingCloseParen(tokens, index) + 1;
  }
}

/** `style( <boolean expression of property tests> )`. */
function collectStyleQueryProperties(
  tokens: CSSToken[],
  styleIndex: number,
  addReference: (name: string) => void,
): void {
  collectStyleExpression(
    tokens,
    styleIndex + 1,
    matchingCloseParen(tokens, styleIndex),
    addReference,
  );
}

/**
 * Walk a `style()` argument range by the grammar of a style query.
 *
 * A range is one of:
 * - a property test: a single custom property name, optionally followed by
 *   `: <declaration value>` that runs to the end of the range;
 * - a range comparison: operands split at top-level `=`, `<` and `>`;
 * - a boolean list of tests joined by top-level `and` / `or`.
 *
 * Component value blocks (`(...)`, `[...]`, `{...}`) and function calls hide
 * their interior from the enclosing level, so a colon, comparison or boolean
 * word inside a block cannot decide the outer range.  Within a comparison, an
 * operand is a property read only when the whole operand is one custom
 * property name; otherwise it is value text whose functions (`var()`,
 * `if()`, …) are evaluated and whose bare names are ignored.  A test that
 * does not parse as a property test, a parenthesised group or a negation of
 * one is unknown and contributes no references.
 */
function collectStyleExpression(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  const content = trimContentRange(tokens, start, end);
  if (content.start >= content.end) return;
  const { start: s, end: e } = content;

  const colon = findTopLevelColon(tokens, s, e);
  if (colon !== -1) {
    const name = singleCustomPropertyName(tokens, s, colon);
    if (name !== null) {
      addReference(name);
      collectValueReferences(tokens, colon + 1, e, addReference);
      return;
    }
  }
  if (hasTopLevelComparison(tokens, s, e)) {
    collectComparisonOperands(tokens, s, e, addReference);
    return;
  }
  // A colon that does not start a property test makes the whole range an
  // unknown test: a boolean word inside it is text, not a test separator.
  if (colon !== -1) return;

  let termStart = s;
  let index = s;
  while (index < e) {
    const token = tokens[index];
    if (isBlockOpener(token)) {
      index = matchingCloseParen(tokens, index) + 1;
      continue;
    }
    if (isTokenIdent(token)) {
      const lower = token[4].value.toLowerCase();
      if (lower === "and" || lower === "or") {
        collectBooleanTest(tokens, termStart, index, addReference);
        termStart = index + 1;
      }
    }
    index += 1;
  }
  collectBooleanTest(tokens, termStart, e, addReference);
}

/** Trim leading and trailing whitespace / comment tokens from a range. */
function trimContentRange(
  tokens: CSSToken[],
  start: number,
  end: number,
): { start: number; end: number } {
  let first = start;
  let last = end - 1;
  while (first < end && isTokenWhiteSpaceOrComment(tokens[first])) first += 1;
  while (last >= first && isTokenWhiteSpaceOrComment(tokens[last])) last -= 1;
  return { start: first, end: last + 1 };
}

/**
 * One boolean test: a bare custom property name, a `: value` property test, a
 * parenthesised group, or `not` applied to a parenthesised group.  Anything
 * else is an unknown test and reads nothing.
 */
function collectBooleanTest(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  const content = trimContentRange(tokens, start, end);
  if (content.start >= content.end) return;
  const { start: s, end: e } = content;

  let index = s;
  let negated = false;
  while (index < e) {
    const token = tokens[index];
    if (!isTokenIdent(token) || token[4].value.toLowerCase() !== "not") break;
    negated = true;
    index = nextTokenIndex(tokens, index + 1);
  }
  if (index >= e) return;

  if (negated) {
    if (!isTokenOpenParen(tokens[index])) return;
    const close = matchingCloseParen(tokens, index);
    if (close >= e || nextTokenIndex(tokens, close + 1) < e) return;
    collectStyleExpression(tokens, index + 1, close, addReference);
    return;
  }

  const colon = findTopLevelColon(tokens, s, e);
  if (colon !== -1) {
    const name = singleCustomPropertyName(tokens, s, colon);
    if (name !== null) {
      addReference(name);
      collectValueReferences(tokens, colon + 1, e, addReference);
    }
    return;
  }

  const name = singleCustomPropertyName(tokens, s, e);
  if (name !== null) {
    addReference(name);
    return;
  }

  if (isTokenOpenParen(tokens[index])) {
    const close = matchingCloseParen(tokens, index);
    if (close < e && nextTokenIndex(tokens, close + 1) >= e) {
      collectStyleExpression(tokens, index + 1, close, addReference);
    }
  }
}

/** First top-level `:` with no block or function in between, or -1. */
function findTopLevelColon(
  tokens: CSSToken[],
  start: number,
  end: number,
): number {
  let index = start;
  while (index < end) {
    const token = tokens[index];
    if (isBlockOpener(token)) {
      index = matchingCloseParen(tokens, index) + 1;
      continue;
    }
    if (isTokenColon(token)) return index;
    index += 1;
  }
  return -1;
}

/** Do the tokens at this level carry a comparison operator (`=`, `<`, `>`)? */
function hasTopLevelComparison(
  tokens: CSSToken[],
  start: number,
  end: number,
): boolean {
  let index = start;
  while (index < end) {
    const token = tokens[index];
    if (isBlockOpener(token)) {
      index = matchingCloseParen(tokens, index) + 1;
      continue;
    }
    if (isTokenDelim(token) && isComparisonOperator(token[1])) return true;
    index += 1;
  }
  return false;
}

/**
 * The name when [start, end) holds exactly one custom property ident after
 * dropping whitespace and comments; otherwise null.
 */
function singleCustomPropertyName(
  tokens: CSSToken[],
  start: number,
  end: number,
): string | null {
  let found: string | null = null;
  for (let index = start; index < end; index += 1) {
    const token = tokens[index];
    if (isTokenWhiteSpaceOrComment(token)) continue;
    if (found !== null || !isTokenIdent(token)) return null;
    if (!token[4].value.startsWith("--")) return null;
    found = token[4].value;
  }
  return found;
}

function isComparisonOperator(value: string): boolean {
  return value === "=" || value === "<" || value === ">";
}

/** Operands of a range comparison, each read as a property or as value text. */
function collectComparisonOperands(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  let operandStart = start;
  let index = start;
  while (index < end) {
    const token = tokens[index];
    if (isBlockOpener(token)) {
      index = matchingCloseParen(tokens, index) + 1;
      continue;
    }
    if (isTokenDelim(token) && isComparisonOperator(token[1])) {
      collectComparisonOperand(tokens, operandStart, index, addReference);
      operandStart = index + 1;
    }
    index += 1;
  }
  collectComparisonOperand(tokens, operandStart, end, addReference);
}

/** One comparison operand: a whole custom property name, or evaluated text. */
function collectComparisonOperand(
  tokens: CSSToken[],
  start: number,
  end: number,
  addReference: (name: string) => void,
): void {
  const name = singleCustomPropertyName(tokens, start, end);
  if (name !== null) {
    addReference(name);
    return;
  }
  collectValueReferences(tokens, start, end, addReference);
}

/** Strip only the ASCII spaces CSS treats as whitespace around a value. */
export function trimShapeTokenValue(value: string): string {
  return value.replace(/^[ \t]+|[ \t]+$/g, "");
}

/** Split a box-shadow list on top-level commas; null if parens are broken. */
function splitLayers(value: string): string[] | null {
  const layers: string[] = [];
  let depth = 0;
  let start = 0;
  for (let index = 0; index < value.length; index += 1) {
    const char = value[index];
    if (char === "(") depth += 1;
    else if (char === ")") {
      depth -= 1;
      if (depth < 0) return null;
    } else if (char === "," && depth === 0) {
      layers.push(value.slice(start, index));
      start = index + 1;
    }
  }
  if (depth !== 0) return null;
  layers.push(value.slice(start));
  return layers.map((layer) => layer.trim());
}

/** Split one shadow layer on whitespace outside parentheses. */
function splitTokens(layer: string): string[] | null {
  const tokens: string[] = [];
  let depth = 0;
  let current = "";
  for (const char of layer) {
    if (char === "(") depth += 1;
    if (char === ")") {
      depth -= 1;
      if (depth < 0) return null;
    }
    if (/\s/.test(char) && depth === 0) {
      if (current !== "") tokens.push(current);
      current = "";
    } else {
      current += char;
    }
  }
  if (depth !== 0) return null;
  if (current !== "") tokens.push(current);
  return tokens;
}

interface ParsedColourArguments {
  tokens: string[];
  comma: boolean;
}

function parseColourArguments(body: string): ParsedColourArguments | null {
  if (!COLOUR_FUNCTION_CHARS.test(body)) return null;
  if (body.includes(",")) {
    if (body.includes("/")) return null;
    const parts = body.split(",").map((part) => part.trim());
    if (parts.some((part) => part === "" || /\s/.test(part))) return null;
    return { tokens: parts, comma: true };
  }
  const sections = body.split("/");
  if (sections.length > 2) return null;
  const main = sections[0].trim().split(/\s+/).filter(Boolean);
  const alpha =
    sections.length === 2
      ? sections[1].trim().split(/\s+/).filter(Boolean)
      : [];
  if (main.length !== 3) return null;
  if (sections.length === 2 && alpha.length !== 1) return null;
  return { tokens: [...main, ...alpha], comma: false };
}

function isColourComponent(token: string): boolean {
  if (token.toLowerCase() === "none") return true;
  return COLOUR_NUMBER.test(token) || COLOUR_PERCENTAGE.test(token);
}

/**
 * Hue channels (modern hsl()'s first argument and oklch()'s third) accept a
 * number or an angle only — a percentage is not valid there.
 */
function isHueComponent(token: string): boolean {
  return (
    token.toLowerCase() === "none" ||
    COLOUR_NUMBER.test(token) ||
    COLOUR_ANGLE.test(token)
  );
}

function isAlphaComponent(token: string): boolean {
  return COLOUR_NUMBER.test(token) || COLOUR_PERCENTAGE.test(token);
}

function isLegacyRgb(tokens: string[]): boolean {
  const channels = tokens.slice(0, 3);
  const allNumbers = channels.every((token) => COLOUR_NUMBER.test(token));
  const allPercentages = channels.every((token) =>
    COLOUR_PERCENTAGE.test(token),
  );
  if (!allNumbers && !allPercentages) return false;
  return tokens.length === 3 || isAlphaComponent(tokens[3]);
}

function isLegacyHsl(tokens: string[]): boolean {
  const hue = tokens[0];
  if (!COLOUR_NUMBER.test(hue) && !COLOUR_ANGLE.test(hue)) return false;
  const saturation = tokens[1];
  const lightness = tokens[2];
  if (
    !COLOUR_PERCENTAGE.test(saturation) ||
    !COLOUR_PERCENTAGE.test(lightness)
  ) {
    return false;
  }
  return tokens.length === 3 || isAlphaComponent(tokens[3]);
}

function isColourFunction(value: string): boolean {
  const match = COLOUR_FUNCTION.exec(value);
  if (match === null) return false;
  const [, name, body] = match;
  // oklch() / oklab() only accept the space-separated syntax.
  if ((name === "oklch" || name === "oklab") && body.includes(",")) {
    return false;
  }
  const parsed = parseColourArguments(body);
  if (parsed === null) return false;
  const { tokens, comma } = parsed;
  if (tokens.length < 3 || tokens.length > 4) return false;
  if (name === "rgb" || name === "rgba") {
    return comma
      ? isLegacyRgb(tokens)
      : tokens.every((token) => isColourComponent(token));
  }
  if (name === "hsl" || name === "hsla") {
    if (comma) return isLegacyHsl(tokens);
    return (
      isHueComponent(tokens[0]) &&
      tokens.slice(1).every((token) => isColourComponent(token))
    );
  }
  if (name === "oklab") {
    return tokens.every((token) => isColourComponent(token));
  }
  // oklch(): L C H [alpha]
  return (
    isColourComponent(tokens[0]) &&
    isColourComponent(tokens[1]) &&
    isHueComponent(tokens[2]) &&
    (tokens.length < 4 || isColourComponent(tokens[3]))
  );
}

function isColour(value: string, token: string, allowVar = true): boolean {
  if (HEX_COLOUR.test(value) || isColourFunction(value)) return true;
  if (NAMED_COLOURS.has(value.toLowerCase())) return true;
  if (!allowVar) return false;
  const reference = VAR_REFERENCE.exec(value);
  return (
    reference !== null &&
    reference[1] !== token &&
    COLOUR_TOKEN_NAMES.has(reference[1])
  );
}

function validateShadow(value: string): string | null {
  if (value === "none") return null;
  const layers = splitLayers(value);
  if (layers === null) return "has unbalanced parentheses";
  for (const layer of layers) {
    if (layer === "") return "contains an empty shadow layer";
    const tokens = splitTokens(layer);
    if (tokens === null) return "has unbalanced parentheses";
    if (tokens[0] === "inset") tokens.shift();
    let index = 0;
    while (index < tokens.length && SHADOW_LENGTH.test(tokens[index])) {
      index += 1;
    }
    if (index < 2 || index > 4) {
      return "each shadow needs 2 to 4 length values";
    }
    // Only blur-radius (the 3rd length) must be non-negative; a negative
    // spread-radius (the 4th length) is legal and common.
    if (index > 2 && tokens[2].startsWith("-")) {
      return "blur length must be non-negative";
    }
    const rest = tokens.slice(index);
    if (
      rest.length > 1 ||
      (rest.length === 1 && !isColour(rest[0], "", false))
    ) {
      return "a shadow accepts one colour after its lengths";
    }
  }
  return null;
}

function validateLength(token: string, value: string): string | null {
  if (token === "focus-ring-width") {
    const match = PX_LENGTH.exec(value);
    if (match === null || Number(match[1]) < 2) {
      return "must be a px length of at least 2px";
    }
    return null;
  }
  if (token === "focus-ring-offset") {
    if (value === "0" || LENGTH_WITHOUT_PERCENT.test(value)) return null;
    return "must be 0 or a non-negative length without a percentage";
  }
  if (value === "0" || LENGTH_WITH_UNIT.test(value)) return null;
  return "must be 0 or a non-negative length";
}

/** Return a reason when `value` does not fit the shape role `token`. */
export function validateShapeThemeTokenValue(
  token: string,
  value: string,
): string | null {
  if (value.length > MAX_VALUE_LENGTH) {
    return `must be at most ${MAX_VALUE_LENGTH} characters`;
  }
  if (
    UNSAFE_CHARACTERS.test(value) ||
    value.includes("*/") ||
    value.includes("\u000b") ||
    value.includes("\u000c")
  ) {
    return "contains characters that are not allowed in a declaration";
  }
  if (NON_ASCII_WHITESPACE.test(value)) {
    return "must use ASCII whitespace only";
  }
  const trimmed = trimShapeTokenValue(value);
  if (trimmed === "") return "must not be empty";
  if (LENGTH_TOKEN_NAMES.has(token)) {
    return validateLength(token, trimmed);
  }
  if (SHADOW_TOKEN_NAMES.has(token)) {
    return validateShadow(trimmed);
  }
  if (!SHAPE_COLOUR_TOKEN_NAMES.has(token)) {
    return "is not a shape theme role";
  }
  return isColour(trimmed, token) ? null : "must be a colour value";
}
