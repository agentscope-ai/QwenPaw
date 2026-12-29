import { it, expect, vi } from "vitest";
import { screen, render, fireEvent } from "@testing-library/react";
import { InstallQueuePanel } from "./MarketPanel";
import type { InstallQueueItem } from "./useMarketInstall";

vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({ t: (key: string) => key }),
}));
const task: InstallQueueItem = {
  id: "one",
  target: "workspace",
  agentId: "first",
  status: "installing",
  message: "",
  result: {
    source: "github",
    slug: "sample",
    source_url: "https://example.org",
    version: "2.0",
    name: "Sample",
    description: null,
    author: null,
    icon_url: null,
    stats: null,
  },
};
function fixture() {
  const props = {
    docked: true,
    reveal: undefined,
    onCancel: vi.fn(),
    onRetry: vi.fn(),
    onClearCompleted: vi.fn(),
  };
  const view = render(<InstallQueuePanel {...props} queue={[task]} />);
  return {
    ...props,
    change: (...queue: InstallQueueItem[]) =>
      view.rerender(<InstallQueuePanel {...props} queue={queue} />),
  };
}
const toggle = () =>
  screen.getByRole("button", { name: /market.installQueue/ });
it("keeps the active queue compact, scopes Escape and restores focus", () => {
  fixture();
  expect(toggle()).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle());
  fireEvent.click(screen.getByRole("button", { name: /Sample.*workspace/ }));
  expect(screen.getByText(/2.0/)).toBeVisible();
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(screen.getByText(/2.0/)).toBeVisible();
  fireEvent.keyDown(screen.getByText("Sample"), { key: "Escape" });
  expect(screen.queryByText(/2.0/)).not.toBeInTheDocument();
  expect(toggle()).toHaveAttribute("aria-expanded", "true");
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(toggle()).toHaveFocus();
  expect(toggle()).toHaveAttribute("aria-expanded", "false");
});
it("opens on failure without stealing focus and respects explicit collapse", () => {
  const { change, onRetry } = fixture();
  toggle().focus();
  const failed = {
    ...task,
    status: "failed" as const,
    message: "__TIMED_OUT__",
  };
  change(failed);
  expect(toggle()).toHaveFocus();
  expect(screen.getByText("market.queueMsg.timedOut")).toBeVisible();
  fireEvent.click(screen.getByText("market.retry"));
  expect(onRetry).toHaveBeenCalledWith("one");
  fireEvent.click(toggle());
  change(task);
  change(failed);
  expect(toggle()).toHaveAttribute("aria-expanded", "false");
});
it("allows cancellation while queued, never during an active pool import", () => {
  const { change, onCancel } = fixture();
  const pool = { ...task, target: "pool" as const };
  change({ ...pool, status: "queued" });
  fireEvent.click(toggle());
  fireEvent.click(screen.getByRole("button", { name: /common.cancel/ }));
  expect(onCancel).toHaveBeenCalledWith(task.id);
  change(pool);
  expect(
    screen.queryByRole("button", { name: /common.cancel/ }),
  ).not.toBeInTheDocument();
  expect(screen.getByText("market.importing")).toBeVisible();
});

it("distinguishes missing Web Locks from temporary contention", () => {
  const { change } = fixture();
  change({ ...task, status: "failed", message: "__NO_WEB_LOCKS__" });
  expect(screen.getByText("market.webLocksUnavailable")).toBeVisible();
  change({
    ...task,
    status: "unverified",
    message: "__NO_WEB_LOCKS__",
    resumeTaskId: "existing",
  });
  expect(screen.getByText("market.webLocksUnavailable")).toBeVisible();
  expect(screen.getByText("market.checkStatus")).toBeVisible();
  change({ ...task, status: "failed", message: "__GUARD__" });
  expect(screen.getByText("market.guardUnavailable")).toBeVisible();
  expect(screen.queryByText("market.webLocksUnavailable")).toBeNull();
});
