import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { copyText } from "@/utils/clipboard";
import { CopyableValue } from "./CopyableValue";
vi.mock("@/utils/clipboard", () => ({ copyText: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));
it("copies the full path, exposes a failed attempt and retries in place", async () => {
  const path = "team/demo\\folder/local";
  const write = vi
    .mocked(copyText)
    .mockRejectedValueOnce(new Error("blocked"))
    .mockResolvedValueOnce();
  const { rerender } = render(<CopyableValue label="Workspace" value={path} />);
  const button = screen.getByRole("button", {
    name: "common.copy · Workspace",
  });
  fireEvent.click(button);
  expect(await screen.findByText("common.copyFailed")).toBeVisible();
  fireEvent.click(button);
  await waitFor(() =>
    expect(button).toHaveAttribute("data-copy-state", "copied"),
  );
  expect(write.mock.calls).toEqual([[path], [path]]);
  rerender(<CopyableValue label="Workspace" value="another" />);
  expect(screen.getByRole("button")).toHaveAttribute("data-copy-state", "idle");
});
