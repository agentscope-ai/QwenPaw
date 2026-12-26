import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ReactNode, ComponentType } from "react";
import { ConversationPageBoundary } from "../conversation-host/ConversationPageBoundary";
import TerminalDock from "./TerminalDock";
// Keep module transformation outside the DOM retry assertions.
import "./TerminalDockContent";

const mocks = vi.hoisted(() => ({
  list: vi.fn(async () => [{ id: "one", title: "shell" }]),
  create: vi.fn(),
  close: vi.fn(),
}));

vi.mock("./terminalApi", () => ({ terminalApi: () => mocks }));
vi.mock("antd", () => ({
  Dropdown: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("./TerminalView", () => ({ default: () => <div>Connected</div> }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("react-resizable-panels", () => ({
  Group: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  Panel: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  Separator: () => null,
  usePanelRef: () => ({ current: null }),
}));

// Reject the first import of each terminal chunk, then use the actual
// recoverable lazy loader and its reset handling for the retry.
vi.mock("../../utils/lazyWithRetry", async (original) => {
  const actual = await original<typeof import("../../utils/lazyWithRetry")>();
  return {
    ...actual,
    lazyWithRetry: (load: () => Promise<{ default: ComponentType }>) => {
      let fail = true;
      return actual.lazyWithRetry(async () => {
        if (fail) {
          fail = false;
          throw new TypeError("Failed to fetch dynamically imported module");
        }
        return load();
      });
    },
  };
});

it("keeps chat and the draft mounted through dock and terminal view import failures", async () => {
  const setOpen = vi.fn();
  const view = render(
    <ConversationPageBoundary
      identity="chat"
      fallback={() => <p role="alert">Page failed</p>}
    >
      <TerminalDock
        scope={{ kind: "session", agentId: "A", sessionId: "new" }}
        open
        isDark={false}
        setOpen={setOpen}
      >
        <input aria-label="Chat input" />
      </TerminalDock>
    </ConversationPageBoundary>,
  );
  try {
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "keep me" } });
    const checkDraft = () => {
      expect(screen.getByRole("textbox")).toBe(input);
      expect(input).toHaveValue("keep me");
    };
    const firstError = await screen.findByRole("alert");
    expect(firstError).toHaveTextContent("terminal.loadFailed");
    checkDraft();
    fireEvent.click(screen.getByRole("button", { name: "terminal.hide" }));
    expect(setOpen).toHaveBeenCalledWith(false);
    expect(mocks.list).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
    const tab = await screen.findByRole("tab");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "terminal.loadFailed",
    );
    checkDraft();
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
    await screen.findByText("Connected");
    expect(screen.getByRole("tab")).toBe(tab);
    checkDraft();
    expect(mocks.list).toHaveBeenCalledOnce();
    expect(mocks.create).not.toHaveBeenCalled();
    expect(mocks.close).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});
