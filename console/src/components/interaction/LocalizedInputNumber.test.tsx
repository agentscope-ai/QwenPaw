import { fireEvent, render, screen } from "@testing-library/react";
import { createRef, type ComponentRef } from "react";
import { expect, it, vi } from "vitest";
import { InputNumber } from "./LocalizedInputNumber";

const labels = vi.hoisted(() => ({
  increase: "增加",
  decrease: "减少",
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) =>
      key === "common.increase" ? labels.increase : labels.decrease,
  }),
}));

it("localizes the library buttons on language changes without replacing the field or its keyboard contract", () => {
  const ref = createRef<ComponentRef<typeof InputNumber>>();
  const change = vi.fn();
  const field = () => (
    <InputNumber defaultValue={2} onChange={change} ref={ref} />
  );
  const { rerender } = render(field());
  expect(screen.getByRole("button", { name: "增加" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "减少" })).toBeTruthy();
  const input = screen.getByRole("spinbutton");
  ref.current?.focus();
  expect(document.activeElement).toBe(input);
  labels.increase = "Tăng";
  labels.decrease = "Giảm";
  rerender(field());
  expect(screen.getByRole("button", { name: "Tăng" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Giảm" })).toBeTruthy();
  expect(document.activeElement).toBe(input);
  fireEvent.keyDown(input, { key: "ArrowUp", keyCode: 38 });
  expect(change).toHaveBeenLastCalledWith(3);
});
