/**
 * install.test.ts — validates the public window.QwenPaw.chat API surface.
 *
 * Focuses on the sugar/wiring layer in install.ts; the underlying registry
 * mechanics (LIFO, audit, disposeAll) are covered by chatExtensions.test.ts.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { ToolDetailContext } from "../../components/Chat/ToolCards/shared/ToolDetailContext";
import { forApp } from "../pawapp-sdk";
import { createUiNamespace } from "../pawapp-sdk/ui";
import { installHostSdk } from "./install";
import { installHostExternals, pluginSystem } from "../hostExternals";
import { chatExtensions } from "../registry/chatExtensions";
import { auditStore } from "../registry/audit";
import type { ThemeTokenOverrides } from "../registry/types";
import { EXTENDED_THEME_TOKENS } from "../registry/slotKeys";
import {
  clearPluginSdkDeclarations,
  setPluginSdkDeclaration,
} from "../registry/pluginSdk";

// Installing the public host on a next-only route must not evaluate the legacy SDK.
vi.mock("@agentscope-ai/chat", () => {
  throw new Error("Unexpected legacy SDK import");
});
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereSessionsContext",
  () => {
    throw new Error("Unexpected legacy session context import");
  },
);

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

  it("disposeAll(pluginId) clears theme tokens too", () => {
    window.QwenPaw.chat!.theme.overrideTokens("p1", {
      bg: { light: "#fff", dark: "#000" },
    });
    window.QwenPaw.chat!.disposeAll("p1");
    expect(chatExtensions.getThemeTokenSnapshot().bg).toBeUndefined();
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

  it("sender.addTrigger shares registry disposal and plugin removal", () => {
    const trigger = {
      id: "files",
      trigger: "#",
      position: "word" as const,
      search: vi.fn().mockResolvedValue([]),
    };
    const first = window.QwenPaw.chat!.sender.addTrigger("p1", trigger);
    window.QwenPaw.chat!.sender.addTrigger("p2", trigger);
    const entries = chatExtensions.getListSnapshot()["sender.triggers"];
    expect(entries.map((entry) => entry.pluginId)).toEqual(["p1", "p2"]);
    first.dispose();
    first.dispose();
    expect(chatExtensions.getListSnapshot()["sender.triggers"]).toHaveLength(1);
    chatExtensions.disposeAll("p2");
    expect(chatExtensions.getListSnapshot()["sender.triggers"]).toHaveLength(0);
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
    const hidden = window.QwenPaw.chat!.actions.override(
      "hide",
      { builtin: "copy" },
      null,
    );
    const replaced = window.QwenPaw.chat!.requestActions.override(
      "replace",
      { pluginId: "p1", id: "ra1" },
      { id: "replacement", onClick: () => {} },
    );
    const overrides = chatExtensions.getListSnapshot()["action.overrides"];
    expect(overrides.map((entry) => entry.item.kind)).toEqual([
      "response",
      "request",
    ]);
    hidden.dispose();
    hidden.dispose();
    expect(chatExtensions.getListSnapshot()["action.overrides"]).toHaveLength(
      1,
    );
    chatExtensions.disposeAll("replace");
    expect(chatExtensions.getListSnapshot()["action.overrides"]).toEqual([]);
    replaced.dispose();
    expect(chatExtensions.getListSnapshot().actions).toEqual(snap.actions);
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

it("forwards an optional snapshot renderer through host and PawApp without changing the interactive winner", () => {
  const render = () => null;
  const renderSnapshot = () => null;
  const registration = window.QwenPaw.chat!.toolRender(
    "host-tool",
    "lookup",
    render,
    { renderSnapshot },
  );
  const app = createUiNamespace("test-app");
  const override = app.chat.toolRender("lookup", render, { renderSnapshot });
  try {
    const entries = chatExtensions.getListSnapshot().customToolRender;
    expect(entries.map((e) => e.pluginId)).toEqual(["host-tool", "test-app"]);
    expect(entries.map((e) => e.item.renderSnapshot)).toEqual([
      renderSnapshot,
      renderSnapshot,
    ]);
    expect(pluginSystem.getToolRenderConfig().lookup).toBe(render);
    override.dispose();
    expect(chatExtensions.getListSnapshot().customToolRender).toHaveLength(1);
  } finally {
    override.dispose();
    registration.dispose();
  }
});

it("keeps tool renderer disposal consistent across registry and existing plugin readers", () => {
  const legacy = () => null;
  const first = () => null;
  const second = () => null;
  const overlay = () => null;
  const tool = "lifecycle-tool";
  pluginSystem.addToolRenderers("lifecycle-legacy", { [tool]: legacy });
  pluginSystem.addRoutes("lifecycle-legacy", [
    {
      path: "/plugin/lifecycle",
      component: legacy,
      label: "Lifecycle",
    },
  ]);
  const changed = vi.fn();
  const unsubscribe = pluginSystem.subscribe(changed);
  try {
    const a = window.QwenPaw.chat!.toolRender("lifecycle-a", tool, first);
    const b = window.QwenPaw.chat!.toolRender("lifecycle-a", tool, second);
    const c = window.QwenPaw.chat!.toolRender("lifecycle-b", tool, overlay);
    expect(pluginSystem.getToolRenderConfig()[tool]).toBe(overlay);
    a.dispose();
    expect(pluginSystem.getToolRenderConfig()[tool]).toBe(overlay);
    c.dispose();
    expect(pluginSystem.getToolRenderConfig()[tool]).toBe(second);
    expect(changed).toHaveBeenCalledTimes(5);
    window.QwenPaw.chat!.disposeAll("lifecycle-a");
    expect(pluginSystem.getToolRenderConfig()[tool]).toBe(legacy);
    b.dispose();
    expect(pluginSystem.getToolRenderConfig()[tool]).toBe(legacy);
    expect(
      pluginSystem
        .getRoutes()
        .some((route) => route.path === "/plugin/lifecycle"),
    ).toBe(true);
    changed.mockClear();
    window.QwenPaw.chat!.welcome.set("lifecycle-a", {
      greeting: "unrelated",
    }).dispose();
    expect(changed).not.toHaveBeenCalled();
    unsubscribe();
    changed.mockClear();
    window.QwenPaw.chat!.toolRender("lifecycle-a", tool, first).dispose();
    expect(changed).not.toHaveBeenCalled();
  } finally {
    unsubscribe();
    chatExtensions.disposeAll("lifecycle-a");
    chatExtensions.disposeAll("lifecycle-b");
    pluginSystem.removePlugin("lifecycle-a");
    pluginSystem.removePlugin("lifecycle-b");
    pluginSystem.removePlugin("lifecycle-legacy");
  }
});

it("sender.renderControl exposes reversible presentation registrations", () => {
  const sender = window.QwenPaw.chat!.sender;
  const base = sender.renderControl("base", "send", () => null);
  const top = sender.renderControl("top", "send", null);
  sender.renderControl("top", "model", () => null);
  const entries = chatExtensions.getListSnapshot()["sender.controls"];
  expect(entries.map((entry) => entry.item.target)).toEqual([
    "send",
    "send",
    "model",
  ]);
  top.dispose();
  top.dispose();
  expect(chatExtensions.getListSnapshot()["sender.controls"]).toHaveLength(2);
  chatExtensions.disposeAll("top");
  expect(chatExtensions.getListSnapshot()["sender.controls"]).toHaveLength(1);
  base.dispose();
  expect(chatExtensions.getListSnapshot()["sender.controls"]).toEqual([]);
});

it("keeps PawApp controls, triggers and message overrides scoped to their registering app", () => {
  const base = forApp("base-app").ui.chat;
  const overlay = forApp("overlay-app").ui.chat;
  const trigger = {
    id: "files",
    trigger: "#",
    position: "word" as const,
    search: vi.fn().mockResolvedValue([]),
  };
  const render = () => null;
  const replacement = { id: "summarize", onClick: vi.fn() };
  const snapshot = () => chatExtensions.getListSnapshot();
  try {
    base.sender.renderControl("send", render);
    base.sender.addTrigger(trigger);
    base.actions.override({ builtin: "copy" }, null);
    const hidden = overlay.sender.renderControl("send", null);
    overlay.sender.addTrigger(trigger);
    overlay.requestActions.override({ builtin: "copy" }, replacement);
    expect(
      snapshot()["sender.controls"].map(({ pluginId, item }) => [
        pluginId,
        item.target,
        item.render,
      ]),
    ).toEqual([
      ["base-app", "send", render],
      ["overlay-app", "send", null],
    ]);
    expect(
      snapshot()["sender.triggers"].map(({ pluginId }) => pluginId),
    ).toEqual(["base-app", "overlay-app"]);
    expect(
      snapshot()["action.overrides"].map(({ pluginId, item }) => [
        pluginId,
        item.kind,
        item.target,
        item.replacement,
      ]),
    ).toEqual([
      ["base-app", "response", { builtin: "copy" }, null],
      ["overlay-app", "request", { builtin: "copy" }, replacement],
    ]);
    hidden.dispose();
    hidden.dispose();
    expect(
      snapshot()["sender.controls"].map(({ item }) => item.render),
    ).toEqual([render]);
    overlay.disposeAll();
    for (const field of [
      "sender.triggers",
      "sender.controls",
      "action.overrides",
    ] as const) {
      expect(snapshot()[field].map(({ pluginId }) => pluginId)).toEqual([
        "base-app",
      ]);
    }
  } finally {
    overlay.disposeAll();
    base.disposeAll();
  }
});

it("renders a lazy built-in tool card without the legacy SDK", async () => {
  const { registerBuiltinCards } = await import(
    "../../components/Chat/ToolCards/registerBuiltinCards"
  );
  registerBuiltinCards();
  const cards = pluginSystem.getToolRenderConfig();
  expect(cards.read_file).toBeDefined();
  const call = { name: "execute_shell_command", call_id: "shell" };
  render(
    React.createElement(
      ToolDetailContext.Provider,
      { value: true },
      React.createElement(cards.execute_shell_command, {
        data: {
          type: "plugin_call_output",
          status: "completed",
          content: [
            { data: { ...call, arguments: "{}" } },
            { data: { ...call, output: "# Tool result" } },
          ],
        },
      }),
    ),
  );
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(
    await screen.findByRole("heading", { name: "Tool result" }),
  ).toBeVisible();
});
