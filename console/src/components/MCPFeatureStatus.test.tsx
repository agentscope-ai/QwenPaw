import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { request } from "@/api/request";
import { MCPFeatureStatus } from "./MCPFeatureStatus";
const modal = vi.hoisted(() => ({ confirm: vi.fn() }));
vi.mock("@/api/request", () => ({ request: vi.fn() }));
vi.mock("@/hooks/useAppMessage", () => ({ useAppMessage: () => ({ modal }) }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));
function show() {
  return render(
    <MemoryRouter>
      <MCPFeatureStatus acp agentId="sample" />
    </MemoryRouter>,
  );
}
describe("ACP dependency notice", () => {
  it.each(["not_installed", "failed", "disabled"])(
    "shows one inline action for %s without opening a dialog",
    async (status) => {
      vi.mocked(request).mockResolvedValueOnce({
        available: false,
        status,
        diagnostics: [],
      });
      show();
      expect(await screen.findByText("mcp.plugin." + status)).toBeVisible();
      expect(
        screen.getByRole("button", { name: "mcpFeature.openOfficial" }),
      ).toBeEnabled();
      expect(modal.confirm).not.toHaveBeenCalled();
    },
  );
  it("rechecks a failed read without recommending installation", async () => {
    vi.mocked(request)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        available: true,
        status: "active",
        diagnostics: [],
      });
    show();
    const retry = await screen.findByRole("button", { name: "common.retry" });
    expect(screen.queryByText("mcpFeature.openOfficial")).toBeNull();
    fireEvent.click(retry);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(modal.confirm).not.toHaveBeenCalled();
  });
});
