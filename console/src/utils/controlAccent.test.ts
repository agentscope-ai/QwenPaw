import { describe, expect, it } from "vitest";
import { controlAccent } from "./controlAccent";

describe("controlAccent", () => {
  it("lets CSS restore built-in colors when reset or invalid", () => {
    for (const input of [undefined, "", "var(--unsafe)", "bad input"])
      expect(controlAccent(input, false)).toBeUndefined();
  });
  it("preserves usable opaque hues and normalizes translucent input", () => {
    expect(controlAccent("#5eead4", true)?.fill).toBe("rgb(94, 234, 212)");
    expect(controlAccent("#11223300", false)?.fill).toBe("rgb(17, 34, 51)");
  });
  it.each([
    "#fff",
    "#000",
    "#5eead4",
    "#0000ff",
    "#888888",
    "rgb(255, 255, 0)",
  ])("protects both modes with %s", (accent) => {
    for (const dark of [false, true]) {
      const colors = controlAccent(accent, dark)!;
      for (const key of ["ink", "fill"] as const) {
        const rgb = colors[key]!.match(/\d+/g)!.map(Number);
        const lum = rgb.reduce((sum, c, i) => {
          const x = c / 255;
          return (
            sum +
            [0.2126, 0.7152, 0.0722][i] *
              (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4)
          );
        }, 0);
        const ratio = dark ? (lum + 0.05) / 0.075 : 1.05 / (lum + 0.05);
        expect(ratio).toBeGreaterThanOrEqual(key === "ink" ? 4.5 : 3);
      }
    }
  });
});
