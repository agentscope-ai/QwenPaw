import React from "react";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const fixture = vi.hoisted(() => ({
  wrapper: undefined as
    | undefined
    | ((inner: React.ComponentType<any>) => React.ComponentType),
  supports: true,
  fetch: vi.fn(),
  dispose: vi.fn(),
}));

beforeAll(async () => {
  Object.assign(window, {
    QwenPaw: {
      modules: {},
      host: {
        React,
        antd: {
          Button: ({
            children,
            ...props
          }: React.ButtonHTMLAttributes<HTMLButtonElement>) => (
            <button {...props}>{children}</button>
          ),
        },
        get supportsMcpHeaderActions() {
          return fixture.supports;
        },
        useSelectedAgent: () => ({ id: "agent-a" }),
        useLocale: () => "en",
        fetch: fixture.fetch,
      },
      route: {
        wrap: (
          _plugin: string,
          _route: string,
          wrapper: typeof fixture.wrapper,
        ) => {
          fixture.wrapper = wrapper;
          return { dispose: fixture.dispose };
        },
      },
    },
  });
  // The built plugin is a standalone JavaScript artifact, without declarations.
  // @ts-expect-error The release bundle intentionally has no .d.ts file.
  await import("../../../../../plugins/protocol/mcp/frontend/dist/index.js");
});

const Inner = ({
  managementActions,
  managementAvailable,
}: {
  managementActions?: React.ReactNode;
  managementAvailable?: boolean;
}) => (
  <header>
    {managementActions}
    <span>{managementAvailable ? "ready" : "unavailable"}</span>
  </header>
);

describe("MCP plugin management header", () => {
  beforeEach(() => {
    fixture.supports = true;
    fixture.fetch.mockReset();
    fixture.dispose.mockReset();
    fixture.fetch.mockResolvedValue(
      new Response(
        JSON.stringify({ workspace_id: "agent-a", plugin_id: "qwenpaw-mcp" }),
        { status: 200 },
      ),
    );
  });

  it("puts live controls in the supported header and keeps disable functional", async () => {
    const Wrapped = fixture.wrapper!(Inner);
    render(<Wrapped />);
    await screen.findByText("ready");
    const header = screen.getByRole("banner");
    fireEvent.click(within(header).getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(fixture.dispose).toHaveBeenCalledOnce());
    expect(fixture.fetch).toHaveBeenCalledWith(
      "/plugins/qwenpaw-mcp/enabled",
      expect.objectContaining({ method: "POST", body: '{"enabled":false}' }),
    );
  });

  it("keeps the controls visible for older hosts without the header slot", async () => {
    fixture.supports = false;
    const Wrapped = fixture.wrapper!(Inner);
    render(<Wrapped />);
    await screen.findByText("ready");
    expect(screen.getByRole("button", { name: "Disable" })).toBeInTheDocument();
    expect(
      within(screen.getByRole("banner")).queryByRole("button", {
        name: "Disable",
      }),
    ).toBeNull();
  });
});
