import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App } from "antd";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_WELCOME_APPEARANCE,
  welcomeAppearanceApi,
} from "@/api/modules/welcomeAppearance";
import AppearanceSettings from "./AppearanceSettings";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const load = vi.spyOn(welcomeAppearanceApi, "get");
const save = vi.spyOn(welcomeAppearanceApi, "put");
const renderSettings = () =>
  render(
    <App>
      <AppearanceSettings />
    </App>,
  );

describe("AppearanceSettings", () => {
  beforeEach(() => {
    load.mockReset().mockResolvedValue(DEFAULT_WELCOME_APPEARANCE);
    save.mockReset().mockImplementation(async (appearance) => appearance);
  });

  it("previews draft text, saves only on submit, and restores defaults", async () => {
    renderSettings();
    const heading = await screen.findByRole("textbox", {
      name: "settingsCenter.appearance.greeting",
    });
    expect(
      screen.getByRole("heading", { name: "chat.greeting" }),
    ).toBeVisible();

    fireEvent.change(heading, { target: { value: "Hello from this Console" } });
    expect(
      screen.getByRole("heading", { name: "Hello from this Console" }),
    ).toBeVisible();
    expect(save).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "common.save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith({
        greeting: "Hello from this Console",
        description: null,
      }),
    );
    const reset = screen.getByRole("button", {
      name: "settingsCenter.appearance.reset",
    });
    await waitFor(() => expect(reset).toBeEnabled());
    fireEvent.click(reset);
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith(DEFAULT_WELCOME_APPEARANCE),
    );
    expect(
      await screen.findByRole("heading", { name: "chat.greeting" }),
    ).toBeVisible();
    expect(heading).toHaveValue("");
  });

  it("allows retrying a failed load without overwriting the existing text", async () => {
    load.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
      greeting: "Existing greeting",
      description: null,
    });
    renderSettings();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "settingsCenter.appearance.loadFailed",
    );
    expect(
      screen.queryByRole("button", { name: "common.save" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
    expect(
      await screen.findByRole("heading", { name: "Existing greeting" }),
    ).toBeVisible();
    expect(save).not.toHaveBeenCalled();
  });
});
