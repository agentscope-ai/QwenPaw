import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RuntimeSearch } from "./RuntimeSearch";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

it("uses the settings catalog and respects strategy restrictions", async () => {
  const onChoose = vi.fn();
  const view = (strategy: string) => (
    <RuntimeSearch availability={{ strategy }} onChoose={onChoose} />
  );
  const { rerender } = render(view("native"));
  const input = screen.getByRole("combobox");
  fireEvent.mouseDown(input);
  fireEvent.change(input, { target: { value: "historyRetentionDays" } });
  const option = await screen.findByRole("option", {
    name: /historyRetentionDays/,
  });
  expect(option).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(option);
  expect(onChoose).not.toHaveBeenCalled();
  rerender(view("scroll"));
  fireEvent.click(
    await screen.findByRole("option", { name: /historyRetentionDays/ }),
  );
  expect(onChoose).toHaveBeenCalledWith(
    expect.objectContaining({
      tabId: "context",
      query: { tab: "lightContext" },
    }),
  );
});

it("leaves focus on the chosen control after a pointer selection", async () => {
  render(
    <>
      <RuntimeSearch
        availability={{ strategy: "scroll" }}
        onChoose={() => screen.getByRole("button", { name: "target" }).focus()}
      />
      <button type="button">target</button>
    </>,
  );
  const input = screen.getByRole("combobox");
  fireEvent.mouseDown(input);
  fireEvent.change(input, { target: { value: "historyRetentionDays" } });
  const option = await screen.findByRole("option", {
    name: /historyRetentionDays/,
  });
  fireEvent.mouseDown(option);
  fireEvent.click(option);
  // Allow the selector's deferred focus restoration to run.
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByRole("button", { name: "target" })).toHaveFocus();
});
