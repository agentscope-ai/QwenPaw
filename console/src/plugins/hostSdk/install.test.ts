/**
 * install.test.ts — validates the public window.QwenPaw.chat API surface.
 *
 * Focuses on the sugar/wiring layer in install.ts; the underlying registry
 * mechanics (LIFO, audit, disposeAll) are covered by chatExtensions.test.ts.
 */
import { describe, it, expect, beforeEach } from "vitest";
import type React from "react";
import { installHostSdk } from "./install";
import { installHostExternals } from "../hostExternals";
import { chatExtensions } from "../registry/chatExtensions";
import { auditStore } from "../registry/audit";
import type { ThemeTokenOverrides } from "../registry/types";
import { EXTENDED_THEME_TOKENS } from "../registry/slotKeys";
import {
  clearPluginSdkDeclarations,
  setPluginSdkDeclaration,
} from "../registry/pluginSdk";
import {
  BUILTIN_THEME_TOKEN_REFERENCES,
  findThemeTokenReferences,
} from "../themeTokenValidation";

beforeEach(() => {
  // Reset the window.QwenPaw namespace before each test so installHostSdk
  // attaches fresh references.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  (window as any).QwenPaw = undefined;
  installHostExternals();
  installHostSdk();
  chatExtensions.__resetForTests();
  clearPluginSdkDeclarations();
  auditStore.clear();
});

describe("window.QwenPaw.chat.welcome", () => {
  it("set(partial) writes multiple scalar fields", () => {
    window.QwenPaw.chat!.welcome.set("p1", {
      greeting: "Hi",
      avatar: "/a.png",
    });
    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["welcome.greeting"]?.value).toBe("Hi");
    expect(snap["welcome.avatar"]?.value).toBe("/a.png");
    expect(snap["welcome.nick"]).toBeUndefined();
  });

  it("set() returns a Disposable that reverts every field it wrote", () => {
    const d = window.QwenPaw.chat!.welcome.set("p1", {
      greeting: "Hi",
      avatar: "/a.png",
    });
    d.dispose();
    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["welcome.greeting"]).toBeUndefined();
    expect(snap["welcome.avatar"]).toBeUndefined();
  });

  it("set() from different plugins on different fields coexist (no overwrite)", () => {
    window.QwenPaw.chat!.welcome.set("p1", { greeting: "P1 hi" });
    window.QwenPaw.chat!.welcome.set("p2", { avatar: "/p2.png" });
    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["welcome.greeting"]?.pluginId).toBe("p1");
    expect(snap["welcome.avatar"]?.pluginId).toBe("p2");
  });

  it("render(node) writes a welcome.render scalar", () => {
    window.QwenPaw.chat!.welcome.render("p1", "<plain node>");
    const entry = chatExtensions.getScalarSnapshot()["welcome.render"];
    expect(entry?.pluginId).toBe("p1");
    expect(typeof entry?.value).toBe("function");
  });

  it("render(fn) keeps the fn as-is", () => {
    const fn = () => null as never;
    window.QwenPaw.chat!.welcome.render("p1", fn);
    expect(chatExtensions.getScalarSnapshot()["welcome.render"]?.value).toBe(
      fn,
    );
  });
});

describe("window.QwenPaw.chat.leftHeader", () => {
  it("set(partial) writes header.leftLogo / header.leftTitle", () => {
    window.QwenPaw.chat!.leftHeader.set("p1", {
      title: "MyApp",
      logo: "/logo.png",
    });
    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["header.leftTitle"]?.value).toBe("MyApp");
    expect(snap["header.leftLogo"]?.value).toBe("/logo.png");
  });

  it("render(node) writes header.leftHeader.render scalar", () => {
    window.QwenPaw.chat!.leftHeader.render("p1", "<custom>");
    expect(
      chatExtensions.getScalarSnapshot()["header.leftHeader.render"]?.value,
    ).toBe("<custom>");
  });
});

