// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
  initReactI18next: { type: "3rdParty", init: vi.fn() },
}));

import { adaptCardForV1, withGenericFallback } from "./v1Adapter";
import { BUILTIN_CARD_REGISTRY } from "../cards";

const deferredCards = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  return { pending, resolve, shellLoaded: vi.fn(), genericLoaded: vi.fn() };
});
vi.mock("../cards/ShellCard", async () => {
  deferredCards.shellLoaded();
  await deferredCards.pending;
  return {
    default: ({
      content,
      isStreaming,
    }: {
      content: ToolCallContent;
      isStreaming?: boolean;
    }) => (
      <div>
        Loaded shell: {String(content.result)} / {String(isStreaming)}
      </div>
    ),
  };
});
vi.mock("../cards/GenericToolCard", async () => {
  deferredCards.genericLoaded();
  return {
    default: ({ content }: { content: ToolCallContent }) => (
      <div>Unknown tool: {content.name}</div>
    ),
  };
});
import { ToolCallTurnEndedContext } from "../shared/ToolCallTurnContext";
import type { ToolCallContent } from "../shared/types";

const Probe = ({
  content,
  isStreaming,
}: {
  content: ToolCallContent;
  isStreaming?: boolean;
}) => (
  <div>
    <span data-testid="run">{content.runId}</span>
    <span data-testid="status">{content.status}</span>
    <span data-testid="streaming">{String(Boolean(isStreaming))}</span>
    <span data-testid="interrupted">
      {String(Boolean(content.interrupted))}
    </span>
    <span data-testid="result">{String(content.result ?? "")}</span>
    <span data-testid="execStarted">
      {String(Boolean(content.executionStarted))}
    </span>
  </div>
);

const WrappedProbe = adaptCardForV1(Probe);

const callContent = {
  data: {
    call_id: "call-1",
    run_id: "run-b",
    name: "execute_shell_command",
    arguments: JSON.stringify({ command: "ping 127.0.0.1 -n 31" }),
  },
};

/** A tool call message whose result never arrived. */
const callOnlyProps = {
  data: {
    type: "plugin_call",
    // The call message completes as soon as its arguments are streamed —
    // it says nothing about the execution itself.
    status: "completed",
    content: [callContent],
  },
};

/** A tool call merged with its result message. */
const withOutputProps = (
  output: string,
  state?: string,
  status = "completed",
) => ({
  data: {
    type: "plugin_call_output",
    status,
    content: [
      callContent,
      {
        data: {
          call_id: "call-1",
          name: "execute_shell_command",
          output,
          ...(state ? { state } : {}),
        },
      },
    ],
  },
});

const renderCard = (props: unknown, turnEnded: boolean) =>
  render(
    <ToolCallTurnEndedContext.Provider value={turnEnded}>
      <WrappedProbe {...(props as Record<string, unknown>)} />
    </ToolCallTurnEndedContext.Provider>,
  );

