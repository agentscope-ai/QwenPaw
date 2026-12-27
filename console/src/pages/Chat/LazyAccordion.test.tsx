import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { createPortal } from "react-dom";
import {
  createExpansionState,
  ExpansionContext,
  ResponseExpansionId,
} from "../../components/Chat/expansionState";
import ToolCardShell from "../../components/Chat/ToolCards/shared/ToolCardShell";
import LazyAccordion from "./LazyAccordion";

vi.mock("@agentscope-ai/chat", () => ({
  Accordion: ({
    children,
    open,
    title,
  }: {
    children: React.ReactNode;
    open: boolean;
    title: string;
  }) => (
    <div data-testid="vendor-shell">
      <div
        className={`sdk-accordion-group sdk-accordion-group-${
          open ? "open" : "close"
        }`}
      >
        <button
          className={`sdk-accordion-group-header-${open ? "open" : "close"}`}
          type="button"
        >
          {title}
        </button>
        <div>{children}</div>
      </div>
    </div>
  ),
}));

describe("LazyAccordion", () => {
  it("does not render process children until the closed group is opened", () => {
    const renderChildren = vi.fn(() => <div>expensive process content</div>);

    render(<LazyAccordion title="4 steps" renderChildren={renderChildren} />);

    expect(renderChildren).not.toHaveBeenCalled();
    expect(screen.queryByText("expensive process content")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "4 steps" }));

    expect(renderChildren).toHaveBeenCalledTimes(1);
    expect(screen.getByText("expensive process content")).toBeInTheDocument();
  });

  it("does not depend on the vendor group being a direct wrapper child", () => {
    render(
      <LazyAccordion
        title="Wrapped group"
        renderChildren={() => <div>wrapped content</div>}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Wrapped group" }));

    expect(screen.getByText("wrapped content")).toBeInTheDocument();
  });

  it("unmounts process children when the group closes again", () => {
    const renderChildren = vi.fn(() => <div>process content</div>);

    render(
      <LazyAccordion
        defaultOpen
        title="Running"
        renderChildren={renderChildren}
      />,
    );
    expect(screen.getByText("process content")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Running" }));

    expect(screen.queryByText("process content")).toBeNull();
  });

  it("ignores clicks on an accordion nested inside process content", () => {
    render(
      <LazyAccordion
        defaultOpen
        title="Outer steps"
        renderChildren={() => (
          <div className="sdk-accordion-group">
            <button className="sdk-accordion-group-header-close" type="button">
              Nested tool
            </button>
          </div>
        )}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Nested tool" }));

    expect(screen.getByRole("button", { name: "Nested tool" })).toBeVisible();
  });

  it("keeps the clicked header anchored when opening shifts its position", () => {
    const rect = (top: number) =>
      ({
        top,
        bottom: top + 20,
        left: 0,
        right: 100,
        width: 100,
        height: 20,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;
    const getBoundingClientRect = vi
      .spyOn(Element.prototype, "getBoundingClientRect")
      .mockReturnValueOnce(rect(100))
      .mockReturnValue(rect(160));

    render(
      <div
        className="chat-anywhere-message-list-bubble-scroll"
        data-testid="message-scroller"
      >
        <LazyAccordion
          title="Anchored steps"
          renderChildren={() => <div>expanded content</div>}
        />
      </div>,
    );
    const scroller = screen.getByTestId("message-scroller");
    scroller.scrollTop = 40;

    fireEvent.click(screen.getByRole("button", { name: "Anchored steps" }));

    expect(scroller.scrollTop).toBe(100);
    getBoundingClientRect.mockRestore();
  });
});

it("shares the outer group and tool across a retained portal, scoped to this visit", () => {
  const visit = createExpansionState();
  const card = (id: string) => (
    <ResponseExpansionId.Provider value={id}>
      <LazyAccordion
        title={"steps " + id}
        stateKey={id + ":group"}
        renderChildren={() => (
          <ToolCardShell
            icon={<span />}
            title="run"
            content={{
              type: "tool_call",
              id: "call-1",
              name: "test",
              params: {},
              status: "done",
              result: "output",
            }}
          >
            result
          </ToolCardShell>
        )}
      />
    </ResponseExpansionId.Provider>
  );
  const target = document.createElement("div");
  const tree = (show: boolean, state = visit) => (
    <ExpansionContext.Provider value={state}>
      {card("A")}
      {show &&
        createPortal(
          <>
            {card("A")}
            {card("B")}
          </>,
          target,
        )}
    </ExpansionContext.Provider>
  );
  const view = render(tree(false));
  fireEvent.click(screen.getByRole("button", { name: "steps A" }));
  const live = view.container.querySelector("details")!;
  live.open = true;
  fireEvent(live, new Event("toggle"));
  view.rerender(tree(true));
  const copy = target.querySelector("details")!;
  expect(copy.open).toBe(true);
  expect(target.querySelectorAll("details")).toHaveLength(1);
  copy.open = false;
  fireEvent(copy, new Event("toggle"));
  expect(live.open).toBe(false);
  view.rerender(tree(false, createExpansionState()));
  expect(view.container.querySelector("details")).toBeNull();
});

it("retains explicit choices on overlapping steps without affecting other groups", () => {
  const visit = createExpansionState();
  const group = (keys: string[]) => (
    <ExpansionContext.Provider value={visit}>
      <LazyAccordion
        key={keys.join()}
        title="Steps"
        defaultOpen
        stateKey={keys}
        renderChildren={() => <span>tool</span>}
      />
    </ExpansionContext.Provider>
  );
  const view = render(group(["call"]));
  fireEvent.click(screen.getByRole("button", { name: "Steps" }));
  view.rerender(group(["earlier", "call", "later"]));
  expect(screen.queryByText("tool")).toBeNull();
  view.rerender(group(["independent"]));
  expect(screen.getByText("tool")).toBeVisible();
  view.rerender(group(["call", "later"]));
  expect(screen.queryByText("tool")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Steps" }));
  view.rerender(group(["earlier", "call"]));
  expect(screen.getByText("tool")).toBeVisible();
});
