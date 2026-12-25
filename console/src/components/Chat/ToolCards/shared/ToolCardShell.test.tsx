// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("./ToolCallSessionContext", () => ({
  useToolCallSessionId: () => (hookState.managed ? "test-session" : ""),
}));

const hookState = vi.hoisted(() => ({
  lastIsCalling: false,
  managed: false,
  toggleBanner: vi.fn(),
}));
const rawDisplayMocks = vi.hoisted(() => ({
  formatRawToolValue: vi.fn((value: unknown) => JSON.stringify(value)),
}));

vi.mock("./rawToolDisplay", () => rawDisplayMocks);

vi.mock("../../../../hooks/useToolCallControl", () => ({
  useToolCallControl: (
    _sessionId: string,
    _toolCallId: string | undefined,
    isCalling: boolean,
  ) => {
    hookState.lastIsCalling = isCalling;
    return {
      bannerVisible: false,
      offloadRemaining: 12,
      killRemaining: 30,
      defaultPolicy: "keep_foreground",
      maxInternalTimeoutSecs: null,
      elapsed: 0,
      managed: hookState.managed,
      toggleBanner: hookState.toggleBanner,
      closeBanner: vi.fn(),
      updateRemaining: vi.fn(),
    };
  },
}));

vi.mock("./ToolCallControlPopover", () => ({
  OffloadBanner: () => null,
}));

import ToolCardShell from "./ToolCardShell";
import { ToolDetailContext } from "./ToolDetailContext";
import type { ToolCallContent } from "./types";

const content: ToolCallContent = {
  type: "tool_call",
  id: "call-1",
  name: "execute_shell_command",
  params: {},
  result: "output",
  status: "done",
};

const runningContent: ToolCallContent = {
  ...content,
  params: { command: "python verbose_script.py" },
  status: "calling",
};

const streamingInputContent: ToolCallContent = {
  ...runningContent,
  inputProgress: {
    preview: '{"path":"notes.txt"}',
    truncated: false,
  },
};