describe("window.QwenPaw.chat.theme / sender", () => {
  it("theme.set(partial) writes theme.colorPrimary", () => {
    window.QwenPaw.chat!.theme.set("p1", { colorPrimary: "#123456" });
    expect(
      chatExtensions.getScalarSnapshot()["theme.colorPrimary"]?.value,
    ).toBe("#123456");
  });

  it("theme.overrideTokens(pluginId, tokens) is exposed", () => {
    expect(typeof window.QwenPaw.chat!.theme.overrideTokens).toBe("function");
  });

  it("theme.overrideTokens writes both schemes per token", () => {
    window.QwenPaw.chat!.theme.overrideTokens("p1", {
      surface: { light: "#fff", dark: "#111" },
      "surface-raised": { light: "#fafafa", dark: "#222" },
    });
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.surface).toEqual({
      pluginId: "p1",
      value: { light: "#fff", dark: "#111" },
    });
    expect(snap["surface-raised"]?.value.dark).toBe("#222");
    expect(snap.bg).toBeUndefined();
  });

  it("theme.overrideTokens dispose reverts only that plugin's tokens", () => {
    const d = window.QwenPaw.chat!.theme.overrideTokens("p1", {
      border: { light: "#ccc", dark: "#333" },
    });
    d.dispose();
    expect(chatExtensions.getThemeTokenSnapshot().border).toBeUndefined();
  });

  it("theme.overrideTokens stacks per token and falls back on dispose", () => {
    const first = window.QwenPaw.chat!.theme.overrideTokens("p1", {
      text: { light: "#111", dark: "#eee" },
    });
    const second = window.QwenPaw.chat!.theme.overrideTokens("p2", {
      text: { light: "#222", dark: "#ddd" },
    });
    expect(chatExtensions.getThemeTokenSnapshot().text?.value.light).toBe(
      "#222",
    );
    second.dispose();
    expect(chatExtensions.getThemeTokenSnapshot().text?.value.light).toBe(
      "#111",
    );
    first.dispose();
    expect(chatExtensions.getThemeTokenSnapshot().text).toBeUndefined();
  });

  it("theme.overrideTokens rejects a token missing one scheme", () => {
    const partial = { bg: { light: "#fff" } } as unknown as ThemeTokenOverrides;
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p1", partial),
    ).toThrow(/both "light" and "dark"/);
  });

  it("theme.overrideTokens rejects unknown token names", () => {
    const unknown = {
      "not-a-role": { light: "#fff", dark: "#000" },
    } as unknown as ThemeTokenOverrides;
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p1", unknown),
    ).toThrow(/unknown token "not-a-role"/);
  });

  it("theme.overrideTokens accepts the semantic colour roles", () => {
    setPluginSdkDeclaration("p1", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("p1", {
      "surface-subtle": { light: "#fafafa", dark: "#1a1a1a" },
      accent: { light: "#ff6600", dark: "#ffaa00" },
      "success-bg": { light: "#e8f5e9", dark: "#134e1f" },
    });
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap["surface-subtle"]?.value.dark).toBe("#1a1a1a");
    expect(snap.accent?.value.light).toBe("#ff6600");
    expect(snap["success-bg"]?.value.dark).toBe("#134e1f");
    d.dispose();
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
  });

  it("accepts every extended role in one call", () => {
    setPluginSdkDeclaration("p1", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const all = Object.fromEntries(
      Object.values(EXTENDED_THEME_TOKENS).map((role) => [
        role,
        { light: "#123456", dark: "#654321" },
      ]),
    ) as ThemeTokenOverrides;
    window.QwenPaw.chat!.theme.overrideTokens("p1", all);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(Object.keys(snap)).toHaveLength(
      Object.values(EXTENDED_THEME_TOKENS).length,
    );
    for (const role of Object.values(EXTENDED_THEME_TOKENS)) {
      expect(snap[role]?.value.light).toBe("#123456");
    }
  });

  it("rejects a role whose case does not match", () => {
    const wrong = {
      Accent: { light: "#fff", dark: "#000" },
    } as unknown as ThemeTokenOverrides;
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p1", wrong),
    ).toThrow(/unknown token "Accent"/);
  });

  it("rejects a role written with the --app- prefix", () => {
    const prefixed = {
      "app-accent": { light: "#fff", dark: "#000" },
    } as unknown as ThemeTokenOverrides;
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p1", prefixed),
    ).toThrow(/unknown token "app-accent"/);
  });

  it("rejects an extended role when the plugin declares no SDK at all", () => {
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-undeclared", {
        accent: { light: "#ffffff", dark: "#000000" },
      }),
    ).toThrow(/requires the "themeTokens" capability/);
  });

  it("accepts a PEP 440 epoch version the backend already validated", () => {
    // The backend treats `0!1.2.0` as the same release as `1.2.0` and returns
    // the capability for both. Re-parsing the raw string here rejected the
    // epoch spelling, so only the capability is consulted now.
    setPluginSdkDeclaration("p-epoch", {
      version: "0!1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("p-epoch", {
      accent: { light: "#ffffff", dark: "#000000" },
    });
    d.dispose();
  });

  it("rejects an extended role when the SDK is new enough but undeclared", () => {
    setPluginSdkDeclaration("p-nocap", { version: "1.2.0", capabilities: [] });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-nocap", {
        accent: { light: "#ffffff", dark: "#000000" },
      }),
    ).toThrow(/themeTokens/);
  });

  it("accepts an extended role when both the version and capability match", () => {
    setPluginSdkDeclaration("p-ok", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("p-ok", {
      accent: { light: "#ffffff", dark: "#000000" },
    });
    expect(chatExtensions.getThemeTokenSnapshot().accent?.value.light).toBe(
      "#ffffff",
    );
    d.dispose();
  });

  it("keeps the original six roles usable without any declaration", () => {
    const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
      surface: { light: "#ffffff", dark: "#111111" },
    });
    expect(chatExtensions.getThemeTokenSnapshot().surface?.value.dark).toBe(
      "#111111",
    );
    d.dispose();
  });

  it("rejects an empty scheme value on an extended role", () => {
    const empty = {
      accent: { light: "", dark: "#000" },
    } as unknown as ThemeTokenOverrides;
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p1", empty),
    ).toThrow(/must provide both "light" and "dark"/);
  });

  it("requires themeShapeTokens for the shape roles and accepts them when declared", () => {
    const shapeRoles: ThemeTokenOverrides = {
      radius: { light: "8px", dark: "12px" },
      "radius-card": { light: "12px", dark: "16px" },
      "radius-panel": { light: "16px", dark: "20px" },
      "focus-ring-width": { light: "2px", dark: "3px" },
      "focus-ring-offset": { light: "2px", dark: "2px" },
      "focus-ring": { light: "#2563eb", dark: "var(--app-accent)" },
      "shadow-sm": { light: "0 1px 2px rgba(0,0,0,0.2)", dark: "none" },
      "shadow-md": {
        light: "0 2px 8px rgba(0,0,0,0.2)",
        dark: "inset 0 0 0 2px #fff",
      },
      "shadow-panel": { light: "none", dark: "0 4px 16px rgba(0,0,0,0.4)" },
      "scrollbar-thumb": { light: "rgba(0,0,0,0.2)", dark: "#333333" },
      "scrollbar-thumb-hover": { light: "rgba(0,0,0,0.4)", dark: "#555555" },
      fill: { light: "currentColor", dark: "#ffffff" },
      "fill-subtle": {
        light: "rgba(0,0,0,0.05)",
        dark: "rgba(255,255,255,0.1)",
      },
      "fill-faint": {
        light: "rgba(0,0,0,0.03)",
        dark: "rgba(255,255,255,0.06)",
      },
      "fill-strong": {
        light: "rgba(0,0,0,0.2)",
        dark: "rgba(255,255,255,0.4)",
      },
    };
    setPluginSdkDeclaration("p-old", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-old", {
        radius: { light: "8px", dark: "8px" },
      }),
    ).toThrow(/themeShapeTokens/);

    setPluginSdkDeclaration("p-shape", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("p-shape", shapeRoles);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(Object.keys(snap)).toHaveLength(Object.keys(shapeRoles).length);
    expect(snap.radius?.value.light).toBe("8px");
    expect(snap["focus-ring"]?.value.dark).toBe("var(--app-accent)");
    d.dispose();
  });

  it.each([
    ["radius", "12", /non-negative length/],
    ["radius", "-4px", /non-negative length/],
    ["radius", "4px; color: red", /not allowed in a declaration/],
    ["focus-ring", "var(--app-shadow-sm)", /must be a colour/],
    ["focus-ring", "not a colour", /must be a colour/],
    ["focus-ring-width", "1px", /at least 2px/],
    ["focus-ring-width", "1rem", /px length/],
    ["shadow-sm", "0", /2 to 4 length values/],
    ["shadow-md", "0 1px 2px 3px 4px #000", /2 to 4 length values/],
  ])("rejects an invalid shape value for %s (%s)", (role, value, pattern) => {
    setPluginSdkDeclaration("p-shape", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-shape", {
        [role]: { light: value, dark: value },
      } as ThemeTokenOverrides),
    ).toThrow(pattern);
  });

  it("stores shape values trimmed and rejects a mixed batch atomically", () => {
    setPluginSdkDeclaration("p-shape", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-shape", {
      radius: { light: " 8px ", dark: " 12px " },
      "shadow-sm": { light: " none ", dark: " 0 1px 2px #000 " },
    });
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.radius?.value.light).toBe("8px");
    expect(snap.radius?.value.dark).toBe("12px");
    expect(snap["shadow-sm"]?.value.light).toBe("none");

    window.QwenPaw.chat!.disposeAll("p-shape");
    expect(chatExtensions.getThemeTokenSnapshot()).toEqual({});

    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-shape", {
        bg: { light: "#123456", dark: "#654321" },
        radius: { light: "8px", dark: "not-a-length" },
      }),
    ).toThrow(/non-negative length/);
    expect(chatExtensions.getThemeTokenSnapshot()).toEqual({});
  });

  it("rejects circular var() references within one registration", () => {
    setPluginSdkDeclaration("p-shape", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-shape", {
        fill: { light: "var(--app-focus-ring)", dark: "var(--app-focus-ring)" },
        "focus-ring": { light: "var(--app-fill)", dark: "var(--app-fill)" },
      }),
    ).toThrow(/circular var\(\) reference/);
    expect(chatExtensions.getThemeTokenSnapshot()).toEqual({});
  });

  it("rejects a circular reference formed across stacked plugin overrides", () => {
    setPluginSdkDeclaration("p-one", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    setPluginSdkDeclaration("p-two", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-one", {
      "focus-ring": { light: "var(--app-fill)", dark: "var(--app-fill)" },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-two", {
        fill: { light: "var(--app-focus-ring)", dark: "var(--app-focus-ring)" },
      }),
    ).toThrow(/circular var\(\) reference/);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap["focus-ring"]?.pluginId).toBe("p-one");
    expect(snap.fill).toBeUndefined();
  });

  it("rejects a cycle that a literal override currently hides below it", () => {
    // A: focus-ring -> fill, B: focus-ring literal, C: fill -> focus-ring.
    // All three must not register: disposing B would expose A's reference
    // and close the cycle, so C is refused while B still hides it.
    for (const plugin of ["p-a", "p-b", "p-c"]) {
      setPluginSdkDeclaration(plugin, {
        version: "1.3.0",
        capabilities: ["themeShapeTokens"],
      });
    }
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      "focus-ring": { light: "var(--app-fill)", dark: "var(--app-fill)" },
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-b", {
      "focus-ring": { light: "#2563eb", dark: "#1d4ed8" },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-c", {
        fill: { light: "var(--app-focus-ring)", dark: "var(--app-focus-ring)" },
      }),
    ).toThrow(/circular var\(\) reference/);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap["focus-ring"]?.pluginId).toBe("p-b");
    expect(snap.fill).toBeUndefined();
  });

  it("rejects a cycle that closes through a built-in tokens.css reference", () => {
    // tokens.css: --app-focus-ring: var(--app-accent-text).
    // A: accent-text -> fill, B: focus-ring literal, C: fill -> focus-ring.
    for (const plugin of ["p-a", "p-b", "p-c"]) {
      setPluginSdkDeclaration(plugin, {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
    }
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      "accent-text": { light: "var(--app-fill)", dark: "var(--app-fill)" },
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-b", {
      "focus-ring": { light: "#2563eb", dark: "#1d4ed8" },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-c", {
        fill: { light: "var(--app-focus-ring)", dark: "var(--app-focus-ring)" },
      }),
    ).toThrow(/circular var\(\) reference/);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap["focus-ring"]?.pluginId).toBe("p-b");
    expect(snap.fill).toBeUndefined();
  });

  it("rejects a cycle that runs through a var() fallback", () => {
    // A: surface -> focus-ring (fallback form), B: surface literal,
    // C: focus-ring -> surface.
    for (const plugin of ["p-a", "p-b", "p-c"]) {
      setPluginSdkDeclaration(plugin, {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
    }
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      surface: {
        light: "var(--app-focus-ring, #fff)",
        dark: "var(--app-focus-ring, #fff)",
      },
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-b", {
      surface: { light: "#fff", dark: "#fff" },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-c", {
        "focus-ring": {
          light: "var(--app-surface)",
          dark: "var(--app-surface)",
        },
      }),
    ).toThrow(/circular var\(\) reference/);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.surface?.pluginId).toBe("p-b");
    expect(snap["focus-ring"]).toBeUndefined();
  });

  it.each(["light", "dark"] as const)(
    "rejects cycles spelled with CSS escapes and newlines (%s)",
    (scheme) => {
      // Legacy roles accept any non-empty text, so a legacy colour can spell
      // its var() call with a function-name escape, a custom-property escape,
      // or a hex escape closed by a CRLF newline.  The G2 role then points
      // back at the legacy one.
      for (const spelling of [
        "v\\61 r(--app-fill)",
        "var(\\2d -app-fill)",
        "var(--app-\\66\r\nill)",
      ]) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-upper", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, spelling, "#334455"),
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
          surface: { light: "#abcdef", dark: "#fedcba" },
        });
        expect(() =>
          window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, "var(--app-surface)", "#334455"),
          }),
        ).toThrow(/circular var\(\) reference/);
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-upper");
      }
    },
  );

  it("accepts legacy values whose fallback only looks like a var() call", () => {
    // `#var(...)` is a hash token and `x\+var(...)` a function named
    // `x+var`; neither is a var() reference, so no cycle is reported.
    setPluginSdkDeclaration("p-legacy", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
      accent: {
        light: "var(--app-text, #var(--app-focus-ring))",
        dark: "var(--app-text, x\\+var(--app-focus-ring))",
      },
    });
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.accent?.value.light).toBe(
      "var(--app-text, #var(--app-focus-ring))",
    );
    expect(snap.accent?.value.dark).toBe(
      "var(--app-text, x\\+var(--app-focus-ring))",
    );
    d.dispose();
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
  });

  it.each(["light", "dark"] as const)(
    "rejects a cycle formed through an if(style()) query (%s)",
    (scheme) => {
      // A legacy role can read --app-fill through a style() query without any
      // var(), so C's fill -> surface closes the cycle.
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-upper", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style(--app-fill): #2468ac)",
          "#345678",
        ),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
        surface: { light: "#abcdef", dark: "#fedcba" },
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects a cycle through a parenthesised style() query (%s)",
    (scheme) => {
      // `style((--app-fill))` is the same query as the bare form.
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style((--app-fill)): #2468ac)",
          "#345678",
        ),
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "accepts style() tokens outside the if() condition (%s)",
    (scheme) => {
      // The else branch spells style() as a value and the comparison text
      // holds another style(); neither queries a custom property, so
      // fill -> surface stays acyclic.
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style(--app-accent): #2468ac; else: style(--app-fill))",
          "#345678",
        ),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-new", {
        fill: schemePair(scheme, "var(--app-surface)", "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
        "var(--app-surface)",
      );
    },
  );

  it.each(["light", "dark"] as const)(
    "accepts a style() nested in another style() query (%s)",
    (scheme) => {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style(--app-accent: style(--app-fill)): #2468ac)",
          "#345678",
        ),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-new", {
        fill: schemePair(scheme, "var(--app-surface)", "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
        "var(--app-surface)",
      );
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects an if(style()) cycle through an internal alias (%s)",
    (scheme) => {
      // tokens.css: --app-state-active-bg: var(--app-fill).
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style(--app-state-active-bg): #2468ac)",
          "#345678",
        ),
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects an if(style()) cycle exposed after a stacked override is disposed (%s)",
    (scheme) => {
      // A: surface reads fill via style(), B: surface literal, C: fill ->
      // surface.  B hides A right now, but disposing B would close the cycle.
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: schemePair(
          scheme,
          "if(style(--app-fill): #2468ac)",
          "#ffffff",
        ),
      });
      const top = window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#fefefe", dark: "#010101" },
      });
      top.dispose();
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap.surface?.pluginId).toBe("p-a");
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-surface)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects an if(style()) cycle after disposeAll() removes the stacked override (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: schemePair(
          scheme,
          "if(style(--app-fill): #2468ac)",
          "#ffffff",
        ),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#fefefe", dark: "#010101" },
      });
      window.QwenPaw.chat!.disposeAll("p-b");
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap.surface?.pluginId).toBe("p-a");
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-surface)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects an if(style()) alias cycle exposed after a stacked override is disposed (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: schemePair(
          scheme,
          "if(style(--app-state-active-bg): #2468ac)",
          "#ffffff",
        ),
      });
      const top = window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#fefefe", dark: "#010101" },
      });
      top.dispose();
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-surface)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects a cycle through a combined style() query (%s)",
    (scheme) => {
      // Both `(--app-text)` and `(--app-fill)` are read by the query.
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style((--app-text) and (--app-fill)): #2468ac)",
          "#345678",
        ),
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects a cycle through a negated style() query (%s)",
    (scheme) => {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(style(not (--app-fill: red)): #2468ac)",
          "#345678",
        ),
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "ignores style() inside a supports() declaration in an if() condition (%s)",
    (scheme) => {
      // `style(--app-focus-ring)` is the declaration value compared by
      // supports(), not a style query; accent -> surface stays acyclic.
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(supports(--flag: style(--app-focus-ring)): #2468ac)",
          "#345678",
        ),
        accent: schemePair(scheme, "var(--app-surface)", "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value[scheme]).toBe(
        "var(--app-surface)",
      );
      d.dispose();
    },
  );

  it.each(["light", "dark"] as const)(
    "still reads the style() query beside a supports() test (%s)",
    (scheme) => {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(supports((--flag: style(--app-focus-ring))) and style(--app-text): #2468ac)",
          "#345678",
        ),
        accent: schemePair(scheme, "var(--app-surface)", "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value[scheme]).toBe(
        "var(--app-surface)",
      );
      d.dispose();
    },
  );

  it.each([
    "if(style(((--app-text) and (--app-fill))): #2468ac)",
    "if(style(((--app-text: red) or (--app-fill))): #2468ac)",
    "if(style(not ((--app-text: red) or (--app-fill: red))): #2468ac)",
    "if(style((--app-text) and ((--app-text-secondary) and (--app-state-active-bg))): #2468ac)",
  ])("rejects a nested boolean style() cycle on every path (%s)", (value) => {
    for (const scheme of ["light", "dark"] as const) {
      for (const path of ["direct", "dispose", "disposeAll"] as const) {
        for (const plugin of ["p-legacy", "p-upper", "p-new"]) {
          setPluginSdkDeclaration(plugin, {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
        }
        setPluginSdkDeclaration("p-upper", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        const upper =
          path === "direct"
            ? null
            : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                surface: { light: "#abcdef", dark: "#fedcba" },
              });
        expect(() =>
          window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, "var(--app-surface)", "#345678"),
          }),
        ).toThrow(/circular var\(\) reference/);
        expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
        if (path === "dispose") upper?.dispose();
        if (path === "disposeAll") {
          window.QwenPaw.chat!.disposeAll("p-upper");
        }
        const snap = chatExtensions.getThemeTokenSnapshot();
        expect(snap.surface?.pluginId).toBe("p-legacy");
        expect(snap.surface?.value[scheme]).toBe(value);
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    }
  });

  it.each([
    "if(not style(--app-text: var(--app-fill)): #2468ac)",
    "if(not style(--app-text: if(style(--app-fill): red)): #2468ac)",
    "if(supports(--flag: style(--app-focus-ring)) and style(--app-fill): #2468ac)",
  ])("rejects a cycle through evaluated comparison text (%s)", (value) => {
    for (const scheme of ["light", "dark"] as const) {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(scheme, value, "#123456"),
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        }),
      ).toThrow(/circular var\(\) reference/);
      expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
      window.QwenPaw.chat!.disposeAll("p-legacy");
    }
  });

  it.each([
    "if(not style(--app-text: red and (--app-focus-ring)): #2468ac)",
    "if(not style(--app-text: red or --app-focus-ring): #2468ac)",
    "if(supports(--flag: var(--app-focus-ring)): #2468ac)",
    "if(supports(--flag: if(style(--app-focus-ring): red)) and style(--app-text): #2468ac)",
  ])(
    "accepts legacy values whose style() text is not a query (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          accent: schemePair(scheme, value, "#123456"),
        });
        expect(
          chatExtensions.getThemeTokenSnapshot().accent?.value[scheme],
        ).toBe(value);
        d.dispose();
        expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      }
    },
  );

  it.each([
    "if(not style(var(--app-fill) = 1): #2468ac)",
    "if(not style(1 = var(--app-state-active-bg)): #2468ac)",
    "if(style(if(style(--app-fill): 1) = 1): #2468ac)",
    "if(not style(calc(var(--app-fill)) > 0): #2468ac)",
    "if(not style(--app-text = var(--app-fill)): #2468ac)",
    "if(style((if(style(--app-fill): 1) = 1) and (--app-text)): #2468ac)",
  ])(
    "rejects a cycle through a style() range comparison on every path (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        for (const path of ["direct", "dispose", "disposeAll"] as const) {
          setPluginSdkDeclaration("p-legacy", {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
          setPluginSdkDeclaration("p-upper", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          setPluginSdkDeclaration("p-new", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
            surface: schemePair(scheme, value, "#123456"),
          });
          const upper =
            path === "direct"
              ? null
              : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                  surface: { light: "#abcdef", dark: "#fedcba" },
                });
          expect(() =>
            window.QwenPaw.chat!.theme.overrideTokens("p-new", {
              fill: schemePair(scheme, "var(--app-surface)", "#345678"),
            }),
          ).toThrow(/circular var\(\) reference/);
          expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
          if (path === "dispose") upper?.dispose();
          if (path === "disposeAll") {
            window.QwenPaw.chat!.disposeAll("p-upper");
          }
          const snap = chatExtensions.getThemeTokenSnapshot();
          expect(snap.surface?.pluginId).toBe("p-legacy");
          expect(snap.surface?.value[scheme]).toBe(value);
          window.QwenPaw.chat!.disposeAll("p-legacy");
          window.QwenPaw.chat!.disposeAll("p-new");
        }
      }
    },
  );

  it.each(["light", "dark"] as const)(
    "accepts a range comparison against a literal fill (%s)",
    (scheme) => {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(not style(var(--app-fill) = 1): #2468ac)",
          "#123456",
        ),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-new", {
        fill: schemePair(scheme, "#aabbcc", "#123456"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
        "#aabbcc",
      );
    },
  );

  it.each(["light", "dark"] as const)(
    "accepts a range comparison that reads an unrelated role (%s)",
    (scheme) => {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(
          scheme,
          "if(not style(var(--app-text) = 1): #2468ac)",
          "#123456",
        ),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-new", {
        fill: schemePair(scheme, "var(--app-surface)", "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
        "var(--app-surface)",
      );
    },
  );

  it.each([
    "if(supports(--flag: if(style(var(--app-focus-ring) = 1): red)) and style(--app-text): #2468ac)",
    "if(not style(--app-text: red = (--app-focus-ring)): #2468ac)",
  ])(
    "accepts a legacy accent whose range text is not a query (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          accent: schemePair(scheme, value, "#123456"),
        });
        expect(
          chatExtensions.getThemeTokenSnapshot().accent?.value[scheme],
        ).toBe(value);
        d.dispose();
        expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      }
    },
  );

  it.each([
    "if(style(var(--app-focus-ring)): red; else: #2468ac)",
    "if(style((calc(var(--app-focus-ring))) or (--app-text)): #2468ac)",
    "if(style((if(style(--app-focus-ring = 1): 1)) or (--app-text)): #2468ac)",
    "if(style((var(--app-focus-ring)) or (1 = 1)): #2468ac)",
  ])(
    "accepts a legacy accent whose style() function is not a range operand (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        const d = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          accent: schemePair(scheme, value, "#123456"),
        });
        expect(
          chatExtensions.getThemeTokenSnapshot().accent?.value[scheme],
        ).toBe(value);
        d.dispose();
        expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      }
    },
  );

  it.each([
    "if(style(var(--app-fill)): red; else: #2468ac)",
    "if(style((calc(var(--app-fill))) or (--app-text)): #2468ac)",
    "if(style((if(style(--app-fill = 1): 1)) or (--app-text)): #2468ac)",
    "if(style((var(--app-fill)) or (1 = 1)): #2468ac)",
  ])(
    "accepts a standalone style() function and keeps the fill chain acyclic (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        for (const path of ["direct", "dispose", "disposeAll"] as const) {
          setPluginSdkDeclaration("p-legacy", {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
          setPluginSdkDeclaration("p-upper", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          setPluginSdkDeclaration("p-new", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
            surface: schemePair(scheme, value, "#123456"),
          });
          const upper =
            path === "direct"
              ? null
              : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                  surface: { light: "#abcdef", dark: "#fedcba" },
                });
          const d = window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, "var(--app-surface)", "#345678"),
          });
          if (path === "dispose") upper?.dispose();
          if (path === "disposeAll") {
            window.QwenPaw.chat!.disposeAll("p-upper");
          }
          expect(
            chatExtensions.getThemeTokenSnapshot().fill?.value[scheme],
          ).toBe("var(--app-surface)");
          d.dispose();
          window.QwenPaw.chat!.disposeAll("p-legacy");
          window.QwenPaw.chat!.disposeAll("p-new");
        }
      }
    },
  );

  it.each([
    "if(style((var(--app-fill) = 1) or (--app-text)): #2468ac)",
    "if(style(0 < if(style(--app-fill): 1) < 2): #2468ac)",
    "if(style(1 = if(style(--app-state-active-bg): 1)): #2468ac)",
    "if(style(1 = var(--missing, if(style(--app-fill): 1))): #2468ac)",
  ])(
    "still rejects a real range comparison cycle on every path (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        for (const path of ["direct", "dispose", "disposeAll"] as const) {
          setPluginSdkDeclaration("p-legacy", {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
          setPluginSdkDeclaration("p-upper", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          setPluginSdkDeclaration("p-new", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
            surface: schemePair(scheme, value, "#123456"),
          });
          const upper =
            path === "direct"
              ? null
              : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                  surface: { light: "#abcdef", dark: "#fedcba" },
                });
          expect(() =>
            window.QwenPaw.chat!.theme.overrideTokens("p-new", {
              fill: schemePair(scheme, "var(--app-surface)", "#345678"),
            }),
          ).toThrow(/circular var\(\) reference/);
          expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
          if (path === "dispose") upper?.dispose();
          if (path === "disposeAll") {
            window.QwenPaw.chat!.disposeAll("p-upper");
          }
          window.QwenPaw.chat!.disposeAll("p-legacy");
          window.QwenPaw.chat!.disposeAll("p-new");
        }
      }
    },
  );

  it.each([
    ["if(style(0 < if(style(--app-fill): 1) < 2): #2468ac)", "#aabbcc"],
    ["if(style(1 = if(style(--app-text): 1)): #2468ac)", "var(--app-surface)"],
  ])("accepts an acyclic range comparison (%s)", (value, fillValue) => {
    for (const scheme of ["light", "dark"] as const) {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(scheme, value, "#123456"),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-new", {
        fill: schemePair(scheme, fillValue, "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
        fillValue,
      );
      window.QwenPaw.chat!.disposeAll("p-legacy");
      window.QwenPaw.chat!.disposeAll("p-new");
    }
  });

  it.each([
    "if(not style((var(--app-fill)) = 1): #2468ac)",
    "if(not style(1 = (var(--app-state-active-bg))): #2468ac)",
    "if(not style(((if(style(--app-fill): 1))) = 1): #2468ac)",
    "if(not style((calc(var(--app-fill))) > 0): #2468ac)",
    "if(not style(0 < (if(style(--app-fill): 1)) < 2): #2468ac)",
    "if(style((1 = (var(--app-fill))) or (--app-text)): #2468ac)",
    "if(not style(1 = var(--app-fill): red): #2468ac)",
    "if(not style(1 = if(style(--app-state-active-bg): 1): red): #2468ac)",
    "if(not style(1 = red and var(--app-fill)): #2468ac)",
    "if(not style(1 = var(--app-text) or var(--app-fill)): #2468ac)",
    "if(not style(1 = --app-fill): #2468ac)",
    "if(not style(--app-text: red and var(--app-fill)): #2468ac)",
  ])(
    "rejects a parenthesised or colon comparison cycle on every path (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        for (const path of ["direct", "dispose", "disposeAll"] as const) {
          setPluginSdkDeclaration("p-legacy", {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
          setPluginSdkDeclaration("p-upper", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          setPluginSdkDeclaration("p-new", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
            surface: schemePair(scheme, value, "#123456"),
          });
          const upper =
            path === "direct"
              ? null
              : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                  surface: { light: "#abcdef", dark: "#fedcba" },
                });
          expect(() =>
            window.QwenPaw.chat!.theme.overrideTokens("p-new", {
              fill: schemePair(scheme, "var(--app-surface)", "#345678"),
            }),
          ).toThrow(/circular var\(\) reference/);
          expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
          if (path === "dispose") upper?.dispose();
          if (path === "disposeAll") {
            window.QwenPaw.chat!.disposeAll("p-upper");
          }
          window.QwenPaw.chat!.disposeAll("p-legacy");
          window.QwenPaw.chat!.disposeAll("p-new");
        }
      }
    },
  );

  it.each([
    "if(not style(1 = (--app-fill)): #2468ac)",
    "if(not style((--app-fill) = 1): #2468ac)",
  ])(
    "accepts a parenthesised bare name as a comparison value (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        const fill = window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        });
        expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
          "var(--app-surface)",
        );
        fill.dispose();
        window.QwenPaw.chat!.disposeAll("p-legacy");
      }
    },
  );

  it.each([
    "if(not style(1 = (--app-focus-ring)): #2468ac)",
    "if(not style((--app-focus-ring) = 1): #2468ac)",
  ])(
    "accepts a legacy accent whose parenthesised comparison names focus-ring (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          accent: schemePair(scheme, value, "#123456"),
        });
        expect(
          chatExtensions.getThemeTokenSnapshot().accent?.value[scheme],
        ).toBe(value);
        window.QwenPaw.chat!.disposeAll("p-legacy");
      }
    },
  );

  it.each([
    ["if(not style((var(--app-fill)) = 1): #2468ac)", "#aabbcc"],
    ["if(not style((var(--app-text)) = 1): #2468ac)", "var(--app-surface)"],
  ])(
    "accepts a parenthesised variable comparison operand (%s)",
    (value, fillValue) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, fillValue, "#345678"),
        });
        expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
          fillValue,
        );
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    },
  );

  it.each([
    "if(not style(var(--app-fill): red = 1): #2468ac)",
    "if(not style(if(style(--app-state-active-bg): 1): red = 1): #2468ac)",
    "if(not style(red: blue = --app-fill): #2468ac)",
    "if(not style((var(--app-fill)): red < 1): #2468ac)",
    "if(not style([x:y] = --app-fill): #2468ac)",
    "if(not style(var(--app-state-active-bg) [x:y] = 1): #2468ac)",
    "if(not style(1 = --app-fill/**/): #2468ac)",
    "if(not style(0 < --app-fill < 2): #2468ac)",
    "if(not style(1 = red: var(--app-fill)): #2468ac)",
    "if(not style(1 = [var(--app-fill)]): #2468ac)",
    "if(not style(1 = red var(--app-fill)): #2468ac)",
    "if(not style(--app-text: var(--app-fill) = 1): #2468ac)",
    "if(not style([x:y] = var(--app-fill)): #2468ac)",
  ])(
    "rejects a prefixed or bracketed comparison cycle on every path (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        for (const path of ["direct", "dispose", "disposeAll"] as const) {
          setPluginSdkDeclaration("p-legacy", {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
          setPluginSdkDeclaration("p-upper", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          setPluginSdkDeclaration("p-new", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
            surface: schemePair(scheme, value, "#123456"),
          });
          const upper =
            path === "direct"
              ? null
              : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                  surface: { light: "#abcdef", dark: "#fedcba" },
                });
          expect(() =>
            window.QwenPaw.chat!.theme.overrideTokens("p-new", {
              fill: schemePair(scheme, "var(--app-surface)", "#345678"),
            }),
          ).toThrow(/circular var\(\) reference/);
          expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
          if (path === "dispose") upper?.dispose();
          if (path === "disposeAll") {
            window.QwenPaw.chat!.disposeAll("p-upper");
          }
          window.QwenPaw.chat!.disposeAll("p-legacy");
          window.QwenPaw.chat!.disposeAll("p-new");
        }
      }
    },
  );

  it.each([
    "if(not style(1 = red: --app-fill): #2468ac)",
    "if(not style(1 = red: --app-state-active-bg): #2468ac)",
    "if(not style(1 = red --app-fill): #2468ac)",
    "if(not style(0 < red --app-fill < 2): #2468ac)",
    "if(not style(1 = [--app-fill]): #2468ac)",
    "if(not style(1 = red and --app-fill): #2468ac)",
    "if(not style(--app-text: 1 = --app-fill): #2468ac)",
  ])(
    "accepts compound comparison text without bare-name reads (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        const fill = window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, "var(--app-surface)", "#345678"),
        });
        expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
          "var(--app-surface)",
        );
        fill.dispose();
        window.QwenPaw.chat!.disposeAll("p-legacy");
      }
    },
  );

  it.each([
    ["if(not style(var(--app-fill): red = 1): #2468ac)", "#aabbcc"],
    ["if(not style(var(--app-text): red = 1): #2468ac)", "var(--app-surface)"],
  ])(
    "accepts a property-prefixed comparison value (%s)",
    (value, fillValue) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, fillValue, "#345678"),
        });
        expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
          fillValue,
        );
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    },
  );

  it.each([
    "if(not style(1 = red: --app-focus-ring): #2468ac)",
    "if(not style(1 = red --app-focus-ring): #2468ac)",
  ])(
    "accepts a legacy accent whose comparison text names focus-ring (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          accent: schemePair(scheme, value, "#123456"),
        });
        expect(
          chatExtensions.getThemeTokenSnapshot().accent?.value[scheme],
        ).toBe(value);
        window.QwenPaw.chat!.disposeAll("p-legacy");
      }
    },
  );

  it.each([
    "if(not style(1 = if(style(--app-text): [;] var(--app-fill))): #2468ac)",
    "if(not style(1 = if(style(--app-text): [a;b] if(style(--app-state-active-bg): 1))): #2468ac)",
    "if(not style(1 = if(style(--app-text): [;var(--app-fill)])): #2468ac)",
    "if(not style(--app-text: if(style(--app-text): [a;b] var(--missing, var(--app-fill)))): #2468ac)",
    "if(not style(1 = if(style(--app-text): {a;b} var(--app-fill); else: 2)): #2468ac)",
    "if(not style(1 = if(style(--app-text: red): [x;y]; else: var(--app-fill))): #2468ac)",
  ])("rejects an if() branch cycle inside bracketed blocks (%s)", (value) => {
    for (const scheme of ["light", "dark"] as const) {
      for (const path of ["direct", "dispose", "disposeAll"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-upper", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        const upper =
          path === "direct"
            ? null
            : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                surface: { light: "#abcdef", dark: "#fedcba" },
              });
        expect(() =>
          window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, "var(--app-surface)", "#345678"),
          }),
        ).toThrow(/circular var\(\) reference/);
        expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
        if (path === "dispose") upper?.dispose();
        if (path === "disposeAll") {
          window.QwenPaw.chat!.disposeAll("p-upper");
        }
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    }
  });

  it.each([
    "if(style((foo: --app-fill) or (--app-text)): #2468ac)",
    "if(style((foo: (--app-state-active-bg)) or (--app-text)): #2468ac)",
    "if(style((foo: var(--app-fill)) or (--app-text)): #2468ac)",
    "if(style((--app-fill red) or (--app-text)): #2468ac)",
    "if(style(([--app-fill]) or (--app-text)): #2468ac)",
    "if(style((not --app-fill) or (--app-text)): #2468ac)",
    "if(not style(1 = if(style(--app-text): [;] --app-fill)): #2468ac)",
    "if(not style(1 = if(style(--app-text): [;] var(--app-text-secondary))): #2468ac)",
  ])("accepts unknown or non-evaluated boolean tests (%s)", (value) => {
    for (const scheme of ["light", "dark"] as const) {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      setPluginSdkDeclaration("p-new", {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        surface: schemePair(scheme, value, "#123456"),
      });
      const fill = window.QwenPaw.chat!.theme.overrideTokens("p-new", {
        fill: schemePair(scheme, "var(--app-surface)", "#345678"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
        "var(--app-surface)",
      );
      fill.dispose();
      window.QwenPaw.chat!.disposeAll("p-legacy");
    }
  });

  it.each([
    [
      "if(not style(1 = if(style(--app-text): [;] var(--app-fill))): #2468ac)",
      "#aabbcc",
    ],
  ])(
    "accepts an if() branch cycle with a literal fill (%s)",
    (value, fillValue) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-new", {
          fill: schemePair(scheme, fillValue, "#345678"),
        });
        expect(chatExtensions.getThemeTokenSnapshot().fill?.value[scheme]).toBe(
          fillValue,
        );
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    },
  );

  it.each([
    "if(style((foo: --app-focus-ring) or (--app-text)): #2468ac)",
    "if(style(([--app-focus-ring]) or (--app-text)): #2468ac)",
  ])(
    "accepts a legacy accent whose unknown boolean test names focus-ring (%s)",
    (value) => {
      for (const scheme of ["light", "dark"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          accent: schemePair(scheme, value, "#123456"),
        });
        expect(
          chatExtensions.getThemeTokenSnapshot().accent?.value[scheme],
        ).toBe(value);
        window.QwenPaw.chat!.disposeAll("p-legacy");
      }
    },
  );

  it.each([
    "if(style((--app-fill) or (--app-text)): #2468ac)",
    "if(style((not (--app-fill)) or (--app-text)): #2468ac)",
    "if(style((--app-fill: red) or (--app-text)): #2468ac)",
    "if(style(([x:y] = --app-fill) or (--app-text)): #2468ac)",
  ])("rejects a real boolean group cycle on every path (%s)", (value) => {
    for (const scheme of ["light", "dark"] as const) {
      for (const path of ["direct", "dispose", "disposeAll"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-upper", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        const upper =
          path === "direct"
            ? null
            : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                surface: { light: "#abcdef", dark: "#fedcba" },
              });
        expect(() =>
          window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, "var(--app-surface)", "#345678"),
          }),
        ).toThrow(/circular var\(\) reference/);
        expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
        if (path === "dispose") upper?.dispose();
        if (path === "disposeAll") {
          window.QwenPaw.chat!.disposeAll("p-upper");
        }
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    }
  });

  it("accepts a legacy accent whose unknown colon test holds an or", () => {
    const value =
      "if(style((foo: red or (--app-focus-ring)) or (--app-text)): #2468ac)";
    for (const scheme of ["light", "dark"] as const) {
      setPluginSdkDeclaration("p-legacy", {
        version: "1.2.0",
        capabilities: ["themeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
        accent: schemePair(scheme, value, "#123456"),
      });
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value[scheme]).toBe(
        value,
      );
      window.QwenPaw.chat!.disposeAll("p-legacy");
    }
  });

  it.each([
    [
      "if(style((foo: red or (--app-fill)) or (--app-text)): #2468ac)",
      "var(--app-surface)",
    ],
    [
      "if(style((foo: red or (--app-fill)) or (--app-text)): #2468ac)",
      "#aabbcc",
    ],
  ])(
    "accepts an unknown colon test with a sibling or on every path (%s)",
    (value, fillValue) => {
      for (const scheme of ["light", "dark"] as const) {
        for (const path of ["direct", "dispose", "disposeAll"] as const) {
          setPluginSdkDeclaration("p-legacy", {
            version: "1.2.0",
            capabilities: ["themeTokens"],
          });
          setPluginSdkDeclaration("p-upper", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          setPluginSdkDeclaration("p-new", {
            version: "1.3.0",
            capabilities: ["themeTokens", "themeShapeTokens"],
          });
          window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
            surface: schemePair(scheme, value, "#123456"),
          });
          const upper =
            path === "direct"
              ? null
              : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                  surface: { light: "#abcdef", dark: "#fedcba" },
                });
          const fill = window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, fillValue, "#345678"),
          });
          expect(
            chatExtensions.getThemeTokenSnapshot().fill?.value[scheme],
          ).toBe(fillValue);
          fill.dispose();
          if (path === "dispose") upper?.dispose();
          if (path === "disposeAll") {
            window.QwenPaw.chat!.disposeAll("p-upper");
          }
          window.QwenPaw.chat!.disposeAll("p-legacy");
          window.QwenPaw.chat!.disposeAll("p-new");
        }
      }
    },
  );

  it("rejects a real sibling boolean test beside an unknown colon test", () => {
    const value =
      "if(style((foo: red) or (--app-fill) or (--app-text)): #2468ac)";
    for (const scheme of ["light", "dark"] as const) {
      for (const path of ["direct", "dispose", "disposeAll"] as const) {
        setPluginSdkDeclaration("p-legacy", {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
        setPluginSdkDeclaration("p-upper", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        setPluginSdkDeclaration("p-new", {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
        window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
          surface: schemePair(scheme, value, "#123456"),
        });
        const upper =
          path === "direct"
            ? null
            : window.QwenPaw.chat!.theme.overrideTokens("p-upper", {
                surface: { light: "#abcdef", dark: "#fedcba" },
              });
        expect(() =>
          window.QwenPaw.chat!.theme.overrideTokens("p-new", {
            fill: schemePair(scheme, "var(--app-surface)", "#345678"),
          }),
        ).toThrow(/circular var\(\) reference/);
        expect(chatExtensions.getThemeTokenSnapshot().fill).toBeUndefined();
        if (path === "dispose") upper?.dispose();
        if (path === "disposeAll") {
          window.QwenPaw.chat!.disposeAll("p-upper");
        }
        window.QwenPaw.chat!.disposeAll("p-legacy");
        window.QwenPaw.chat!.disposeAll("p-new");
      }
    }
  });

  it("accepts acyclic if(style()) values on legacy roles", () => {
    setPluginSdkDeclaration("p-legacy", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    setPluginSdkDeclaration("p-shape", {
      version: "1.3.0",
      capabilities: ["themeTokens", "themeShapeTokens"],
    });
    // Reading an old role nothing points back from stays accepted.
    const first = window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
      surface: {
        light: "if(style(--app-accent): #2468ac)",
        dark: "if(style(--app-accent): #2468ac)",
      },
    });
    expect(chatExtensions.getThemeTokenSnapshot().surface?.value.light).toBe(
      "if(style(--app-accent): #2468ac)",
    );
    first.dispose();
    // Reading fill while fill stays a plain colour is still acyclic.
    window.QwenPaw.chat!.theme.overrideTokens("p-shape", {
      fill: { light: "#abcdef", dark: "#abcdef" },
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-legacy", {
      surface: {
        light: "if(style(--app-fill): #2468ac)",
        dark: "if(style(--app-fill): #2468ac)",
      },
    });
    expect(chatExtensions.getThemeTokenSnapshot().surface?.value.light).toBe(
      "if(style(--app-fill): #2468ac)",
    );
  });

  it("allows a legacy plugin that overrides a built-in chain together", () => {
    // SDK 1.2.0 plugin, themeTokens only: accent -> accent-text plus a
    // literal accent-text in the same registration.  The literal covers the
    // built-in accent-text -> accent reference, so this is not a cycle and
    // must stay accepted.
    setPluginSdkDeclaration("legacy", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("legacy", {
      accent: {
        light: "var(--app-accent-text)",
        dark: "var(--app-accent-text)",
      },
      "accent-text": { light: "#2563eb", dark: "#93c5fd" },
    });
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.accent?.value.light).toBe("var(--app-accent-text)");
    expect(snap["accent-text"]?.value.light).toBe("#2563eb");
    d.dispose();
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
  });

  it("rejects a mixed cycle that reaches a G2 role through the built-in chain", () => {
    // A: accent -> fill, B: focus-ring literal, C: fill -> focus-ring.
    // After B is disposed: focus-ring -> accent-text -> accent -> fill -> focus-ring.
    for (const plugin of ["p-a", "p-b", "p-c"]) {
      setPluginSdkDeclaration(plugin, {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
    }
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      accent: { light: "var(--app-fill)", dark: "var(--app-fill)" },
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-b", {
      "focus-ring": { light: "#2563eb", dark: "#1d4ed8" },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-c", {
        fill: { light: "var(--app-focus-ring)", dark: "var(--app-focus-ring)" },
      }),
    ).toThrow(/circular var\(\) reference/);
  });

  it("rejects a mixed cycle through a literal accent-text override", () => {
    // A: accent -> fill, B: accent-text literal, C: fill -> accent-text.
    for (const plugin of ["p-a", "p-b", "p-c"]) {
      setPluginSdkDeclaration(plugin, {
        version: "1.3.0",
        capabilities: ["themeTokens", "themeShapeTokens"],
      });
    }
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      accent: { light: "var(--app-fill)", dark: "var(--app-fill)" },
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-b", {
      "accent-text": { light: "#2563eb", dark: "#93c5fd" },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-c", {
        fill: {
          light: "var(--app-accent-text)",
          dark: "var(--app-accent-text)",
        },
      }),
    ).toThrow(/circular var\(\) reference/);
  });

  it("rejects a cycle that closes through an internal tokens.css alias", () => {
    // tokens.css: --app-state-active-bg: var(--app-fill).
    // A: surface -> state-active-bg, B: fill -> surface.
    setPluginSdkDeclaration("p-a", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    setPluginSdkDeclaration("p-b", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      surface: {
        light: "var(--app-state-active-bg)",
        dark: "var(--app-state-active-bg)",
      },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        fill: {
          light: "var(--app-surface)",
          dark: "var(--app-surface)",
        },
      }),
    ).toThrow(/circular var\(\) reference/);
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.surface?.pluginId).toBe("p-a");
    expect(snap.fill).toBeUndefined();
  });

  it.each(["light", "dark"] as const)(
    "rejects an internal-alias cycle exposed after a stacked override is disposed (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: schemePair(scheme, "var(--app-state-active-bg)", "#ffffff"),
      });
      const top = window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#fefefe", dark: "#010101" },
      });
      top.dispose();
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap.surface?.pluginId).toBe("p-a");
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-surface)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects an internal-alias cycle while a stacked literal still hides it (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: schemePair(scheme, "var(--app-state-active-bg)", "#ffffff"),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#fefefe", dark: "#010101" },
      });
      // B is still on top, so the reference from A is hidden right now — but
      // disposing B would expose it, so C must be refused already.
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-surface)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap.surface?.pluginId).toBe("p-b");
      expect(snap.fill).toBeUndefined();
    },
  );

  it.each(["light", "dark"] as const)(
    "rejects an internal-alias cycle after disposeAll() removes the stacked override (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeTokens", "themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: schemePair(scheme, "var(--app-state-active-bg)", "#ffffff"),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#fefefe", dark: "#010101" },
      });
      window.QwenPaw.chat!.disposeAll("p-b");
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap.surface?.pluginId).toBe("p-a");
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-surface)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
      const after = chatExtensions.getThemeTokenSnapshot();
      expect(after.surface?.pluginId).toBe("p-a");
      expect(after.fill).toBeUndefined();
    },
  );

  it("rejects a cycle hidden behind a CSS comment in a legacy var() reference", () => {
    setPluginSdkDeclaration("p-a", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    setPluginSdkDeclaration("p-b", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-a", {
      accent: {
        light: "var(/* note */ --app-fill)",
        dark: "var(/* note */ --app-fill)",
      },
    });
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        fill: {
          light: "var(--app-accent)",
          dark: "var(--app-accent)",
        },
      }),
    ).toThrow(/circular var\(\) reference/);
  });

  it("keeps accepting a legacy chain through an internal alias within old roles", () => {
    setPluginSdkDeclaration("legacy-alias", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("legacy-alias", {
      accent: {
        light: "var(--app-state-selected-bg)",
        dark: "var(--app-state-selected-bg)",
      },
    });
    expect(chatExtensions.getThemeTokenSnapshot().accent?.value.light).toBe(
      "var(--app-state-selected-bg)",
    );
    d.dispose();
  });

  it("allows an old-role-only reference chain without a G2 role", () => {
    setPluginSdkDeclaration("legacy-chain", {
      version: "1.2.0",
      capabilities: ["themeTokens"],
    });
    const d = window.QwenPaw.chat!.theme.overrideTokens("legacy-chain", {
      accent: {
        light: "var(--app-accent-text)",
        dark: "var(--app-accent-text)",
      },
    });
    expect(chatExtensions.getThemeTokenSnapshot().accent?.value.light).toBe(
      "var(--app-accent-text)",
    );
    d.dispose();
  });

  it.each(["VAR(--app-focus-ring)", "VaR(--app-focus-ring, #fff)"])(
    "finds a mixed-case var() function name in a cycle (%s)",
    (reference) => {
      for (const plugin of ["p-a", "p-b"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.2.0",
          capabilities: ["themeTokens"],
        });
      }
      setPluginSdkDeclaration("p-c", {
        version: "1.3.0",
        capabilities: ["themeShapeTokens"],
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        surface: { light: reference, dark: reference },
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        surface: { light: "#2563eb", dark: "#93c5fd" },
      });
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          "focus-ring": {
            light: "var(--app-surface)",
            dark: "var(--app-surface)",
          },
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  function schemePair(
    scheme: "light" | "dark",
    reference: string,
    literal: string,
  ): { light: string; dark: string } {
    return scheme === "light"
      ? { light: reference, dark: literal }
      : { light: literal, dark: reference };
  }

  function snapshotHasReferenceCycle(
    snapshot: ReturnType<typeof chatExtensions.getThemeTokenSnapshot>,
    scheme: "light" | "dark",
  ): boolean {
    const edges = new Map<string, string[]>();
    for (const [token, targets] of Object.entries(
      BUILTIN_THEME_TOKEN_REFERENCES,
    )) {
      edges.set(token, [...targets]);
    }
    for (const [token, entry] of Object.entries(snapshot)) {
      const value = entry?.value?.[scheme];
      if (typeof value !== "string") continue;
      edges.set(token, findThemeTokenReferences(value));
    }
    const visiting = new Set<string>();
    const visited = new Set<string>();
    const visit = (token: string): boolean => {
      if (visited.has(token)) return false;
      if (visiting.has(token)) return true;
      visiting.add(token);
      for (const target of edges.get(token) ?? []) {
        if (edges.has(target) && visit(target)) return true;
      }
      visiting.delete(token);
      visited.add(token);
      return false;
    };
    return [...edges.keys()].some(visit);
  }

  it.each(["light", "dark"] as const)(
    "stays acyclic after the stacked override is disposed via Disposable (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        "focus-ring": schemePair(scheme, "var(--app-fill)", "#2563eb"),
      });
      const top = window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        "focus-ring": { light: "#000000", dark: "#ffffff" },
      });
      top.dispose();
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap["focus-ring"]?.pluginId).toBe("p-a");
      expect(snapshotHasReferenceCycle(snap, scheme)).toBe(false);
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-focus-ring)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it.each(["light", "dark"] as const)(
    "stays acyclic after disposeAll() removes the stacked override (%s)",
    (scheme) => {
      for (const plugin of ["p-a", "p-b", "p-c"]) {
        setPluginSdkDeclaration(plugin, {
          version: "1.3.0",
          capabilities: ["themeShapeTokens"],
        });
      }
      window.QwenPaw.chat!.theme.overrideTokens("p-a", {
        "focus-ring": schemePair(scheme, "var(--app-fill)", "#2563eb"),
      });
      window.QwenPaw.chat!.theme.overrideTokens("p-b", {
        "focus-ring": { light: "#000000", dark: "#ffffff" },
      });
      window.QwenPaw.chat!.disposeAll("p-b");
      const snap = chatExtensions.getThemeTokenSnapshot();
      expect(snap["focus-ring"]?.pluginId).toBe("p-a");
      expect(snapshotHasReferenceCycle(snap, scheme)).toBe(false);
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("p-c", {
          fill: schemePair(scheme, "var(--app-focus-ring)", "#000000"),
        }),
      ).toThrow(/circular var\(\) reference/);
    },
  );

  it("disposeAll(pluginId) clears theme tokens too", () => {
    setPluginSdkDeclaration("p-shape", {
      version: "1.3.0",
      capabilities: ["themeShapeTokens"],
    });
    window.QwenPaw.chat!.theme.overrideTokens("p-shape", {
      bg: { light: "#fff", dark: "#000" },
      radius: { light: "8px", dark: "12px" },
    });
    window.QwenPaw.chat!.disposeAll("p-shape");
    const snap = chatExtensions.getThemeTokenSnapshot();
    expect(snap.bg).toBeUndefined();
    expect(snap.radius).toBeUndefined();
  });

  it("sender.set(partial) writes placeholder and disclaimer", () => {
    window.QwenPaw.chat!.sender.set("p1", {
      placeholder: "Ask anything",
      disclaimer: "Beta",
    });
    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["sender.placeholder"]?.value).toBe("Ask anything");
    expect(snap["sender.disclaimer"]?.value).toBe("Beta");
  });

  it("sender.addPrefix appends to sender.prefix list", () => {
    window.QwenPaw.chat!.sender.addPrefix("p1", "<icon>");
    const list = chatExtensions.getListSnapshot()["sender.prefix"];
    expect(list).toHaveLength(1);
    expect(list[0].pluginId).toBe("p1");
  });
});

