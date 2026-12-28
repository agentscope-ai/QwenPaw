import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CollectionPageShell, PageShell } from ".";

describe("PageShell", () => {
  it("renders one visible page title and the header slots", () => {
    render(
      <PageShell
        title="Models"
        center={<span>scope</span>}
        extra={<button type="button">add</button>}
        subRow={<span>description</span>}
      >
        <p>content</p>
      </PageShell>,
    );

    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Models" })).toBeVisible();
    expect(screen.getByText("scope")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "add" })).toBeInTheDocument();
    expect(screen.getByText("description")).toBeInTheDocument();
  });

  it("supports a screen-reader-only title in compatibility mode", () => {
    render(
      <PageShell title="Chat" mode="compat">
        <div>existing page</div>
      </PageShell>,
    );

    const title = screen.getByRole("heading", { name: "Chat" });
    expect(title).toHaveAttribute("data-page-title", "sr-only");
    expect(screen.getByText("existing page")).toBeInTheDocument();
  });

  it("does not create a second h1 when shells are nested", () => {
    render(
      <PageShell title="Outer">
        <PageShell title="Inner">
          <p>content</p>
        </PageShell>
      </PageShell>,
    );

    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Outer" })).toBeInTheDocument();
  });
});

describe("CollectionPageShell", () => {
  it("keeps one title in a compatibility host when actions appear", () => {
    const page = (ready: boolean) => (
      <PageShell mode="compat" title="Settings">
        <CollectionPageShell
          title="Skills"
          extra={ready ? <button type="button">Add</button> : null}
        >
          <p>{ready ? "Results" : "Loading"}</p>
        </CollectionPageShell>
      </PageShell>
    );
    const { container, rerender } = render(page(false));
    const header = container.querySelector("[data-page-header]");
    expect(header).toHaveTextContent("Skills");
    expect(screen.queryByRole("button")).toBeNull();

    rerender(page(true));
    expect(container.querySelectorAll("[data-page-header]")).toHaveLength(1);
    expect(header).toContainElement(
      screen.getByRole("button", { name: "Add" }),
    );
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(
      screen.getByRole("heading", { name: "Settings" }),
    ).toBeInTheDocument();
  });

  it("blocks the header and body together only while busy", () => {
    const page = (busy: boolean) => (
      <CollectionPageShell title="Tools" busy={busy}>
        <button type="button">Configure</button>
      </CollectionPageShell>
    );
    const { container, rerender } = render(page(true));
    const root = container.querySelector('[data-page-shell="collection"]');
    expect(root).toHaveAttribute("inert");
    expect(root).toHaveAttribute("aria-busy", "true");
    expect(root).toContainElement(
      container.querySelector("[data-page-header]"),
    );
    expect(root).toContainElement(screen.getByText("Configure"));

    rerender(page(false));
    expect(root).not.toHaveAttribute("inert");
    expect(root).not.toHaveAttribute("aria-busy");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Tools",
    );
  });
});
