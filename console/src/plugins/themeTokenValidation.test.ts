import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  SHAPE_COLOUR_THEME_TOKENS,
  SHAPE_LENGTH_THEME_TOKENS,
  SHAPE_SHADOW_THEME_TOKENS,
} from "./registry/slotKeys";
import {
  BUILTIN_THEME_TOKEN_REFERENCES,
  findThemeTokenReferences,
  trimShapeTokenValue,
  validateShapeThemeTokenValue,
} from "./themeTokenValidation";

describe("validateShapeThemeTokenValue", () => {
  it("accepts a valid value for every role of each kind", () => {
    expect(
      Object.values({
        ...SHAPE_COLOUR_THEME_TOKENS,
        ...SHAPE_LENGTH_THEME_TOKENS,
        ...SHAPE_SHADOW_THEME_TOKENS,
      }),
    ).toHaveLength(15);
    for (const token of Object.values(SHAPE_COLOUR_THEME_TOKENS)) {
      expect(validateShapeThemeTokenValue(token, "#123456")).toBeNull();
    }
    for (const token of Object.values(SHAPE_LENGTH_THEME_TOKENS)) {
      expect(validateShapeThemeTokenValue(token, "4px")).toBeNull();
    }
    for (const token of Object.values(SHAPE_SHADOW_THEME_TOKENS)) {
      expect(validateShapeThemeTokenValue(token, "none")).toBeNull();
    }
  });

  it("accepts CSS colours and colour var references", () => {
    for (const value of [
      "#3366ff",
      "#abcd",
      "rgb(1, 2, 3)",
      "rgb(100%, 0%, 0%)",
      "rgba(255, 0, 0, 50%)",
      "rgb(0 0 0 / 50%)",
      "rgba(0,0,0,0.2)",
      "hsl(200, 10%, 20%)",
      "hsl(120deg, 50%, 50%)",
      "hsl(120 50 50)",
      "hsl(120deg 50% 50%)",
      "oklch(0.7 0.1 200)",
      "oklch(0.7 0.1 200deg)",
      "rebeccapurple",
      "currentColor",
      "var(--app-accent)",
      "var(--app-text-secondary)",
    ]) {
      expect(validateShapeThemeTokenValue("focus-ring", value)).toBeNull();
    }
  });

  it("rejects invalid colours and var references outside colour roles", () => {
    for (const value of [
      "fff",
      "12px",
      "not a colour",
      "rgb(1,2,3",
      "rgb(hello world 5)",
      "rgb(javascript)",
      "hsl(---)",
      "rgb(1 2 3 0.5)",
      "rgb(1 2 / 0.5)",
      "rgb(100%, 0, 0)",
      "rgba(100%, 0, 0, 0.5)",
      "hsl(120, 50, 50%)",
      "hsl(120, 50%, 50)",
      "oklch(0.7, 0.1, 200)",
      "oklab(0.7, 0.1, 0.1)",
      "url(x)",
      "var(--app-radius)",
      "var(--app-shadow-sm)",
      "var(--app-nope)",
      "var(--app-focus-ring)",
    ]) {
      expect(validateShapeThemeTokenValue("focus-ring", value)).not.toBeNull();
    }
  });

  it("rejects percentage hues in modern hsl() and oklch()", () => {
    for (const value of [
      "hsl(50% 60% 50%)",
      "hsla(25% 50% 50% / 0.5)",
      "oklch(70% 0.12 50%)",
    ]) {
      expect(validateShapeThemeTokenValue("focus-ring", value)).not.toBeNull();
    }
    for (const value of ["hsl(50deg 60% 50%)", "oklch(70% 0.12 50deg)"]) {
      expect(validateShapeThemeTokenValue("focus-ring", value)).toBeNull();
    }
  });

  it("accepts non-negative lengths in the supported units", () => {
    for (const value of [
      "0",
      "4px",
      "0.5rem",
      ".5rem",
      " 4px ",
      "2em",
      "3ch",
      "4vw",
      "5vh",
      "10%",
    ]) {
      expect(validateShapeThemeTokenValue("radius", value)).toBeNull();
    }
  });

  it("requires focus-ring-offset to be a length without percentage", () => {
    for (const value of ["0", "2px", "0.5rem", "2em", "3ch", "4vw", "5vh"]) {
      expect(
        validateShapeThemeTokenValue("focus-ring-offset", value),
      ).toBeNull();
    }
    for (const value of ["20%", "-1px", "2", "2rem%", "calc(2px)"]) {
      expect(
        validateShapeThemeTokenValue("focus-ring-offset", value),
      ).not.toBeNull();
    }
  });

  it("rejects negative, malformed and var lengths", () => {
    for (const value of [
      "-1px",
      "4",
      "4pt",
      "calc(4px)",
      "var(--app-radius)",
    ]) {
      expect(validateShapeThemeTokenValue("radius", value)).not.toBeNull();
    }
  });

  it("requires focus-ring-width to be a px length of at least 2px", () => {
    expect(validateShapeThemeTokenValue("focus-ring-width", "2px")).toBeNull();
    expect(
      validateShapeThemeTokenValue("focus-ring-width", "2.5px"),
    ).toBeNull();
    for (const value of ["0", "1px", "1.9px", "2rem", "2", "2em"]) {
      expect(
        validateShapeThemeTokenValue("focus-ring-width", value),
      ).not.toBeNull();
    }
  });

  it("accepts none and box-shadow lists", () => {
    for (const value of [
      "none",
      "0 1px",
      "0 .5px 1px #000",
      "0 1px 2px 3px #000",
      "0 1px 2px -1px #000",
      "0 10px 15px -3px rgba(0,0,0,0.1)",
      "0 1px 2px rgb(0, 0, 0)",
      "inset 0 0 0 2px #ffffff",
      "0 0 0 1px rgba(0,0,0,0.2), 0 2px 4px rgb(0, 0, 0)",
    ]) {
      expect(validateShapeThemeTokenValue("shadow-sm", value)).toBeNull();
    }
  });

  it("rejects malformed shadows", () => {
    for (const value of [
      "0",
      "0 0 0 0 1px #000",
      "0 1px 2px 3px 4px 5px #000",
      "0 1px 2px #000 #fff",
      "0 1px 2px 10% #000",
      "0 1px -2px #000",
      "0 1px 2px var(--app-accent)",
      "0 0 0 1px rgba(0,0,0,0.2), 0 2px 4px var(--app-text)",
      "0 1px 2px rgb(1 2 3",
      "red",
      "inset",
    ]) {
      expect(validateShapeThemeTokenValue("shadow-sm", value)).not.toBeNull();
    }
  });

  it("rejects non-ASCII whitespace and stores ASCII-trimmed values", () => {
    expect(
      validateShapeThemeTokenValue("radius", "\u00a04px\u00a0"),
    ).not.toBeNull();
    expect(validateShapeThemeTokenValue("radius", "\u30004px")).not.toBeNull();
    expect(trimShapeTokenValue(" 4px ")).toBe("4px");
    expect(trimShapeTokenValue("\t0\t")).toBe("0");
    expect(validateShapeThemeTokenValue("radius", "4px\u000b")).not.toBeNull();
    expect(validateShapeThemeTokenValue("radius", "4px\u000c")).not.toBeNull();
    expect(
      validateShapeThemeTokenValue("shadow-sm", "0\u000b1px #000"),
    ).not.toBeNull();
  });

  it("rejects keys outside the shape roles", () => {
    expect(validateShapeThemeTokenValue("bg", "#fff")).not.toBeNull();
  });

  it("rejects declaration separators, blank and overlong values", () => {
    for (const value of [
      "4px;",
      "4px}",
      "{",
      "4px\n",
      "4px /* x */",
      "   ",
      "x".repeat(257),
    ]) {
      expect(validateShapeThemeTokenValue("radius", value)).not.toBeNull();
    }
  });

  it("collects var() references including fallbacks", () => {
    expect(findThemeTokenReferences("var(--app-accent)")).toEqual(["accent"]);
    expect(findThemeTokenReferences("var(--app-focus-ring, #fff)")).toEqual([
      "focus-ring",
    ]);
    expect(
      findThemeTokenReferences("var(--app-accent, var(--app-fill))"),
    ).toEqual(["accent", "fill"]);
    expect(findThemeTokenReferences("#fff")).toEqual([]);
    // CSS function names are case-insensitive, custom properties are not.
    expect(findThemeTokenReferences("VAR(--app-focus-ring)")).toEqual([
      "focus-ring",
    ]);
    expect(findThemeTokenReferences("VaR(--app-focus-ring, #fff)")).toEqual([
      "focus-ring",
    ]);
    expect(findThemeTokenReferences("var(--app-Focus-ring)")).toEqual([]);
  });

  it("collects var() references split by CSS comments", () => {
    expect(findThemeTokenReferences("var(/* note */ --app-fill)")).toEqual([
      "fill",
    ]);
    expect(findThemeTokenReferences("var(--app-fill /* note */)")).toEqual([
      "fill",
    ]);
    expect(
      findThemeTokenReferences("var(/* note */ --app-focus-ring, #fff)"),
    ).toEqual(["focus-ring"]);
    // A commented-out reference is not a reference.
    expect(findThemeTokenReferences("#fff /* var(--app-fill) */")).toEqual([]);
  });

  it("decodes CSS identifier escapes in custom-property names", () => {
    // CSS: \66 (optionally space-terminated) and \000066 are both "f".
    expect(findThemeTokenReferences("var(--app-\\66 ill)")).toEqual(["fill"]);
    expect(findThemeTokenReferences("var(--app-\\000066ill)")).toEqual([
      "fill",
    ]);
    expect(findThemeTokenReferences("var(--\\61 pp-fill)")).toEqual(["fill"]);
    // A backslash before a non-hex character quotes it.
    expect(findThemeTokenReferences("var(--app-\\66\\69 ll)")).toEqual([
      "fill",
    ]);
  });

  it("ignores var() text inside CSS strings", () => {
    expect(
      findThemeTokenReferences('var(--app-text, "var(--app-focus-ring)")'),
    ).toEqual(["text"]);
    expect(findThemeTokenReferences("'var(--app-fill)'")).toEqual([]);
    // A comment marker inside a string is content, not a comment.
    expect(findThemeTokenReferences('"/*" var(--app-fill)')).toEqual(["fill"]);
    expect(findThemeTokenReferences('"a\\"b" var(--app-fill)')).toEqual([
      "fill",
    ]);
    // The string is not entered, so a quote inside a comment is harmless.
    expect(findThemeTokenReferences('/* " */ var(--app-fill)')).toEqual([
      "fill",
    ]);
  });

  it("does not split a var() function out of a longer identifier", () => {
    expect(findThemeTokenReferences("xvar(--app-fill)")).toEqual([]);
    expect(findThemeTokenReferences("my-var(--app-fill)")).toEqual([]);
    expect(findThemeTokenReferences("calc(1px + var(--app-fill))")).toEqual([
      "fill",
    ]);
  });

  it("decodes escaped function names and property prefixes", () => {
    // \61 = "a" and \2d = "-": CSS reads these as the same var() call.
    expect(findThemeTokenReferences("v\\61 r(--app-fill)")).toEqual(["fill"]);
    expect(findThemeTokenReferences("V\\000061R(--app-fill)")).toEqual([
      "fill",
    ]);
    expect(findThemeTokenReferences("var(\\2d -app-fill)")).toEqual(["fill"]);
    expect(findThemeTokenReferences("var(\\2d\\2d app-fill)")).toEqual([
      "fill",
    ]);
    // A hex escape is closed by one newline, CRLF included.
    expect(findThemeTokenReferences("var(--app-\\66\r\nill)")).toEqual([
      "fill",
    ]);
    expect(findThemeTokenReferences("var(--app-\\66\rill)")).toEqual(["fill"]);
  });

  it("reads style() queries inside an if() value as references", () => {
    expect(findThemeTokenReferences("if(style(--app-fill): #2468ac)")).toEqual([
      "fill",
    ]);
    expect(
      findThemeTokenReferences("if(style(--app-state-active-bg): #2468ac)"),
    ).toEqual(["state-active-bg"]);
    // `not` and nested branches still read the property.
    expect(
      findThemeTokenReferences("if(not style(--app-focus-ring): #fff)"),
    ).toEqual(["focus-ring"]);
    expect(
      findThemeTokenReferences(
        "if(style(--app-text): red; else: var(--app-fill))",
      ),
    ).toEqual(["text", "fill"]);
    // style() outside if() is not a query, and names stay case-sensitive.
    expect(findThemeTokenReferences("calc(style(--app-fill))")).toEqual([]);
    expect(findThemeTokenReferences("if(style(--app-Fill): #2468ac)")).toEqual(
      [],
    );
  });

  it("reads parenthesised style() queries in an if() condition", () => {
    expect(
      findThemeTokenReferences("if(style((--app-fill)): #2468ac)"),
    ).toEqual(["fill"]);
    expect(
      findThemeTokenReferences("if(style(((--app-fill))): #2468ac)"),
    ).toEqual(["fill"]);
    expect(
      findThemeTokenReferences("if((style(--app-fill)): #2468ac)"),
    ).toEqual(["fill"]);
    expect(
      findThemeTokenReferences(
        "if(style(--app-text): red; style(--app-fill): blue; else: green)",
      ),
    ).toEqual(["text", "fill"]);
  });

  it("collects every property a combined style() query reads", () => {
    expect(
      findThemeTokenReferences(
        "if(style((--app-text) and (--app-fill)): #2468ac)",
      ),
    ).toEqual(["text", "fill"]);
    expect(
      findThemeTokenReferences(
        "if(style((--app-fill) and (--app-text)): #2468ac)",
      ),
    ).toEqual(["fill", "text"]);
    expect(
      findThemeTokenReferences("if(style(not (--app-fill: red)): #2468ac)"),
    ).toEqual(["fill"]);
    expect(
      findThemeTokenReferences(
        "if(style((--app-text) or (--app-fill: red)): #2468ac)",
      ),
    ).toEqual(["text", "fill"]);
  });

  it("ignores style() inside a supports() declaration", () => {
    expect(
      findThemeTokenReferences(
        "if(supports(--flag: style(--app-focus-ring)): #2468ac)",
      ),
    ).toEqual([]);
    expect(
      findThemeTokenReferences(
        "if(supports((--flag: style(--app-focus-ring))) and style(--app-text): #2468ac)",
      ),
    ).toEqual(["text"]);
  });

  it("ignores style() tokens that are not if() condition queries", () => {
    // A branch value is plain tokens, even when it spells style(...).
    expect(
      findThemeTokenReferences(
        "if(style(--app-accent): #2468ac; else: style(--app-fill))",
      ),
    ).toEqual(["accent"]);
    // A nested style() is comparison text of the outer query.
    expect(
      findThemeTokenReferences(
        "if(style(--app-accent: style(--app-fill)): #2468ac)",
      ),
    ).toEqual(["accent"]);
  });

  it("walks nested boolean groups and comparison values to full depth", () => {
    const rows: Array<[string, string[]]> = [
      ["if(style(((--app-text) and (--app-fill))): #2468ac)", ["text", "fill"]],
      [
        "if(style(((--app-text: red) or (--app-fill))): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(style(not ((--app-text: red) or (--app-fill: red))): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(style((--app-text) and ((--app-text-secondary) and (--app-state-active-bg))): #2468ac)",
        ["text", "text-secondary", "state-active-bg"],
      ],
      ["if(style(((--app-fill) and (--app-text))): #2468ac)", ["fill", "text"]],
      [
        "if(style(((--app-text) and (--app-text-secondary))): #2468ac)",
        ["text", "text-secondary"],
      ],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("keeps comparison text and supports() declarations out of the queries", () => {
    const rows: Array<[string, string[]]> = [
      [
        "if(not style(--app-text: red and (--app-focus-ring)): #2468ac)",
        ["text"],
      ],
      ["if(not style(--app-text: red or --app-focus-ring): #2468ac)", ["text"]],
      [
        "if(not style((--app-text: red and (--app-focus-ring))): #2468ac)",
        ["text"],
      ],
      ["if(not style(--app-text: red --app-focus-ring): #2468ac)", ["text"]],
      ["if(supports(--flag: var(--app-focus-ring)): #2468ac)", []],
      [
        "if(supports(--flag: if(style(--app-focus-ring): red)) and style(--app-text): #2468ac)",
        ["text"],
      ],
      [
        "if(supports(--flag: style(--app-focus-ring)) and style(--app-fill): #2468ac)",
        ["fill"],
      ],
      ["if(not style(--app-text: var(--app-fill)): #2468ac)", ["text", "fill"]],
      [
        "if(not style(--app-text: if(style(--app-fill): red)): #2468ac)",
        ["text", "fill"],
      ],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("reads the evaluated operands of style() range comparisons", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style(var(--app-fill) = 1): #2468ac)", ["fill"]],
      [
        "if(not style(1 = var(--app-state-active-bg)): #2468ac)",
        ["state-active-bg"],
      ],
      ["if(style(if(style(--app-fill): 1) = 1): #2468ac)", ["fill"]],
      ["if(not style(calc(var(--app-fill)) > 0): #2468ac)", ["fill"]],
      [
        "if(not style(--app-text = var(--app-fill)): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(style((if(style(--app-fill): 1) = 1) and (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
      ["if(not style(var(--app-text) = 1): #2468ac)", ["text"]],
      ["if(not style(--app-fill = 1): #2468ac)", ["fill"]],
      [
        "if(style(--app-text: red): #aabbcc; else: if(style(--app-fill): #2468ac))",
        ["text", "fill"],
      ],
      [
        "if(supports(--flag: if(style(var(--app-focus-ring) = 1): red)) and style(--app-text): #2468ac)",
        ["text"],
      ],
      [
        "if(not style(--app-text: red = (--app-focus-ring)): #2468ac)",
        ["text"],
      ],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("only evaluates functions that are range comparison operands", () => {
    const rows: Array<[string, string[]]> = [
      ["if(style(var(--app-focus-ring)): red; else: #2468ac)", []],
      [
        "if(style((calc(var(--app-focus-ring))) or (--app-text)): #2468ac)",
        ["text"],
      ],
      [
        "if(style((if(style(--app-focus-ring = 1): 1)) or (--app-text)): #2468ac)",
        ["text"],
      ],
      ["if(style((var(--app-focus-ring)) or (1 = 1)): #2468ac)", []],
      ["if(style(var(--app-fill)): red; else: #2468ac)", []],
      ["if(style((calc(var(--app-fill))) or (--app-text)): #2468ac)", ["text"]],
      [
        "if(style((if(style(--app-fill = 1): 1)) or (--app-text)): #2468ac)",
        ["text"],
      ],
      ["if(style((var(--app-fill)) or (1 = 1)): #2468ac)", []],
      [
        "if(style((var(--app-fill) = 1) or (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
      ["if(style(0 < if(style(--app-fill): 1) < 2): #2468ac)", ["fill"]],
      [
        "if(style(1 = if(style(--app-state-active-bg): 1)): #2468ac)",
        ["state-active-bg"],
      ],
      [
        "if(style(1 = var(--missing, if(style(--app-fill): 1))): #2468ac)",
        ["fill"],
      ],
      ["if(style(1 = if(style(--app-text): 1)): #2468ac)", ["text"]],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("reads comparison operands wrapped in parentheses", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style((var(--app-fill)) = 1): #2468ac)", ["fill"]],
      [
        "if(not style(1 = (var(--app-state-active-bg))): #2468ac)",
        ["state-active-bg"],
      ],
      ["if(not style(((if(style(--app-fill): 1))) = 1): #2468ac)", ["fill"]],
      ["if(not style((calc(var(--app-fill))) > 0): #2468ac)", ["fill"]],
      ["if(not style(0 < (if(style(--app-fill): 1)) < 2): #2468ac)", ["fill"]],
      [
        "if(style((1 = (var(--app-fill))) or (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
      ["if(not style((var(--app-text)) = 1): #2468ac)", ["text"]],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("keeps colon and boolean words inside comparison values", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style(1 = var(--app-fill): red): #2468ac)", ["fill"]],
      [
        "if(not style(1 = if(style(--app-state-active-bg): 1): red): #2468ac)",
        ["state-active-bg"],
      ],
      ["if(not style(1 = red and var(--app-fill)): #2468ac)", ["fill"]],
      [
        "if(not style(1 = var(--app-text) or var(--app-fill)): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(not style(--app-text: red and var(--app-fill)): #2468ac)",
        ["text", "fill"],
      ],
      ["if(not style(1 = --app-fill): #2468ac)", ["fill"]],
      ["if(not style(--app-fill = 1): #2468ac)", ["fill"]],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("does not read bare names inside a parenthesised comparison value", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style(1 = (--app-fill)): #2468ac)", []],
      ["if(not style((--app-fill) = 1): #2468ac)", []],
      ["if(not style(1 = (--app-focus-ring)): #2468ac)", []],
      ["if(not style((--app-focus-ring) = 1): #2468ac)", []],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("classifies levels around property prefixes and bracket blocks", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style(var(--app-fill): red = 1): #2468ac)", ["fill"]],
      [
        "if(not style(if(style(--app-state-active-bg): 1): red = 1): #2468ac)",
        ["state-active-bg"],
      ],
      ["if(not style(red: blue = --app-fill): #2468ac)", ["fill"]],
      ["if(not style((var(--app-fill)): red < 1): #2468ac)", ["fill"]],
      ["if(not style([x:y] = --app-fill): #2468ac)", ["fill"]],
      [
        "if(not style(var(--app-state-active-bg) [x:y] = 1): #2468ac)",
        ["state-active-bg"],
      ],
      ["if(not style([x:y] = var(--app-fill)): #2468ac)", ["fill"]],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("does not read bare names inside compound comparison values", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style(1 = red: --app-fill): #2468ac)", []],
      ["if(not style(1 = red: --app-state-active-bg): #2468ac)", []],
      ["if(not style(1 = red: --app-focus-ring): #2468ac)", []],
      ["if(not style(1 = red --app-fill): #2468ac)", []],
      ["if(not style(0 < red --app-fill < 2): #2468ac)", []],
      ["if(not style(1 = [--app-fill]): #2468ac)", []],
      ["if(not style(1 = red and --app-fill): #2468ac)", []],
      ["if(not style(1 = red --app-focus-ring): #2468ac)", []],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("keeps whole-property comparison operands and evaluated value text", () => {
    const rows: Array<[string, string[]]> = [
      ["if(not style(var(--app-fill): red = 1): #2468ac)", ["fill"]],
      ["if(not style(var(--app-text): red = 1): #2468ac)", ["text"]],
      ["if(not style(1 = --app-fill/**/): #2468ac)", ["fill"]],
      ["if(not style(0 < --app-fill < 2): #2468ac)", ["fill"]],
      ["if(not style(--app-text: 1 = --app-fill): #2468ac)", ["text"]],
      ["if(not style(1 = red: var(--app-fill)): #2468ac)", ["fill"]],
      ["if(not style(1 = [var(--app-fill)]): #2468ac)", ["fill"]],
      ["if(not style(1 = red var(--app-fill)): #2468ac)", ["fill"]],
      [
        "if(not style(--app-text: var(--app-fill) = 1): #2468ac)",
        ["text", "fill"],
      ],
      ["if(not style([x:y] = var(--app-fill)): #2468ac)", ["fill"]],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("keeps if() branch boundaries inside bracketed blocks", () => {
    const rows: Array<[string, string[]]> = [
      [
        "if(not style(1 = if(style(--app-text): [;] var(--app-fill))): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(not style(1 = if(style(--app-text): [a;b] if(style(--app-state-active-bg): 1))): #2468ac)",
        ["text", "state-active-bg"],
      ],
      [
        "if(not style(1 = if(style(--app-text): [;var(--app-fill)])): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(not style(--app-text: if(style(--app-text): [a;b] var(--missing, var(--app-fill)))): #2468ac)",
        ["text", "text", "fill"],
      ],
      [
        "if(not style(1 = if(style(--app-text): {a;b} var(--app-fill); else: 2)): #2468ac)",
        ["text", "fill"],
      ],
      [
        "if(not style(1 = if(style(--app-text): [;] var(--app-text-secondary))): #2468ac)",
        ["text", "text-secondary"],
      ],
      [
        "if(not style(1 = if(style(--app-text): [;] --app-fill)): #2468ac)",
        ["text"],
      ],
      [
        "if(not style(1 = if(style(--app-text: red): [x;y]; else: var(--app-fill))): #2468ac)",
        ["text", "fill"],
      ],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("ignores unknown tests and non-evaluated boolean terms", () => {
    const rows: Array<[string, string[]]> = [
      ["if(style((foo: --app-fill) or (--app-text)): #2468ac)", ["text"]],
      [
        "if(style((foo: (--app-state-active-bg)) or (--app-text)): #2468ac)",
        ["text"],
      ],
      ["if(style((foo: --app-focus-ring) or (--app-text)): #2468ac)", ["text"]],
      ["if(style((foo: var(--app-fill)) or (--app-text)): #2468ac)", ["text"]],
      ["if(style((--app-fill red) or (--app-text)): #2468ac)", ["text"]],
      ["if(style(([--app-fill]) or (--app-text)): #2468ac)", ["text"]],
      ["if(style((not --app-fill) or (--app-text)): #2468ac)", ["text"]],
      ["if(style(([--app-focus-ring]) or (--app-text)): #2468ac)", ["text"]],
      ["if(style((--app-fill) or (--app-text)): #2468ac)", ["fill", "text"]],
      [
        "if(style((not (--app-fill)) or (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
      [
        "if(style((--app-fill: red) or (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
      [
        "if(style(([x:y] = --app-fill) or (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("does not split boolean words inside an unknown colon test", () => {
    const rows: Array<[string, string[]]> = [
      [
        "if(style((foo: red or (--app-focus-ring)) or (--app-text)): #2468ac)",
        ["text"],
      ],
      [
        "if(style((foo: red or (--app-fill)) or (--app-text)): #2468ac)",
        ["text"],
      ],
      [
        "if(style((foo: red) or (--app-fill) or (--app-text)): #2468ac)",
        ["fill", "text"],
      ],
      ["if(style(foo: red or (--app-fill)): #2468ac)", []],
    ];
    for (const [value, expected] of rows) {
      expect(findThemeTokenReferences(value)).toEqual(expected);
    }
  });

  it("keeps #var() and escaped function names out of the references", () => {
    // `#var` is a hash token; `x\+var` is a function named "x+var".
    expect(
      findThemeTokenReferences("var(--app-text, #var(--app-focus-ring))"),
    ).toEqual(["text"]);
    expect(
      findThemeTokenReferences("var(--app-text, x\\+var(--app-focus-ring))"),
    ).toEqual(["text"]);
  });

  it("keeps the built-in reference table in sync with tokens.css", () => {
    const css = readFileSync(
      join(process.cwd(), "src", "styles", "tokens.css"),
      "utf8",
    ).replace(/\/\*[\s\S]*?\*\//g, " ");
    const expected: Record<string, string[]> = {};
    for (const match of css.matchAll(/--app-([a-z0-9-]+)\s*:\s*([^;]+);/g)) {
      const name = match[1];
      const refs = findThemeTokenReferences(match[2]);
      if (refs.length === 0) continue;
      const bucket = (expected[name] ??= []);
      for (const target of refs) {
        if (!bucket.includes(target)) bucket.push(target);
      }
    }
    const actual: Record<string, string[]> = {};
    for (const [token, targets] of Object.entries(
      BUILTIN_THEME_TOKEN_REFERENCES,
    )) {
      actual[token] = [...targets];
    }
    for (const bucket of Object.values(expected)) bucket.sort();
    for (const bucket of Object.values(actual)) bucket.sort();
    expect(actual).toEqual(expected);
  });
});