describe("window.QwenPaw.chat.rightHeader / actions", () => {
  it("rightHeader.add appends, never replaces", () => {
    window.QwenPaw.chat!.rightHeader.add("p1", "btn1", { order: 200 });
    window.QwenPaw.chat!.rightHeader.add("p2", "btn2", { order: 300 });
    const list = chatExtensions.getListSnapshot()["header.rightHeader"];
    expect(list.map((e) => e.pluginId)).toEqual(["p1", "p2"]);
  });

  it("actions.add and requestActions.add are separate lists", () => {
    window.QwenPaw.chat!.actions.add("p1", { id: "a1", onClick: () => {} });
    window.QwenPaw.chat!.requestActions.add("p1", {
      id: "r1",
      onClick: () => {},
    });
    const snap = chatExtensions.getListSnapshot();
    expect(snap.actions.map((e) => e.item.id)).toEqual(["a1"]);
    expect(snap.requestActions.map((e) => e.item.id)).toEqual(["r1"]);
  });
});

describe("window.QwenPaw.chat.requestPayload", () => {
  it("add writes a request payload transform list entry", () => {
    const transform = ({ payload }: { payload: Record<string, unknown> }) => ({
      ...payload,
      request_context: { source: "test" },
    });

    window.QwenPaw.chat!.requestPayload.add("p1", transform, {
      id: "p1.payload",
      order: 25,
    });

    const list = chatExtensions.getListSnapshot()["request.payloadTransforms"];
    expect(list).toHaveLength(1);
    expect(list[0].pluginId).toBe("p1");
    expect(list[0].item.id).toBe("p1.payload");
    expect(list[0].item.order).toBe(25);
    expect(list[0].item.transform).toBe(transform);
  });
});

