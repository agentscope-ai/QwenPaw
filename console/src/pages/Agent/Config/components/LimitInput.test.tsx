import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LimitInput } from "./LimitInput";
import { RatioControl } from "./RuntimeVisuals";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
it("keeps file retention separate from the history sentinel", () => {
  const changed = vi.fn();
  render(
    <LimitInput kind="files" value={30} onChange={changed} label="Files" />,
  );
  const field = screen.getByRole("combobox", { name: "Files" });
  for (const value of ["0", "366", "-1", "1.1"])
    fireEvent.change(field, { target: { value } });
  expect(changed).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "365" } });
  expect(changed).toHaveBeenCalledWith(365);
});
it("retains an unlimited token budget until an actual edit", () => {
  const changed = vi.fn();
  render(
    <LimitInput kind="tokens" label="Tokens" value={-1} onChange={changed} />,
  );
  const field = screen.getByRole("combobox", { name: "Tokens" });
  expect(field).toHaveValue("runtimeDesign.unlimited");
  fireEvent.focus(field);
  fireEvent.blur(field);
  expect(changed).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "16,384" } });
  expect(changed).toHaveBeenCalledWith(16384);
});
it("renders percentages without changing the stored ratio on mount", () => {
  const changed = vi.fn();
  render(
    <RatioControl
      label="Threshold"
      value={0.75}
      onChange={changed}
      min={10}
      max={90}
    />,
  );
  expect(screen.getByRole("slider")).toHaveAttribute("aria-valuenow", "75");
  const field = screen.getByRole("spinbutton");
  expect(field).toHaveValue("75");
  expect(changed).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "70" } });
  expect(changed).toHaveBeenCalledWith(0.7);
});
