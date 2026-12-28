import { useRef, useState } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SETTINGS_SEARCH_TABS } from "@/pages/SettingsCenter/settingsSearch";
import { useSettingsSearchTarget } from "@/pages/SettingsCenter/useSettingsSearchTarget";
import { RuntimeWorkbench } from "./RuntimeWorkbench";
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@agentscope-ai/design", async () => ({
  Tabs: (await import("antd")).Tabs,
}));
const items = [
  {
    key: "reactAgent",
    children: <input aria-label="workspace draft" defaultValue="original" />,
  },
  {
    key: "llmRetry",
    children: <input aria-label="retry draft" defaultValue="3" />,
  },
  {
    key: "lightContext",
    children: <input aria-label="context draft" defaultValue="0.8" />,
  },
];
function Harness({
  save = async () => true,
  initial = null,
  searchTarget = null,
}: {
  save?: () => Promise<boolean>;
  initial?: string | null;
  searchTarget?: { page: string; label: string; tab?: string } | null;
}) {
  const root = useRef<HTMLDivElement>(null);
  const [key, setKey] = useState(initial);
  useSettingsSearchTarget(root, searchTarget, "agent-config");
  return (
    <div ref={root}>
      <RuntimeWorkbench
        items={items}
        initialKey={key}
        onSectionChange={setKey}
        onNavigate={save}
      />
    </div>
  );
}
describe("runtime navigation", () => {
  afterEach(() => vi.restoreAllMocks());
  it("moves focus to the located editor only when the field is highlighted", async () => {
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
      {},
    ] as unknown as DOMRectList);
    render(<Harness />);
    const field = screen.getByLabelText("workspace draft");
    const row = field.parentElement!;
    const tab = screen.getByRole("tab", { name: "runtimeDesign.workspace" });
    act(() => tab.focus());
    row.setAttribute("data-search-highlight", "true");
    await waitFor(() => expect(field).toHaveFocus());
    act(() => tab.focus());
    row.removeAttribute("data-search-highlight");
    await Promise.resolve();
    expect(tab).toHaveFocus();
  });
  it.each(["search", "next"])(
    "respects focus after compact advanced search returns to %s",
    async (destination) => {
      vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
        {},
      ] as unknown as DOMRectList);
      render(
        <>
          <input role="combobox" aria-label="Search" />
          <button>Next</button>
          <Harness />
        </>,
      );
      const source = screen.getByRole("combobox", { name: "Search" });
      const next = screen.getByRole("button", { name: "Next" });
      const field = screen.getByLabelText("workspace draft");
      const row = field.parentElement!;
      row.dataset.runtimeAdvanced = "";
      await act(async () => {
        source.focus();
        // Pointer selection schedules the Select's refocus before the highlight.
        setTimeout(() => (destination === "search" ? source : next).focus(), 0);
        row.dataset.searchHighlight = "true";
        await Promise.resolve();
        await new Promise<void>((resolve) => setTimeout(resolve, 0));
      });
      expect(destination === "search" ? field : next).toHaveFocus();
    },
  );
  it("does not steal focus moved before the first highlight", async () => {
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
      {},
    ] as unknown as DOMRectList);
    const origin = { current: null as Element | null };
    render(
      <>
        <input aria-label="Search" />
        <button>Next</button>
        <RuntimeWorkbench
          searchOrigin={origin}
          items={items}
          onNavigate={async () => true}
          onSectionChange={vi.fn()}
        />
      </>,
    );
    const next = screen.getByText("Next");
    origin.current = screen.getByLabelText("Search");
    act(() => {
      (origin.current as HTMLElement).focus();
      next.focus();
    });
    screen.getByLabelText(
      "workspace draft",
    ).parentElement!.dataset.searchHighlight = "true";
    await Promise.resolve();
    expect(next).toHaveFocus();
  });
  it("focuses only the primary action, without activating it or a reset", async () => {
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
      {},
    ] as unknown as DOMRectList);
    const activate = vi.fn();
    render(
      <RuntimeWorkbench
        items={[
          {
            key: "reactAgent",
            children: (
              <div data-setting-block="">
                <button onClick={activate}>Retry</button>
                <button data-runtime-primary="" onClick={activate}>
                  Manage
                </button>
                <button onClick={activate}>Reset</button>
              </div>
            ),
          },
        ]}
        onNavigate={async () => true}
        onSectionChange={vi.fn()}
      />,
    );
    const control = screen.getByRole("button", { name: "Manage" });
    control.parentElement!.setAttribute("data-search-highlight", "true");
    await waitFor(() => expect(control).toHaveFocus());
    expect(activate).not.toHaveBeenCalled();
  });
  it.each(["ready", "moved", "stale"])(
    "hands off a late directory action only for the current result (%s)",
    async (mode) => {
      vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
        {},
      ] as unknown as DOMRectList);
      const ui = (ready: boolean) => (
        <>
          <button>Next</button>
          <RuntimeWorkbench
            items={[
              {
                key: "reactAgent",
                children: (
                  <div data-setting-block="" data-testid="directory">
                    {ready ? (
                      <button data-runtime-primary="">Manage</button>
                    ) : (
                      <span aria-busy="true">Loading</span>
                    )}
                  </div>
                ),
              },
            ]}
            onNavigate={async () => true}
            onSectionChange={vi.fn()}
          />
        </>
      );
      const { rerender } = render(ui(false));
      const row = screen.getByTestId("directory");
      row.dataset.searchHighlight = "true";
      await Promise.resolve();
      const next = screen.getByText("Next");
      if (mode === "moved") act(() => next.focus());
      if (mode === "stale") delete row.dataset.searchHighlight;
      rerender(ui(true));
      await Promise.resolve();
      const manage = screen.getByText("Manage");
      if (mode === "ready") await waitFor(() => expect(manage).toHaveFocus());
      else expect(manage).not.toHaveFocus();
      if (mode === "moved") expect(next).toHaveFocus();
    },
  );
  it("preserves drafts when switching sections", async () => {
    render(<Harness />);
    expect(screen.getByLabelText("workspace draft")).toBeVisible();
    fireEvent.change(screen.getByLabelText("workspace draft"), {
      target: { value: "draft" },
    });
    fireEvent.click(
      screen.getByRole("tab", { name: "runtimeDesign.recovery" }),
    );
    await screen.findByLabelText("retry draft");
    await waitFor(() =>
      expect(screen.getByLabelText("workspace draft")).not.toBeVisible(),
    );
    fireEvent.click(
      screen.getByRole("tab", { name: "runtimeDesign.workspace" }),
    );
    await waitFor(() =>
      expect(screen.getByLabelText("workspace draft")).toBeVisible(),
    );
    expect(
      (screen.getByLabelText("workspace draft") as HTMLInputElement).value,
    ).toBe("draft");
  });
  it("does not leave an editor when saving fails", async () => {
    const save = vi.fn().mockResolvedValue(false);
    render(<Harness initial="reactAgent" save={save} />);
    fireEvent.click(
      screen.getByRole("tab", { name: "runtimeDesign.recovery" }),
    );
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(screen.getByLabelText("workspace draft")).toBeVisible();
    expect(
      screen.getByRole("tab", { name: "runtimeDesign.workspace" }),
    ).toHaveAttribute("aria-selected", "true");
  });
  it("opens a settings-search deep link directly", () => {
    render(<Harness initial="llmRetry" />);
    expect(screen.getByLabelText("retry draft")).toBeTruthy();
    expect(screen.queryByLabelText("workspace draft")).toBeNull();
  });
  it.each([
    "agentConfig.contextManagementTitle",
    "agentConfig.contextCompactTitle",
    "agentConfig.toolResultCompactTitle",
  ])("opens context settings from the %s search result", async (label) => {
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
      {},
    ] as unknown as DOMRectList);
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      value: vi.fn(),
    });
    render(
      <Harness
        initial="reactAgent"
        searchTarget={{
          page: "agent-config",
          label,
          tab: SETTINGS_SEARCH_TABS[label],
        }}
      />,
    );
    await waitFor(() =>
      expect(
        screen.getByRole("tab", { name: "runtimeDesign.context" }),
      ).toHaveAttribute("aria-selected", "true"),
    );
    expect(screen.getByLabelText("context draft")).toBeVisible();
    expect(screen.getByLabelText("workspace draft")).not.toBeVisible();
  });
});