describe("window.QwenPaw.host.* hooks attached", () => {
  it("attaches the four hooks + fetch + imperative getters", () => {
    expect(typeof window.QwenPaw.host.useTheme).toBe("function");
    expect(typeof window.QwenPaw.host.useLocale).toBe("function");
    expect(typeof window.QwenPaw.host.useSelectedAgent).toBe("function");
    expect(typeof window.QwenPaw.host.useCurrentSession).toBe("function");
    expect(typeof window.QwenPaw.host.getSelectedAgentId).toBe("function");
    expect(typeof window.QwenPaw.host.getCurrentSessionId).toBe("function");
    expect(typeof window.QwenPaw.host.fetch).toBe("function");
  });
});

describe("window.QwenPaw.audit", () => {
  it("overrides() returns the audit ring buffer", () => {
    window.QwenPaw.chat!.welcome.set("p1", { greeting: "Hi" });
    const records = window.QwenPaw.audit!.overrides();
    expect(records.length).toBeGreaterThan(0);
    expect(records.some((r) => r.field === "welcome.greeting")).toBe(true);
  });
});

describe("window.QwenPaw.chat.request / response", () => {
  it("request.render writes a request.render scalar", () => {
    const fn = ({ fallback }: { fallback: () => React.ReactElement }) =>
      fallback();
    window.QwenPaw.chat!.request.render("p1", fn);
    expect(chatExtensions.getScalarSnapshot()["request.render"]?.value).toBe(
      fn,
    );
  });

  it("response.render writes a response.render scalar", () => {
    const fn = ({ fallback }: { fallback: () => React.ReactElement }) =>
      fallback();
    window.QwenPaw.chat!.response.render("p1", fn);
    expect(chatExtensions.getScalarSnapshot()["response.render"]?.value).toBe(
      fn,
    );
  });

  it("response.set writes the assistant identity through welcome avatar/nick", () => {
    window.QwenPaw.chat!.response.set("p1", {
      avatar: "/bot.png",
      nick: "My Bot",
    });

    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["welcome.avatar"]?.value).toBe("/bot.png");
    expect(snap["welcome.nick"]?.value).toBe("My Bot");
  });

  it("request.prepend / append append to their respective lists", () => {
    const r1 = () => null;
    const r2 = () => null;
    window.QwenPaw.chat!.request.prepend("p1", r1, { id: "p1.pre" });
    window.QwenPaw.chat!.request.append("p1", r2, { id: "p1.post" });

    const snap = chatExtensions.getListSnapshot();
    expect(snap["request.prepend"].map((e) => e.item.id)).toEqual(["p1.pre"]);
    expect(snap["request.append"].map((e) => e.item.id)).toEqual(["p1.post"]);
  });

  it("response.prepend / append from multiple plugins coexist", () => {
    window.QwenPaw.chat!.response.prepend("p1", () => null, { id: "a" });
    window.QwenPaw.chat!.response.prepend("p2", () => null, { id: "b" });
    const prepended = chatExtensions.getListSnapshot()["response.prepend"];
    expect(prepended.map((e) => e.pluginId)).toEqual(["p1", "p2"]);
  });

  it("returned Disposables actually clean up the slots", () => {
    const d = window.QwenPaw.chat!.request.prepend("p1", () => null, {
      id: "x",
    });
    expect(chatExtensions.getListSnapshot()["request.prepend"]).toHaveLength(1);
    d.dispose();
    expect(chatExtensions.getListSnapshot()["request.prepend"]).toHaveLength(0);
  });
});

