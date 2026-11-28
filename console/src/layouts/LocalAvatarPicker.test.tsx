import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterAll, beforeEach, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import type { ReactNode } from "react";
import LocalAvatarPicker from "./LocalAvatarPicker";
import { avatarApi, welcomeAvatarApi } from "../api/modules/avatars";
import { useLocalAvatar, useWelcomeAvatar } from "../stores/localAvatarStore";
vi.hoisted(() => vi.stubEnv("BASE_URL", "/qwenpaw/"));
afterAll(() => vi.unstubAllEnvs());

vi.mock("../api/modules/avatars", () => ({
  avatarApi: {
    get: vi.fn(),
    select: vi.fn(),
    upload: vi.fn(),
    image: vi.fn(),
  },
  welcomeAvatarApi: {
    get: vi.fn(),
    select: vi.fn(),
    upload: vi.fn(),
    image: vi.fn(),
  },
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../components/interaction/SharedModal", () => ({
  SharedModal: ({ open, children }: { open: boolean; children: ReactNode }) =>
    open ? <div role="dialog">{children}</div> : null,
}));
beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:gif");
  URL.revokeObjectURL = vi.fn();
  vi.clearAllMocks();
  useLocalAvatar.getState().reset();
  useWelcomeAvatar.getState().reset();
  vi.mocked(avatarApi.get).mockResolvedValue({ selected: null, history: [] });
  const history = [{ id: "gif", mime: "image/gif", created_at: "2026-09-22" }];
  vi.mocked(avatarApi.upload).mockResolvedValue({ selected: "gif", history });
  vi.mocked(avatarApi.select).mockResolvedValue({ selected: null, history });
  vi.mocked(avatarApi.image).mockResolvedValue(new Blob(["GIF89a"]));
});
it("keeps uploaded GIF bytes instead of flattening animation through canvas", async () => {
  const gif = readFileSync("public/qwenpaw-avatar.gif");
  const view = render(<LocalAvatarPicker />);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "sidebar.changeAvatar" }));
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "sidebar.uploadAvatar" }),
    ).toBeEnabled(),
  );
  expect(
    screen
      .getByRole("button", { name: "sidebar.defaultAvatar" })
      .querySelector("img"),
  ).toHaveAttribute("src", "/qwenpaw/qwenpaw-avatar.gif");
  const file = new File([gif], "mascot.gif", { type: "image/gif" });
  fireEvent.change(view.container.querySelector('input[type="file"]')!, {
    target: { files: [file] },
  });
  await waitFor(() => expect(useLocalAvatar.getState().selected).toBe("gif"));
  expect(avatarApi.upload).toHaveBeenCalledWith(file);
  fireEvent.click(
    screen.getByRole("button", { name: "sidebar.defaultAvatar" }),
  );
  await waitFor(() => expect(useLocalAvatar.getState().selected).toBeNull());
  expect(useLocalAvatar.getState().history).toHaveLength(1);
});

it("uses the welcome avatar history and leaves the sidebar avatar alone", async () => {
  const history = [
    { id: "saved", mime: "image/gif", created_at: "2026-11-29" },
  ];
  vi.mocked(welcomeAvatarApi.get).mockResolvedValue({
    selected: null,
    history,
  });
  vi.mocked(welcomeAvatarApi.select).mockResolvedValue({
    selected: "saved",
    history,
  });
  vi.mocked(welcomeAvatarApi.image).mockResolvedValue(new Blob(["GIF89a"]));
  useLocalAvatar.setState({ selected: "sidebar" });

  render(<LocalAvatarPicker welcome />);
  fireEvent.click(
    screen.getByRole("button", {
      name: "settingsCenter.appearance.changeAvatar",
    }),
  );
  const saved = await screen.findByRole("button", {
    name: "sidebar.historyAvatar",
  });
  await waitFor(() => expect(saved).toBeEnabled());
  expect(
    screen
      .getByRole("button", { name: "sidebar.defaultAvatar" })
      .querySelector("img"),
  ).toHaveAttribute("src", "/qwenpaw/qwenpaw.png");

  fireEvent.click(saved);
  await waitFor(() => expect(saved).toHaveAttribute("aria-pressed", "true"));
  expect(welcomeAvatarApi.select).toHaveBeenCalledWith("saved");
  expect(avatarApi.select).not.toHaveBeenCalled();
  expect(useLocalAvatar.getState().selected).toBe("sidebar");
});
