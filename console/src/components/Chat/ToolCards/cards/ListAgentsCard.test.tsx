// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ToolCallContent } from "../shared/types";

vi.mock("@/api/modules/chat", () => ({ chatApi: {} }));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key}[${JSON.stringify(options)}]` : key,
  }),
}));

vi.mock("../shared", () => ({
  ToolCardShell: ({
    title,
    children,
  }: {
    title?: string;
    children?: React.ReactNode;
  }) => (
    <div>
      <span data-testid="card-title">{title}</span>
      <div data-testid="card-body">{children}</div>
    </div>
  ),
  DefaultBlock: ({ title, content }: { title?: string; content?: string }) => (
    <pre data-testid={`block-${title}`}>{content}</pre>
  ),
}));

import ListAgentsCard from "./ListAgentsCard";

const createContent = (
  overrides: Partial<ToolCallContent> = {},
): ToolCallContent => ({
  type: "tool_call",
  id: "agents-1",
  name: "list_agents",
  status: "done",
  params: {},
  result: '[{"id":"qpqat-envoy"}]',
  ...overrides,
});

const titleText = () => screen.getByTestId("card-title").textContent;

describe("ListAgentsCard", () => {
  it("titles the card with the list-agents label", () => {
    render(<ListAgentsCard content={createContent()} />);

    expect(titleText()).toBe("tool.listAgents");
  });

  it("shows compact roster lines directly or inside text blocks", () => {
    const roster = "qa — Tests\nwriter [unavailable]";
    const view = render(
      <ListAgentsCard content={createContent({ result: roster })} />,
    );
    expect(screen.getByTestId("block-Output").textContent).toBe(roster);
    for (const result of [
      [{ type: "text", text: roster }],
      JSON.stringify([{ type: "text", text: roster }]),
    ]) {
      view.rerender(<ListAgentsCard content={createContent({ result })} />);
      expect(screen.getByTestId("block-Output").textContent).toBe(roster);
    }
  });

  it("renders historical structured results as a table", () => {
    render(
      <ListAgentsCard
        content={createContent({
          result: { agents: [{ id: "a", name: "Alice", description: "QA" }] },
        })}
      />,
    );
    expect(screen.getByTestId("block-Output").textContent).toContain(
      "| Alice | `a` |",
    );
  });

  it.each([null, undefined, ""])("omits an empty result (%s)", (result) => {
    render(<ListAgentsCard content={createContent({ result })} />);
    expect(screen.queryByTestId("block-Output")).toBeNull();
  });

  it("still titles the card while the call is running", () => {
    render(
      <ListAgentsCard
        content={createContent({ status: "calling", result: null })}
        isStreaming
      />,
    );

    expect(titleText()).toBe("tool.listAgents");
    expect(screen.queryByTestId("block-Output")).toBeNull();
  });
});