describe("window.QwenPaw.chat.approval", () => {
  it("registers and disposes a renderer by source type", () => {
    const RenderFC = () => null;
    const disposable = window.QwenPaw.chat!.approval.render(
      "p1",
      "plugin_approval",
      RenderFC,
    );

    expect(
      chatExtensions.getListSnapshot()["approval.renderers"][0].item,
    ).toMatchObject({ sourceType: "plugin_approval", render: RenderFC });

    disposable.dispose();
    expect(chatExtensions.getListSnapshot()["approval.renderers"]).toHaveLength(
      0,
    );
  });
});

describe("disposeAll", () => {
  it("clears every registration from the named plugin", () => {
    window.QwenPaw.chat!.welcome.set("p1", { greeting: "Hi", avatar: "/x" });
    window.QwenPaw.chat!.actions.add("p1", {
      id: "p1.a",
      onClick: () => {},
    });
    window.QwenPaw.chat!.actions.add("p2", {
      id: "p2.a",
      onClick: () => {},
    });

    window.QwenPaw.chat!.disposeAll("p1");

    const snap = chatExtensions.getScalarSnapshot();
    expect(snap["welcome.greeting"]).toBeUndefined();
    expect(snap["welcome.avatar"]).toBeUndefined();
    expect(
      chatExtensions.getListSnapshot().actions.map((e) => e.item.id),
    ).toEqual(["p2.a"]);
  });
});
