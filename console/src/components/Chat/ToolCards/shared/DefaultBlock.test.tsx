/**
 * Tests for DefaultBlock Output copy button.
 */
// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

vi.mock("@agentscope-ai/chat", () => {
  throw new Error("Shared tool cards must not import the legacy SDK");
});

vi.mock("react-syntax-highlighter/dist/esm/prism-async", () => ({
  default: ({ children }: { children: string }) => (
    <pre data-testid="syntax">{children}</pre>
  ),
}));

vi.mock("react-syntax-highlighter/dist/esm/styles/prism/one-dark", () => ({
  default: {},
}));

const { copyTextMock } = vi.hoisted(() => ({
  copyTextMock: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("@/utils/clipboard", () => ({
  copyText: copyTextMock,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: { count?: number }) =>
      opts?.count !== undefined ? `${key}:${opts.count}` : key,
  }),
}));

import DefaultBlock from "./DefaultBlock";
import * as clipboard from "@/utils/clipboard";

describe("DefaultBlock copy", () => {
  beforeEach(() => {
    copyTextMock.mockReset();
    copyTextMock.mockResolvedValue(undefined);
  });

  it("does not mark newer output copied when an old request resolves", async () => {
    let finish!: () => void;
    copyTextMock.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
    );
    const view = render(<DefaultBlock title="Output" content="first" />);
    fireEvent.click(screen.getByRole("button"));
    view.rerender(<DefaultBlock title="Output" content="second" />);
    await act(async () => finish());
    expect(screen.getByRole("button")).toHaveAccessibleName("common.copy");
  });

  it("keeps the latest copy state when requests resolve out of order", async () => {
    let finishFirst!: () => void;
    let finishSecond!: () => void;
    copyTextMock
      .mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finishFirst = resolve;
        }),
      )
      .mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finishSecond = resolve;
        }),
      );
    render(<DefaultBlock title="Output" content="same output" />);
    const button = screen.getByRole("button");

    fireEvent.click(button);
    fireEvent.click(button);
    await act(async () => finishSecond());
    expect(button).toHaveAccessibleName("common.copied");
    await act(async () => finishFirst());
    expect(button).toHaveAccessibleName("common.copied");
  });

  it("ignores a copy request that resolves after unmount", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    let finish!: () => void;
    copyTextMock.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
    );
    try {
      const baseline = vi.getTimerCount();
      const view = render(<DefaultBlock title="Output" content="pending" />);
      fireEvent.click(screen.getByRole("button"));
      view.unmount();
      await act(async () => finish());
      expect(vi.getTimerCount()).toBe(baseline);
    } finally {
      vi.useRealTimers();
    }
  });

  it("releases copy feedback on streaming updates and repeated large output unmounts", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const baseline = vi.getTimerCount();
      const output = "tool output\n".repeat(2001);
      for (let i = 0; i < 100; i++) {
        const view = render(<DefaultBlock title="Output" content={output} />);
        const button = screen.getByRole("button");
        await act(async () => {
          fireEvent.click(button);
        });
        expect(button).toHaveAccessibleName("common.copied");
        if (i % 2 === 0) {
          view.rerender(
            <DefaultBlock title="Output" content={output + "next"} />,
          );
          expect(button).toHaveAccessibleName("common.copy");
        }
        view.unmount();
        expect(vi.getTimerCount()).toBe(baseline);
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it("copies output content through copyText helper", async () => {
    expect(clipboard.copyText).toBe(copyTextMock);

    render(<DefaultBlock title="Output" content={"Table 0\nRow 0"} />);
    fireEvent.click(screen.getByRole("button"));

    await waitFor(() => {
      expect(copyTextMock).toHaveBeenCalledTimes(1);
    });
    expect(copyTextMock).toHaveBeenCalledWith("Table 0\nRow 0");
  });

  it("shows copied state after copyText resolves", async () => {
    render(<DefaultBlock title="Output" content="shell output body" />);
    fireEvent.click(screen.getByRole("button"));

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /copied/i }),
      ).toBeInTheDocument();
    });
  });
});

describe("DefaultBlock large output", () => {
  beforeEach(() => {
    copyTextMock.mockReset();
    copyTextMock.mockResolvedValue(undefined);
  });

  const makeLines = (count: number) =>
    Array.from({ length: count }, (_, i) => `line-${i + 1}`).join("\n");

  it("keeps syntax highlighting for small content", () => {
    render(<DefaultBlock title="Output" content={makeLines(10)} />);
    expect(screen.getByTestId("syntax")).toBeInTheDocument();
  });

  it("pretty-prints JSON strings through the syntax highlighter", () => {
    render(
      <DefaultBlock
        title="Output"
        content={'[{"type":"data","source":{"type":"base64"}}]'}
      />,
    );

    expect(screen.getByTestId("syntax")).toHaveTextContent(
      /"source": \{\s+"type": "base64"/,
    );
  });

  it("renders many-line output as plain text with head and tail", () => {
    const content = makeLines(2001);
    render(<DefaultBlock title="Output" content={content} />);

    // No syntax highlighter for large content
    expect(screen.queryByTestId("syntax")).not.toBeInTheDocument();
    // Head and tail lines are present
    expect(screen.getByText(/line-1\b/)).toBeInTheDocument();
    expect(screen.getByText(/line-2001/)).toBeInTheDocument();
    // Omitted notice with the omitted line count (2001 - 200 - 300)
    expect(
      screen.getByText(/tool\.largeOutputOmitted:1501/),
    ).toBeInTheDocument();
  });

  it("does not leak the stdout marker in large output", () => {
    const content = `Command failed with exit code 1.\n[stdout]\n${makeLines(
      2001,
    )}`;
    const { container } = render(
      <DefaultBlock title="Output" content={content} />,
    );

    const pre = container.querySelector("pre");
    expect(pre).not.toBeNull();
    expect(pre?.textContent).not.toContain("[stdout]");
    expect(pre?.textContent).toContain("Command failed with exit code 1.");
    expect(pre?.textContent).toContain("line-2001");
  });

  it("renders one giant line as plain text without highlighting", () => {
    const content = "x".repeat(150_000);
    const { container } = render(
      <DefaultBlock title="Output" content={content} />,
    );
    expect(screen.queryByTestId("syntax")).not.toBeInTheDocument();

    expect(screen.getByText(/tool\.largeOutputTruncated/)).toBeInTheDocument();
    const pre = container.querySelector("pre");
    expect(pre?.textContent?.startsWith("x".repeat(32_000))).toBe(true);
  });

  it("copy still copies the full content in large mode", async () => {
    const content = makeLines(2001);
    render(<DefaultBlock title="Output" content={content} />);
    fireEvent.click(screen.getByRole("button"));

    await waitFor(() => {
      expect(copyTextMock).toHaveBeenCalledTimes(1);
    });
    expect(copyTextMock).toHaveBeenCalledWith(content);
  });
});

it("renders Markdown tables and headings without the legacy SDK", async () => {
  const content = "# Summary\n\n| Name | Count |\n| --- | --- |\n| Read | 3 |";
  render(<DefaultBlock title="Output" content={content} />);
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(await screen.findByRole("heading", { name: "Summary" })).toBeVisible();
  expect(screen.getByRole("cell", { name: "Read" })).toBeVisible();
});
