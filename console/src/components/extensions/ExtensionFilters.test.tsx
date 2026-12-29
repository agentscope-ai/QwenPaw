import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { Chips } from "./ExtensionFilters";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: { count: number }) =>
      key === "market.resultCount" ? String(options?.count) : key,
  }),
}));

it("keeps totals out of category names and clears unknown results", () => {
  const onChange = vi.fn();
  const filters = (count?: number | null) => (
    <Chips
      labels={["All", "Office"]}
      active={0}
      count={count}
      onChange={onChange}
    />
  );
  const { rerender } = render(filters(null));
  const status = screen.getByRole("status");
  expect(status).toBeEmptyDOMElement();
  for (const count of [0, 7, 123456]) {
    rerender(filters(count));
    expect(status).toHaveTextContent(String(count));
    expect(screen.getByRole("button", { name: "All" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  }
  fireEvent.click(screen.getByRole("button", { name: "Office" }));
  expect(onChange).toHaveBeenCalledWith(1);
  rerender(filters(null));
  expect(status).toBeEmptyDOMElement();
  // Plugin and app filters do not request a result slot.
  rerender(filters());
  expect(screen.queryByRole("status")).toBeNull();
});
