import { act, fireEvent, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { UserMessageParts } from "./MessageContent";

it("folds by rendered height, keeping Markdown blocks and attachments intact", () => {
  let resize!: () => void;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(fn: () => void) {
        resize = fn;
      }
      observe() {}
      disconnect() {}
    },
  );
  try {
    const { container } = render(
      <UserMessageParts
        foldable
        parts={["short", "code", "table", "file"]}
        blockOf={(key) => (key === "file" ? { type: "file" } : key)}
        render={(key) =>
          key === "table" ? <table key={key} /> : <pre key={key}>{key}</pre>
        }
      />,
    );
    const clip = container.querySelector<HTMLElement>("[data-folded]")!;
    const body = clip.firstElementChild as HTMLElement;
    body.style.lineHeight = "20px";
    const rect = vi.spyOn(body, "getBoundingClientRect");
    const measure = (height: number) => {
      rect.mockReturnValue(new DOMRect(0, 0, 240, height));
      act(() => resize());
    };
    measure(120);
    expect(container.querySelector("button")).toBeNull();
    measure(200);
    const toggle = container.querySelector("button")!;
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(clip).toContainElement(container.querySelector("table"));
    expect(clip).not.toContainElement(
      container.querySelector("[data-user-attachments]"),
    );
    fireEvent.click(toggle);
    expect(clip).toHaveAttribute("data-folded", "false");
    measure(250);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(toggle);
    expect(clip).toHaveAttribute("data-folded", "true");
    expect(clip).toHaveTextContent("shortcode");
    measure(60);
    expect(toggle).not.toBeInTheDocument();
  } finally {
    vi.unstubAllGlobals();
  }
});
