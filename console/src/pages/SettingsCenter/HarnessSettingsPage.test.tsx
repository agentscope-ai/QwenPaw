import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { harnessApi } from "@/api/modules/harness";
import {
  harnessRegistry,
  type HarnessBackendDescriptor,
} from "@/plugins/harnesses";
import { renderWithProviders } from "@/test/common_setup";
import HarnessSettingsPage from "./HarnessSettingsPage";

vi.mock("@agentscope-ai/design", async (original) => ({
  ...(await original<typeof import("@agentscope-ai/design")>()),
  Form: (await import("antd")).Form,
  Input: (await import("antd")).Input,
}));

const binary = {
  name: "binary",
  type: "text" as const,
  label: "Executable",
  required: false,
};
const harnesses: HarnessBackendDescriptor[] = [
  "qwenpaw",
  "first",
  "second",
].map((id) => ({
  id,
  label: id,
  plugin_id: id === "qwenpaw" ? null : id,
  status: "available",
  capabilities: {},
  config_fields: id === "qwenpaw" ? [] : [binary],
}));

afterEach(() => {
  vi.restoreAllMocks();
  harnessRegistry.syncCatalog([]);
});

describe("Harness settings", () => {
  it("keeps drafts on harness switch and saves or clears only the selected device field", async () => {
    harnessRegistry.syncCatalog(harnesses);
    vi.spyOn(harnessRegistry, "refreshCatalog").mockResolvedValue();
    const load = vi.spyOn(harnessApi, "deviceSettings").mockResolvedValue({
      fields: [binary],
      settings: { binary: "/device/initial" },
    });
    vi.spyOn(harnessApi, "status").mockResolvedValue({
      installed: true,
      authenticated: true,
    });
    const save = vi
      .spyOn(harnessApi, "saveDeviceSettings")
      .mockRejectedValueOnce(
        new Error(JSON.stringify({ detail: { code: "plugin_busy" } })),
      )
      .mockResolvedValue({ ok: true });
    renderWithProviders(<HarnessSettingsPage />, {
      initialEntries: ["/settings/harness?harness=second"],
    });
    const input = await screen.findByRole("textbox");
    expect(load).toHaveBeenCalledTimes(1);
    expect(load.mock.calls[0][0]).toBe("second");
    fireEvent.change(input, { target: { value: "/custom" } });
    fireEvent.click(screen.getByRole("button", { name: /first/ }));
    expect(await screen.findByRole("textbox")).toHaveValue("/device/initial");
    fireEvent.click(screen.getByRole("button", { name: /second/ }));
    expect(await screen.findByRole("textbox")).toHaveValue("/custom");
    fireEvent.click(
      await screen.findByRole("button", { name: /common\.save$/ }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "harnessSettings.busy",
    );
    fireEvent.click(
      await screen.findByRole("button", { name: /common\.save$/ }),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /common\.save$/ }),
      ).toBeDisabled(),
    );
    expect(save).toHaveBeenLastCalledWith("second", { binary: "/custom" });
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "" } });
    fireEvent.click(
      await screen.findByRole("button", { name: /common\.save$/ }),
    );
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith("second", { binary: null }),
    );
  });
  it("routes the built-in harness to models and new harnesses to the official Harness category", async () => {
    harnessRegistry.syncCatalog([harnesses[0]]);
    vi.spyOn(harnessRegistry, "refreshCatalog").mockResolvedValue();
    const load = vi.spyOn(harnessApi, "deviceSettings");
    renderWithProviders(<HarnessSettingsPage />);
    expect(screen.getByRole("link", { name: "nav.models" })).toHaveAttribute(
      "href",
      "/settings/models",
    );
    expect(
      screen.getByRole("link", { name: "harnessSettings.add" }),
    ).toHaveAttribute("href", "/market?tab=plugins&view=official&category=harness");
    expect(load).not.toHaveBeenCalled();
  });
});
