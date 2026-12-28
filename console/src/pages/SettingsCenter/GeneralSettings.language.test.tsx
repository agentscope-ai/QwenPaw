import { screen, fireEvent, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders } from "@/test/common_setup";

const mocks = vi.hoisted(() => ({
  desktop: vi.fn(() => false),
  remember: vi.fn(),
  clear: vi.fn(),
  updateLanguage: vi.fn(),
  changeLanguage: vi.fn(),
}));

// The default pass-through stub omits Form.Item labels.
vi.mock("@agentscope-ai/design", async (original) => ({
  ...(await original<typeof import("@agentscope-ai/design")>()),
  Form: (await import("antd")).Form,
}));

vi.mock("@/api/modules/language", () => ({
  settingsApi: { updateLanguage: mocks.updateLanguage },
}));

vi.mock("@/tauri/backendRuntime", async (original) => ({
  ...(await original<typeof import("@/tauri/backendRuntime")>()),
  isTauriRuntime: mocks.desktop,
}));

vi.mock("@/tauri/closeWindowPreference", () => ({
  getRememberedCloseAction: async () => null,
  setRememberedCloseAction: mocks.remember,
  clearRememberedCloseAction: mocks.clear,
}));

vi.mock("@/hooks/useIsMobile", () => ({
  useIsMobile: () => true,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    i18n: {
      language: "en",
      resolvedLanguage: "en",
      changeLanguage: mocks.changeLanguage,
    },
    t: (key: string) => (key === "sidebar.settings.language" ? "语言" : key),
  }),
}));

import GeneralSettings from "./GeneralSettings";

describe("GeneralSettings language persistence", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.desktop.mockReturnValue(false);
    localStorage.removeItem("language");
  });

  it("uses vertical segmented controls on mobile widths", () => {
    const { container } = renderWithProviders(<GeneralSettings />);

    expect(container.querySelectorAll(".ant-segmented-vertical")).toHaveLength(
      3,
    );
  });

  it("keeps the palette editor in its own setting after the three display modes", () => {
    const { container } = renderWithProviders(<GeneralSettings />);
    const theme = container.querySelector('[data-mode="system"]');
    const entry = container.querySelector<HTMLButtonElement>(
      '[data-settings-open="theme"]',
    );
    expect(entry).toBeInTheDocument();
    const modes = theme?.closest("[data-setting-block]");
    const custom = entry?.closest("[data-setting-block]");
    expect(modes?.querySelectorAll("[data-mode]")).toHaveLength(3);
    expect(modes?.nextElementSibling).toBe(custom);
    expect(custom).toHaveTextContent("settingsCenter.customTheme");
    expect(custom?.querySelector("[data-mode]")).toBeNull();
    expect(entry).toHaveTextContent("common.edit");
    expect(entry).toHaveAccessibleName(
      "common.edit settingsCenter.customTheme",
    );
    expect(entry).toHaveAttribute("aria-haspopup", "dialog");
    expect(entry).toHaveTextContent("QwenPaw");
    fireEvent.click(entry!);
    expect(screen.getByText("settingsCenter.themeLiveHint")).toBeVisible();
    expect(document.querySelector('input[placeholder^="rgba"]')).toBeNull();
  });

  it("keeps the native close action conditional and supports returning to ask", async () => {
    const web = renderWithProviders(<GeneralSettings />);
    const name = "desktop.closeWindow.preference";
    expect(screen.queryByRole("combobox", { name })).toBeNull();
    web.unmount();
    mocks.desktop.mockReturnValue(true);
    renderWithProviders(<GeneralSettings />);
    const select = screen.getByRole("combobox", { name });
    fireEvent.mouseDown(select);
    fireEvent.click(await screen.findByText("desktop.closeWindow.keepRunning"));
    await waitFor(() =>
      expect(mocks.remember).toHaveBeenCalledWith("minimize-to-tray"),
    );
    fireEvent.mouseDown(select);
    fireEvent.click(
      await screen.findByText("desktop.closeWindow.askEveryTime"),
    );
    await waitFor(() => expect(mocks.clear).toHaveBeenCalledOnce());
  });

  it("names the language selector from its visible heading", () => {
    renderWithProviders(<GeneralSettings />);

    expect(screen.getByRole("combobox", { name: "语言" })).toBeInTheDocument();
  });

  it("surfaces a rejected remote write to the user", async () => {
    mocks.updateLanguage.mockRejectedValue(new Error("HTTP 400"));
    vi.spyOn(console, "error").mockImplementation(() => {});

    renderWithProviders(<GeneralSettings />);

    fireEvent.mouseDown(screen.getByRole("combobox", { name: "语言" }));
    fireEvent.click(await screen.findByText("Tiếng Việt"));

    expect(mocks.changeLanguage).toHaveBeenCalledWith("vi");
    expect(mocks.updateLanguage).toHaveBeenCalledWith("vi");
    // The selector still switched locally, so without this toast the
    // user has no way to learn the server kept the old preference.
    expect(localStorage.getItem("language")).toBe("vi");
    // Assert on the rendered notice rather than spying on a message
    // instance: the component takes message from App.useApp(), so a
    // spy on the statically imported one would miss it.
    await waitFor(() =>
      expect(
        screen.getByText("agentConfig.languageSaveFailed"),
      ).toBeInTheDocument(),
    );
  });
});
