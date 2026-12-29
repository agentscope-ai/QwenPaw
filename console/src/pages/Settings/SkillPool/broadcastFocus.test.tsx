import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { focusBroadcastOrigin } from "./broadcastFocus";

it("restores the matching menu, falls back on removal and respects moved focus", () => {
  const view = (visible: boolean) => (
    <>
      <button data-pool-actions="">Pool actions</button>
      <button data-skill-trigger="other" aria-label="Other" />
      <button
        data-skill-trigger="demo"
        role="checkbox"
        aria-checked="false"
        aria-label="demo"
      />
      {visible && (
        <button data-skill-trigger="demo" aria-label="Actions · demo" />
      )}
    </>
  );
  const { container, rerender } = render(view(true));
  const menu = screen.getByLabelText("Actions · demo");
  focusBroadcastOrigin(container, null);
  expect(screen.getByText("Pool actions")).toHaveFocus();
  screen.getByText("Pool actions").blur();
  focusBroadcastOrigin(container, "demo");
  expect(menu).toHaveFocus();
  rerender(view(false));
  focusBroadcastOrigin(container, "demo");
  expect(screen.getByText("Pool actions")).toHaveFocus();
  focusBroadcastOrigin(container, "other");
  expect(screen.getByText("Pool actions")).toHaveFocus();
});