describe("ToolCardShell lazy body", () => {
  beforeEach(() => {
    localStorage.removeItem("qwenpaw_tool_calls_default_expanded");
    localStorage.removeItem("qwenpaw_tool_display_mode");
    rawDisplayMocks.formatRawToolValue.mockClear();
  });

  it.each(["current", "raw-input-output"])(
    "keeps an already disclosed step readable without a nested toggle in %s mode",
    (mode) => {
      localStorage.setItem("qwenpaw_tool_display_mode", mode);
      const { container } = render(
        <ToolDetailContext.Provider value={true}>
          <ToolCardShell
            content={{ ...content, result: { stdout: "/workspace" } }}
            icon={<span />}
            title="Command"
            summaryAction={<button>Preview</button>}
          >
            <div>processed output</div>
          </ToolCardShell>
        </ToolDetailContext.Provider>,
      );
      expect(container.querySelector("details,summary")).toBeNull();
      expect(screen.queryByText("Command")).toBeNull();
      expect(screen.getByRole("button", { name: "Preview" })).toBeVisible();
      if (mode === "current") {
        expect(screen.getByText("processed output")).toBeVisible();
        expect(rawDisplayMocks.formatRawToolValue).not.toHaveBeenCalled();
      } else {
        expect(screen.getByText(/workspace/)).toBeVisible();
        expect(screen.queryByText("processed output")).toBeNull();
      }
    },
  );

  it("does not start management or show a gear in an embedded shell detail", () => {
    hookState.managed = true;
    try {
      const view = render(
        <ToolDetailContext.Provider value={true}>
          <ToolCardShell
            content={{ ...runningContent, executionStarted: true }}
            icon={<span />}
            title="Check folder"
            isStreaming
          />
        </ToolDetailContext.Provider>,
      );
      expect(screen.queryByText(/Check folder/)).toBeNull();
      expect(view.container.querySelector("details,summary")).toBeNull();
      expect(
        screen.queryByTitle("tool.control.manage"),
      ).not.toBeInTheDocument();
      expect(hookState.lastIsCalling).toBe(false);
    } finally {
      hookState.managed = false;
    }
  });

  it("opens file-facing results by default when requested", () => {
    render(
      <ToolCardShell
        content={content}
        icon={<span />}
        title="Send file"
        defaultExpanded
      >
        <div>hello.txt</div>
      </ToolCardShell>,
    );

    const details = screen.getByText("hello.txt").closest("details");
    expect(details).toHaveAttribute("open");
  });

  it("keeps ordinary tool details collapsed and unmounted", () => {
    const { container } = render(
      <ToolCardShell content={content} icon={<span />} title="Ordinary tool">
        <div>raw output</div>
      </ToolCardShell>,
    );

    expect(container.querySelector("details")).not.toHaveAttribute("open");
    expect(screen.queryByText("raw output")).not.toBeInTheDocument();
  });

  it("shows raw input and output after opening a raw-mode card", () => {
    localStorage.setItem("qwenpaw_tool_display_mode", "raw-input-output");
    const rawContent: ToolCallContent = {
      ...content,
      rawInput: '{"command":"pwd"}',
      params: { command: "pwd" },
      result: { stdout: "/workspace" },
    };

    const { container } = render(
      <ToolCardShell content={rawContent} icon={<span />} title="Ordinary tool">
        <div>processed output</div>
      </ToolCardShell>,
    );

    const details = container.querySelector("details");
    expect(details).not.toHaveAttribute("open");
    expect(screen.queryByText("Input")).not.toBeInTheDocument();

    details!.open = true;
    fireEvent(details!, new Event("toggle"));

    expect(screen.getByText("Input")).toBeInTheDocument();
    expect(screen.getByText("Output")).toBeInTheDocument();
    expect(screen.getByText(/command/)).toBeInTheDocument();
    expect(screen.getByText(/workspace/)).toBeInTheDocument();
    expect(screen.queryByText("processed output")).not.toBeInTheDocument();
  });

  it("does not format raw values until the collapsed body is mounted", () => {
    localStorage.setItem("qwenpaw_tool_display_mode", "raw-input-output");
    const rawContent: ToolCallContent = {
      ...content,
      rawInput: { command: "pwd" },
      result: { stdout: "/workspace" },
    };

    const { container, rerender } = render(
      <ToolCardShell content={rawContent} icon={<span />} title="Raw tool" />,
    );

    expect(rawDisplayMocks.formatRawToolValue).not.toHaveBeenCalled();

    const details = container.querySelector("details");
    details!.open = true;
    fireEvent(details!, new Event("toggle"));

    expect(rawDisplayMocks.formatRawToolValue).toHaveBeenCalledTimes(2);

    rawDisplayMocks.formatRawToolValue.mockClear();
    details!.open = false;
    fireEvent(details!, new Event("toggle"));
    rerender(
      <ToolCardShell
        content={{ ...rawContent, result: { stdout: "/updated" } }}
        icon={<span />}
        title="Raw tool"
      />,
    );
    expect(rawDisplayMocks.formatRawToolValue).not.toHaveBeenCalled();

    details!.open = true;
    fireEvent(details!, new Event("toggle"));
    expect(rawDisplayMocks.formatRawToolValue).toHaveBeenCalledTimes(2);
  });

  it("does not auto-open media cards in raw mode", () => {
    localStorage.setItem("qwenpaw_tool_display_mode", "raw-input-output");

    const { container } = render(
      <ToolCardShell
        content={content}
        icon={<span />}
        title="Send file"
        defaultExpanded
      >
        <div>hello.txt</div>
      </ToolCardShell>,
    );

    expect(container.querySelector("details")).not.toHaveAttribute("open");
  });

  it("does not toggle the tool when its summary action is clicked", () => {
    const { container } = render(
      <ToolCardShell
        content={content}
        icon={<span />}
        title="Read file"
        summaryAction={
          <button
            type="button"
            onClick={(event) => {
              event.preventDefault();
              event.stopPropagation();
            }}
          >
            Preview
          </button>
        }
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(container.querySelector("details")).not.toHaveAttribute("open");
  });

  it("keeps the full tool title available when the label is truncated", () => {
    const title = `Run ${"long-command-argument ".repeat(40)}`;

    const { container } = render(
      <ToolCardShell content={content} icon={<span />} title={title} />,
    );
    const label = container.querySelector(`[title]`);

    expect(label).not.toBeNull();
    expect(label).toHaveAttribute("title", title);
    expect(label).toHaveTextContent(title.trim());
  });

  it("replaces the spinner node when the tool finishes", () => {
    const { container, rerender } = render(
      <ToolCardShell
        content={runningContent}
        icon={<span data-testid="completion-icon" />}
        title="Shell"
        isStreaming
      />,
    );
    const spinner = container.querySelector('[class*="toolCallSpinner"]');

    expect(spinner).not.toBeNull();

    rerender(
      <ToolCardShell
        content={content}
        icon={<span data-testid="completion-icon" />}
        title="Shell"
      />,
    );

    const completionIcon = screen.getByTestId("completion-icon");
    expect(spinner).not.toBeInTheDocument();
    expect(completionIcon.parentElement).not.toBe(spinner);
  });

  it("mounts the body only after the first expansion", () => {
    const { container } = render(
      <ToolCardShell content={content} icon={<span />} title="Shell">
        <div>Expensive output</div>
      </ToolCardShell>,
    );

    expect(screen.queryByText("Expensive output")).not.toBeInTheDocument();

    const details = container.querySelector("details");
    expect(details).not.toBeNull();
    details!.open = true;
    fireEvent(details!, new Event("toggle"));

    expect(screen.getByText("Expensive output")).toBeInTheDocument();

    details!.open = false;
    fireEvent(details!, new Event("toggle"));
    expect(screen.getByText("Expensive output")).toBeInTheDocument();
  });

  it("groups Parameters and Runtime in one metadata panel", () => {
    const { container } = render(
      <ToolCardShell
        content={runningContent}
        icon={<span />}
        title="Shell"
        isStreaming
        defaultExpanded
      />,
    );

    const metadata = container.querySelector('[class*="toolCallMetadata"]');
    expect(metadata).not.toBeNull();
    expect(metadata).toHaveTextContent("Parameters");
    expect(metadata).toHaveTextContent("Runtime");
  });

  it("keeps streaming input quiet in the summary and preserves its preview", () => {
    const { container } = render(
      <ToolCardShell
        content={streamingInputContent}
        icon={<span />}
        title="Read file"
        isStreaming
        defaultExpanded
      />,
    );

    const summary = container.querySelector("summary");
    expect(summary).toHaveTextContent("tool.loading");
    expect(summary).not.toHaveTextContent("tool.inputProgress");
    const previewTitle = screen.getByText("tool.rawInputPreview");
    const previewBlock = previewTitle.parentElement?.parentElement;
    expect(previewBlock).toHaveTextContent("path");
    expect(previewBlock).toHaveTextContent("notes.txt");
  });
});

describe("ToolCardShell execution gating", () => {
  it("does not treat a pending call as executing", () => {
    // Arguments completed but not dispatched yet — lifecycle queries
    // would only collect 404s.
    render(
      <ToolCardShell
        content={runningContent}
        icon={<span />}
        title="Shell"
        isStreaming
      />,
    );

    expect(hookState.lastIsCalling).toBe(false);
  });

  it("treats a dispatched call as executing", () => {
    render(
      <ToolCardShell
        content={{ ...runningContent, executionStarted: true }}
        icon={<span />}
        title="Shell"
        isStreaming
      />,
    );

    expect(hookState.lastIsCalling).toBe(true);
  });
});
