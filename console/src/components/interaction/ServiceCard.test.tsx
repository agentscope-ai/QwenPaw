// @vitest-environment jsdom
import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ServiceCard } from "./ServiceCard";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

describe("ServiceCard", () => {
  it("keeps recovery, menu and enablement separate in a compact row", () => {
    const configure = vi.fn(),
      toggle = vi.fn(),
      renew = vi.fn(),
      menu = vi.fn();
    render(
      <ServiceCard
        name="Remote"
        enabled
        compact={{
          icon: null,
          list: true,
          notice: <button onClick={renew}>Renew</button>,
        }}
        actions={<button onClick={menu}>More</button>}
        onConfigure={configure}
        onToggle={toggle}
      />,
    );
    const action = screen.getByText("More");
    expect(action.nextElementSibling).toBe(screen.getByRole("switch"));
    fireEvent.click(screen.getByText("Renew"));
    fireEvent.click(action);
    expect(renew).toHaveBeenCalledTimes(1);
    expect(menu).toHaveBeenCalledTimes(1);
    expect(configure).not.toHaveBeenCalled();
    expect(toggle).not.toHaveBeenCalled();
  });
  it("exposes one compact configuration button and a separate switch", () => {
    const onConfigure = vi.fn(),
      onToggle = vi.fn(() => new Promise<void>(() => {}));
    render(
      <ServiceCard
        name="codex"
        compact={{ icon: null, source: "Preset" }}
        metadata="2 arguments"
        enabled
        onConfigure={onConfigure}
        onToggle={onToggle}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(1);
    fireEvent.click(screen.getByText("2 arguments"));
    const sw = screen.getByRole("switch");
    fireEvent.click(sw);
    fireEvent.click(sw);
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(onConfigure).toHaveBeenCalledTimes(1);
  });
  it("opens configuration from the card surface without swallowing independent actions", () => {
    const configure = vi.fn();
    const remove = vi.fn();
    render(
      <ServiceCard
        name="Example"
        metadata="Remote"
        enabled
        onConfigure={configure}
        onToggle={vi.fn()}
        actions={<button onClick={remove}>Delete</button>}
      />,
    );
    fireEvent.click(screen.getByText("Remote"));
    expect(configure).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(remove).toHaveBeenCalledTimes(1);
    expect(configure).toHaveBeenCalledTimes(1);
  });
  it("keeps configuration separate from toggling and prevents duplicate pending toggles", async () => {
    let finish!: () => void;
    const onToggle = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const onConfigure = vi.fn();
    render(
      <ServiceCard
        name="Example"
        enabled
        onConfigure={onConfigure}
        onToggle={onToggle}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Example" }));
    expect(onConfigure).toHaveBeenCalledTimes(1);
    const toggle = screen.getByRole("switch", {
      name: "common.disable: Example",
    });
    fireEvent.click(toggle);
    expect(toggle).toBeDisabled();
    fireEvent.click(toggle);
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(onConfigure).toHaveBeenCalledTimes(1);
    await act(async () => finish());
    expect(toggle).toBeEnabled();
  });
});
