import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import LoginConnections from "./LoginConnections";

afterEach(() => vi.restoreAllMocks());

function reducedMotionPreference(initial: boolean) {
  let matches = initial;
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const original = window.matchMedia;
  const preference = {
    get matches() {
      return matches;
    },
    media: "(prefers-reduced-motion: reduce)",
    onchange: null,
    addEventListener: (_event: string, callback: EventListener) => {
      listeners.add(
        callback as unknown as (event: MediaQueryListEvent) => void,
      );
    },
    removeEventListener: (_event: string, callback: EventListener) => {
      listeners.delete(
        callback as unknown as (event: MediaQueryListEvent) => void,
      );
    },
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(() => true),
  } as MediaQueryList;
  vi.spyOn(window, "matchMedia").mockImplementation((query) =>
    query === preference.media ? preference : original(query),
  );
  return (value: boolean) => {
    matches = value;
    act(() => {
      listeners.forEach((listener) =>
        listener({ matches, media: preference.media } as MediaQueryListEvent),
      );
    });
  };
}

it("exposes selectable capability explanations without an automatic carousel", () => {
  render(<LoginConnections />);
  const knowledge = screen.getByRole("button", { name: "知识沉淀" });
  const access = screen.getByRole("button", { name: "权限可控" });
  expect(knowledge).toHaveAttribute("aria-pressed", "true");
  expect(access).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(access);
  expect(access).toHaveAttribute("aria-pressed", "true");
  expect(knowledge).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText("让连接建立在清晰的边界之上")).toBeVisible();
});

it("lets visitors pause and resume decoration without changing the selected capability", () => {
  reducedMotionPreference(false);
  render(<LoginConnections />);
  fireEvent.click(screen.getByRole("button", { name: "智能协作" }));
  const pause = screen.getByRole("button", { name: "暂停动效" });
  expect(pause).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(pause);
  const resume = screen.getByRole("button", { name: "开启动效" });
  expect(resume).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "智能协作" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  fireEvent.click(resume);
  expect(screen.getByRole("button", { name: "暂停动效" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
});

it("respects reduced motion on entry while capability explanations remain usable", () => {
  reducedMotionPreference(true);
  render(<LoginConnections />);
  const motion = screen.getByRole("button", { name: "已减少动态效果" });
  expect(motion).toBeDisabled();
  expect(motion).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(screen.getByRole("button", { name: "权限可控" }));
  expect(screen.getByText("让连接建立在清晰的边界之上")).toBeVisible();
});

it("responds to system motion changes without discarding an explicit pause", () => {
  const setReducedMotion = reducedMotionPreference(false);
  render(<LoginConnections />);
  fireEvent.click(screen.getByRole("button", { name: "暂停动效" }));
  setReducedMotion(true);
  expect(screen.getByRole("button", { name: "已减少动态效果" })).toBeDisabled();
  setReducedMotion(false);
  const resume = screen.getByRole("button", { name: "开启动效" });
  expect(resume).toBeEnabled();
  expect(resume).toHaveAttribute("aria-pressed", "true");
});

it("pauses a background tab before React commits and preserves a visitor's pause on return", () => {
  reducedMotionPreference(false);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const { container } = render(<LoginConnections />);
  const decoration = container.firstElementChild;
  expect(decoration).toHaveAttribute("data-motion-paused", "false");

  const changeVisibility = (isHidden: boolean, paused: boolean) => {
    act(() => {
      hidden.mockReturnValue(isHidden);
      document.dispatchEvent(new Event("visibilitychange"));
      // Assert before act flushes React work: hidden-tab throttling cannot delay the pause.
      expect(decoration).toHaveAttribute("data-motion-paused", String(paused));
    });
  };

  changeVisibility(true, true);
  changeVisibility(false, false);
  fireEvent.click(screen.getByRole("button", { name: "暂停动效" }));
  changeVisibility(true, true);
  changeVisibility(false, true);
  expect(screen.getByRole("button", { name: "开启动效" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});
