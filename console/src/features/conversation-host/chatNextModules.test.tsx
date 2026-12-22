import { render, screen } from "@testing-library/react";
import { Suspense } from "react";
import { expect, it, vi } from "vitest";
import { moduleRegistry } from "../../plugins/moduleRegistry";
import { nextPage } from "./chatNextModules";

vi.mock("../../pages/ChatNext/index", () => ({
  default: () => <div>built-in</div>,
}));

const page = (
  <Suspense fallback="loading">
    <nextPage.Page target={{ kind: "new", agentId: "A", draftId: "draft" }} />
  </Suspense>
);

it("renders a preloaded page synchronously and honors a plugin at mount", async () => {
  nextPage.preload();
  await vi.dynamicImportSettled();
  const view = render(page);
  expect(screen.getByText("built-in")).toBeVisible();
  view.unmount();

  const lookup = vi
    .spyOn(moduleRegistry, "getOptional")
    .mockImplementation((key, name) =>
      key === "ChatNext/index" && name === "default"
        ? () => <div>plugin</div>
        : undefined,
    );
  try {
    render(page);
    expect(await screen.findByText("plugin")).toBeVisible();
  } finally {
    lookup.mockRestore();
  }
});
