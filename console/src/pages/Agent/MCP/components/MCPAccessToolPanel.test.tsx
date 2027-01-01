import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type { MCPAccessEffect } from "../../../../api/types";
import type { MCPAccessToolGroup } from "../accessPolicy";
import { MCPAccessToolPanel } from "./MCPAccessToolPanel";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) => fallback ?? key,
  }),
}));

vi.mock("@agentscope-ai/design", () => ({
  Button: ({
    children,
    onClick,
  }: {
    children?: React.ReactNode;
    onClick?: () => void;
  }) => React.createElement("button", { type: "button", onClick }, children),
  Empty: ({ description }: { description?: React.ReactNode }) =>
    React.createElement(
      "div",
      { "data-testid": "mcp-tools-empty" },
      description,
    ),
  Input: ({
    value,
    onChange,
    allowClear,
    placeholder,
    "aria-label": ariaLabel,
  }: {
    value?: string;
    onChange?: (event: React.ChangeEvent<HTMLInputElement>) => void;
    allowClear?: boolean;
    placeholder?: string;
    "aria-label"?: string;
  }) =>
    React.createElement(
      "div",
      null,
      React.createElement("input", {
        value,
        onChange,
        placeholder,
        "aria-label": ariaLabel,
      }),
      allowClear && value
        ? React.createElement(
            "button",
            {
              type: "button",
              "aria-label": "Clear search",
              onClick: () =>
                onChange?.({
                  target: { value: "" },
                } as React.ChangeEvent<HTMLInputElement>),
            },
            "clear",
          )
        : null,
    ),
  Tag: ({ children }: { children?: React.ReactNode }) =>
    React.createElement("span", null, children),
}));

vi.mock("./MCPAccessRuleRows", () => ({
  MCPAccessRuleRows: () =>
    React.createElement("div", { "data-testid": "mcp-access-rule-rows" }),
}));

function makeGroups(
  defaultEffect: MCPAccessEffect = "ask",
): MCPAccessToolGroup[] {
  return [
    {
      toolName: "read_file",
      description: "Read a file",
      inputSchema: {},
      defaultEffect,
      hasExplicitDefault: false,
      rules: [],
      stale: false,
    },
    {
      toolName: "write_file",
      description: "Write a file",
      inputSchema: {},
      defaultEffect: "deny",
      hasExplicitDefault: true,
      rules: [],
      stale: false,
    },
    {
      toolName: "search_docs",
      description: "Search docs",
      inputSchema: {},
      defaultEffect: "allow",
      hasExplicitDefault: true,
      rules: [],
      stale: true,
    },
  ];
}

function renderPanel(
  overrides: Partial<React.ComponentProps<typeof MCPAccessToolPanel>> = {},
) {
  const props: React.ComponentProps<typeof MCPAccessToolPanel> = {
    groups: makeGroups(),
    principalOptions: [],
    channelSourceValues: [],
    setToolDefaultEffect: vi.fn(),
    addRule: vi.fn(),
    updateRule: vi.fn(),
    setRuleEffect: vi.fn(),
    deleteRule: vi.fn(),
    effectLabel: (effect) => effect,
    ...overrides,
  };
  return {
    props,
    ...render(<MCPAccessToolPanel {...props} />),
  };
}

describe("MCPAccessToolPanel", () => {
  it("filters tools with trimmed case-insensitive matching and clears back to all tools", () => {
    renderPanel();

    const searchInput = screen.getByRole("textbox", { name: "Search tools" });
    expect(screen.getByText("read_file")).toBeTruthy();
    expect(screen.getByText("write_file")).toBeTruthy();
    expect(screen.getByText("search_docs")).toBeTruthy();

    fireEvent.change(searchInput, { target: { value: "  READ  " } });
    expect(screen.getByText("read_file")).toBeTruthy();
    expect(screen.queryByText("write_file")).toBeNull();
    expect(screen.queryByText("search_docs")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect((searchInput as HTMLInputElement).value).toBe("");
    expect(screen.getByText("read_file")).toBeTruthy();
    expect(screen.getByText("write_file")).toBeTruthy();
    expect(screen.getByText("search_docs")).toBeTruthy();
  });

  it("renders the empty state when no tools match the search query", () => {
    renderPanel();

    const searchInput = screen.getByRole("textbox", { name: "Search tools" });
    fireEvent.change(searchInput, { target: { value: "nonexistent_tool" } });

    expect(screen.getByTestId("mcp-tools-empty").textContent).toBe(
      "No matching tools",
    );
    expect(screen.queryByText("read_file")).toBeNull();
    expect(screen.queryByText("write_file")).toBeNull();
    expect(screen.queryByText("search_docs")).toBeNull();
  });

  it("preserves the search filter when saving a permission updates groups", () => {
    const setToolDefaultEffect = vi.fn();
    const { props, rerender } = renderPanel({ setToolDefaultEffect });

    const searchInput = screen.getByRole("textbox", { name: "Search tools" });
    fireEvent.change(searchInput, { target: { value: "read" } });
    expect(screen.getByText("read_file")).toBeTruthy();
    expect(screen.queryByText("write_file")).toBeNull();

    fireEvent.click(screen.getByRole("radio", { name: "allow" }));
    expect(setToolDefaultEffect).toHaveBeenCalledWith("read_file", "allow");

    rerender(<MCPAccessToolPanel {...props} groups={makeGroups("allow")} />);

    expect((searchInput as HTMLInputElement).value).toBe("read");
    expect(screen.getByText("read_file")).toBeTruthy();
    expect(screen.queryByText("write_file")).toBeNull();
    expect(
      (screen.getByRole("radio", { name: "allow" }) as HTMLInputElement)
        .checked,
    ).toBe(true);
  });
});