describe("v1Adapter tool status", () => {
  it("keeps a pending call running while its turn streams", () => {
    renderCard(callOnlyProps, false);

    expect(screen.getByTestId("status")).toHaveTextContent("calling");
    expect(screen.getByTestId("streaming")).toHaveTextContent("true");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("false");
    expect(screen.getByTestId("result")).toHaveTextContent("");
  });

  it("does not report execution before the output message arrives", () => {
    // plugin_call completed == arguments generated; the backend has not
    // dispatched the call yet, so lifecycle queries must stay off.
    renderCard(callOnlyProps, false);

    expect(screen.getByTestId("execStarted")).toHaveTextContent("false");
  });

  it("reports execution started once the output slot exists", () => {
    // TOOL_RESULT_START shape: output message merged, still in_progress.
    renderCard(withOutputProps("", undefined, "in_progress"), false);

    expect(screen.getByTestId("status")).toHaveTextContent("calling");
    expect(screen.getByTestId("execStarted")).toHaveTextContent("true");
    expect(screen.getByTestId("run")).toHaveTextContent("run-b");
  });

  it("closes a pending call once its turn ended", () => {
    renderCard(callOnlyProps, true);

    expect(screen.getByTestId("status")).toHaveTextContent("error");
    expect(screen.getByTestId("streaming")).toHaveTextContent("false");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("true");
    // The reason is rendered by the card shell, never faked as tool output.
    expect(screen.getByTestId("result")).toHaveTextContent("");
  });

  it("reports a completed call as done regardless of turn state", () => {
    renderCard(withOutputProps("pong"), true);

    expect(screen.getByTestId("status")).toHaveTextContent("done");
    expect(screen.getByTestId("streaming")).toHaveTextContent("false");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("false");
    expect(screen.getByTestId("result")).toHaveTextContent("pong");
  });

  it("keeps the persisted interruption output of a restored call", () => {
    renderCard(withOutputProps("partial output", "interrupted"), true);

    expect(screen.getByTestId("status")).toHaveTextContent("error");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("true");
    expect(screen.getByTestId("result")).toHaveTextContent("partial output");
  });

  it("reports a failed tool as an error but not an interruption", () => {
    renderCard(withOutputProps("boom", "error"), true);

    expect(screen.getByTestId("status")).toHaveTextContent("error");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("false");
    expect(screen.getByTestId("result")).toHaveTextContent("boom");
  });

  it("keeps streaming output running while its turn streams", () => {
    renderCard(
      withOutputProps("partial output", undefined, "in_progress"),
      false,
    );

    expect(screen.getByTestId("status")).toHaveTextContent("calling");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("false");
  });

  it("closes output that stopped mid-stream when the turn ended", () => {
    renderCard(
      withOutputProps("partial output", undefined, "in_progress"),
      true,
    );

    expect(screen.getByTestId("status")).toHaveTextContent("error");
    expect(screen.getByTestId("interrupted")).toHaveTextContent("true");
    expect(screen.getByTestId("result")).toHaveTextContent("partial output");
  });

  it("preserves raw input and output for raw tool display", () => {
    let captured: ToolCallContent | undefined;
    const CaptureCard = ({ content }: { content: ToolCallContent }) => {
      captured = content;
      return null;
    };
    const WrappedCard = adaptCardForV1(CaptureCard);

    render(
      <WrappedCard
        data={{
          id: "message-1",
          status: "completed",
          content: [
            {
              data: {
                name: "read_file",
                call_id: "call-1",
                arguments: '{"path":"notes.txt"}',
              },
            },
            { data: { output: { text: "contents" } } },
          ],
        }}
      />,
    );

    expect(captured).toMatchObject({
      id: "call-1",
      name: "read_file",
      rawInput: '{"path":"notes.txt"}',
      params: { path: "notes.txt" },
      result: { text: "contents" },
      status: "done",
    });
  });
});

it("registers lazy cards without loading their presentation and preserves current props and generic fallback", async () => {
  expect(deferredCards.shellLoaded).not.toHaveBeenCalled();
  expect(deferredCards.genericLoaded).not.toHaveBeenCalled();
  const Shell = BUILTIN_CARD_REGISTRY.execute_shell_command;
  for (const alias of ["shell", "bash", "terminal", "run_command"])
    expect(BUILTIN_CARD_REGISTRY[alias]).toBe(Shell);
  const content: ToolCallContent = {
    type: "tool_call",
    id: "owned",
    name: "execute_shell_command",
    params: { command: "pwd" },
    result: "old result",
    status: "calling",
  };
  const view = render(<Shell content={content} isStreaming />);
  try {
    expect(screen.getByText(/old result/)).toBeInTheDocument();
    expect(screen.getByText(/pwd/)).toBeInTheDocument();
    view.rerender(
      <Shell
        content={{ ...content, result: "latest result", status: "done" }}
        isStreaming={false}
      />,
    );
    await act(async () => deferredCards.resolve());
    await screen.findByText("Loaded shell: latest result / false");
    expect(deferredCards.shellLoaded).toHaveBeenCalledOnce();
    expect(deferredCards.genericLoaded).not.toHaveBeenCalled();
    const Unknown = withGenericFallback({}).unregistered_tool;
    view.rerender(
      <Unknown
        data={{
          content: [
            {
              data: {
                call_id: "unknown",
                name: "unregistered_tool",
                arguments: {},
              },
            },
          ],
        }}
      />,
    );
    await screen.findByText("Unknown tool: unregistered_tool");
    expect(deferredCards.genericLoaded).toHaveBeenCalledOnce();
  } finally {
    deferredCards.resolve();
    view.unmount();
  }
});
