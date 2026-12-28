import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  CHAT_WIDE_MODE_CHANGE_EVENT,
  getChatWideModePreference,
  getChatWidth,
  setChatWidth,
  setChatWideModePreference,
} from "./chatLayoutPreference";

describe("chatLayoutPreference", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.removeItem("qwenpaw_chat_width");
    localStorage.removeItem("qwenpaw_chat_wide_mode");
  });

  it("migrates the old unlimited width and distinguishes wide from full", () => {
    localStorage.setItem("qwenpaw_chat_wide_mode", "true");
    expect(getChatWidth()).toBe("full");
    setChatWidth("wide");
    expect(getChatWidth()).toBe("wide");
    expect(getChatWideModePreference()).toBe(true);
    setChatWidth("full");
    expect(getChatWidth()).toBe("full");
    expect(localStorage.getItem("qwenpaw_chat_width")).toBe("full");
    setChatWidth("standard");
    expect(getChatWidth()).toBe("standard");
    expect(localStorage.getItem("qwenpaw_chat_width")).toBe("standard");
  });

  it.each([
    ["standard", "true", false],
    ["wide", "false", true],
    ["full", "false", true],
  ] as const)(
    "prefers explicit %s to the legacy flag",
    (width, legacy, wide) => {
      localStorage.setItem("qwenpaw_chat_width", width);
      localStorage.setItem("qwenpaw_chat_wide_mode", legacy);

      expect(getChatWidth()).toBe(width);
      expect(getChatWideModePreference()).toBe(wide);
    },
  );

  it("ignores an invalid three-way preference and falls back to the legacy flag", () => {
    localStorage.setItem("qwenpaw_chat_width", "invalid");
    localStorage.setItem("qwenpaw_chat_wide_mode", "true");

    expect(getChatWidth()).toBe("full");
  });

  it("defaults to normal width", () => {
    expect(getChatWideModePreference()).toBe(false);
  });

  it("persists and clears wide mode", () => {
    setChatWideModePreference(true);
    expect(getChatWideModePreference()).toBe(true);

    setChatWideModePreference(false);
    expect(getChatWideModePreference()).toBe(false);
    expect(localStorage.getItem("qwenpaw_chat_wide_mode")).toBeNull();
  });

  it("notifies the mounted chat when the preference changes", () => {
    const listener = vi.fn();
    window.addEventListener(CHAT_WIDE_MODE_CHANGE_EVENT, listener);

    setChatWideModePreference(true);

    expect(listener).toHaveBeenCalledOnce();
    window.removeEventListener(CHAT_WIDE_MODE_CHANGE_EVENT, listener);
  });

  it("does not throw when storage is unavailable", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("denied");
    });

    expect(() => setChatWideModePreference(true)).not.toThrow();
  });
});
