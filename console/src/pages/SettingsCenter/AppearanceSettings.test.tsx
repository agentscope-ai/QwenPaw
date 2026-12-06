import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App } from "antd";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_WELCOME_APPEARANCE,
  DEFAULT_WELCOME_LAYOUT,
  welcomeAppearanceApi,
} from "@/api/modules/welcomeAppearance";
import { ThemeProvider, useTheme } from "@/contexts/ThemeContext";
import { useWelcomeAvatar } from "@/stores/localAvatarStore";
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

function ChangePreviewTheme() {
  const { setThemeMode } = useTheme();
  return <button onClick={() => setThemeMode("dark")}>Switch to dark</button>;
}

describe("AppearanceSettings", () => {
  beforeEach(() => {
    useWelcomeAvatar.setState({ selected: null, images: {} });
    load.mockReset().mockResolvedValue(DEFAULT_WELCOME_APPEARANCE);
    save.mockReset().mockImplementation(async (appearance) => appearance);
  });

  it("previews the selected welcome avatar", async () => {
    useWelcomeAvatar.setState({
      selected: "welcome-image",
      images: { "welcome-image": "blob:welcome-image" },
    });
    const { container } = renderSettings();
    await screen.findByRole("heading", { name: "chat.greeting" });
    expect(
      container.querySelector('img[src="blob:welcome-image"]'),
    ).toBeVisible();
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
        prompts: null,
        layout: null,
        background: null,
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

  it("previews one prompt per line, saves normalized prompts, and restores defaults", async () => {
    const { unmount } = renderSettings();
    const prompts = await screen.findByRole("textbox", {
      name: "settingsCenter.appearance.prompts",
    });
    const saveButton = screen.getByRole("button", { name: "common.save" });
    fireEvent.change(prompts, {
      target: {
        value: "  Summarize the notes  \n\nPlan my week\nPlan my week",
      },
    });
    expect(
      screen.getByRole("button", { name: "Summarize the notes" }),
    ).toBeDisabled();
    expect(
      screen.getAllByRole("button", { name: "Plan my week" }),
    ).toHaveLength(1);
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(saveButton);
    const saved = {
      ...DEFAULT_WELCOME_APPEARANCE,
      prompts: ["Summarize the notes", "Plan my week"],
    };
    await waitFor(() => expect(save).toHaveBeenCalledWith(saved));
    await waitFor(() =>
      expect(prompts).toHaveValue("Summarize the notes\nPlan my week"),
    );
    unmount();

    load.mockResolvedValueOnce(saved);
    renderSettings();
    expect(
      await screen.findByRole("button", { name: "Plan my week" }),
    ).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", {
        name: "settingsCenter.appearance.reset",
      }),
    );
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith(DEFAULT_WELCOME_APPEARANCE),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Plan my week" }),
      ).not.toBeInTheDocument(),
    );
  });

  it.each(["a\nb\nc\nd\ne\nf\ng", "🙂".repeat(161)])(
    "prevents saving prompt input beyond the configured limits",
    async (value) => {
      renderSettings();
      const prompts = await screen.findByRole("textbox", {
        name: "settingsCenter.appearance.prompts",
      });
      fireEvent.change(prompts, { target: { value } });
      expect(prompts).toHaveAttribute("aria-invalid", "true");
      expect(
        screen.getByRole("button", { name: "common.save" }),
      ).toBeDisabled();
      expect(save).not.toHaveBeenCalled();
    },
  );

  it("previews saved layout and hides the avatar until defaults are restored", async () => {
    const layout = {
      ...DEFAULT_WELCOME_LAYOUT,
      avatar_size: "small" as const,
      alignment: "left" as const,
      stacking: "beside" as const,
      greeting_size: "large" as const,
      spacing: "compact" as const,
    };
    load.mockResolvedValueOnce({ ...DEFAULT_WELCOME_APPEARANCE, layout });
    const { container } = renderSettings();
    const heading = await screen.findByRole("heading", {
      name: "chat.greeting",
    });
    const preview = heading.closest("[data-align]");
    expect(preview).toHaveAttribute("data-align", "left");
    expect(preview).toHaveAttribute("data-stack", "beside");
    expect(preview).toHaveAttribute("data-spacing", "compact");
    expect(preview).toHaveAttribute("data-greeting-size", "large");
    expect(
      container.querySelector('[data-size="small"] img'),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("checkbox", {
        name: "settingsCenter.appearance.showAvatar",
      }),
    );
    expect(container.querySelector("img")).not.toBeInTheDocument();
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "common.save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith({
        ...DEFAULT_WELCOME_APPEARANCE,
        layout: { ...layout, show_avatar: false },
      }),
    );
    const reset = screen.getByRole("button", {
      name: "settingsCenter.appearance.reset",
    });
    await waitFor(() => expect(reset).toBeEnabled());
    fireEvent.click(reset);
    await waitFor(() =>
      expect(preview).toHaveAttribute("data-align", "center"),
    );
    expect(
      container.querySelector('[data-size="medium"] img'),
    ).toBeInTheDocument();
  });

  it("previews and saves separate background presets and restores plain", async () => {
    localStorage.setItem("qwenpaw-theme", "light");
    try {
      load.mockResolvedValueOnce({
        ...DEFAULT_WELCOME_APPEARANCE,
        background: { light: "tint", dark: "plain" },
      });
      render(
        <ThemeProvider syncRemote={false}>
          <App>
            <ChangePreviewTheme />
            <AppearanceSettings />
          </App>
        </ThemeProvider>,
      );
      const heading = await screen.findByRole("heading", {
        name: "chat.greeting",
      });
      const preview = heading.closest("[data-align]");
      expect(preview).toHaveAttribute("data-background", "tint");
      const darkMode = screen.getByRole("combobox", {
        name: "settingsCenter.appearance.backgroundModes.dark",
      });
      fireEvent.mouseDown(darkMode);
      fireEvent.click(
        await screen.findByText(
          "settingsCenter.appearance.backgroundStyles.gradient",
        ),
      );
      expect(preview).toHaveAttribute("data-background", "tint");
      fireEvent.click(screen.getByRole("button", { name: "Switch to dark" }));
      expect(preview).toHaveAttribute("data-background", "gradient");
      expect(save).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "common.save" }));
      await waitFor(() =>
        expect(save).toHaveBeenCalledWith({
          ...DEFAULT_WELCOME_APPEARANCE,
          background: { light: "tint", dark: "gradient" },
        }),
      );
      const reset = screen.getByRole("button", {
        name: "settingsCenter.appearance.reset",
      });
      await waitFor(() => expect(reset).toBeEnabled());
      fireEvent.click(reset);
      await waitFor(() =>
        expect(preview).not.toHaveAttribute("data-background"),
      );
      expect(save).toHaveBeenLastCalledWith(DEFAULT_WELCOME_APPEARANCE);
    } finally {
      localStorage.removeItem("qwenpaw-theme");
    }
  });

  it("previews, saves and reloads a custom background color", async () => {
    localStorage.setItem("qwenpaw-theme", "light");
    try {
      const { unmount } = renderSettings();
      const mode = await screen.findByRole("combobox", {
        name: "settingsCenter.appearance.backgroundModes.light",
      });
      fireEvent.mouseDown(mode);
      fireEvent.click(
        await screen.findByText(
          "settingsCenter.appearance.backgroundStyles.custom",
        ),
      );
      const colorLabel = "settingsCenter.appearance.backgroundColors.light";
      const color = screen.getByLabelText(colorLabel);
      fireEvent.change(color, { target: { value: "#123abc" } });
      const preview = screen
        .getByRole("heading", { name: "chat.greeting" })
        .closest<HTMLElement>("[data-align]");
      expect(preview).toHaveAttribute("data-background", "custom");
      expect(
        preview?.style.getPropertyValue("--welcome-background-color"),
      ).toBe("#123abc");
      expect(save).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "common.save" }));
      const saved = {
        ...DEFAULT_WELCOME_APPEARANCE,
        background: { light: "#123abc", dark: "plain" } as const,
      };
      await waitFor(() => expect(save).toHaveBeenCalledWith(saved));
      unmount();
      load.mockResolvedValueOnce(saved);
      renderSettings();
      expect(await screen.findByLabelText(colorLabel)).toHaveValue("#123abc");
    } finally {
      localStorage.removeItem("qwenpaw-theme");
    }
  });

  it("allows retrying a failed load without overwriting the existing text", async () => {
    load.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
      greeting: "Existing greeting",
      description: null,
      prompts: null,
      layout: null,
      background: null,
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
