import { describe, expect, it } from "vitest";
import {
  SHAPE_COLOUR_THEME_TOKENS,
  SHAPE_LENGTH_THEME_TOKENS,
  SHAPE_SHADOW_THEME_TOKENS,
} from "./registry/slotKeys";
import {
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
});
