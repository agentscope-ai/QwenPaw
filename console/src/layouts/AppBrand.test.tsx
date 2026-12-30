// @vitest-environment jsdom
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  getVersion: vi.fn(),
}));

const markdownChunk = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  return { pending, resolve, requested: vi.fn() };
});
vi.mock("./AppBrandMarkdown", async (original) => {
  markdownChunk.requested();
  await markdownChunk.pending;
  return original();
});

vi.mock("react-i18next", () => ({
  initReactI18next: { type: "3rdParty", init: vi.fn() },
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) =>
      typeof fallback === "string" ? fallback : key,
    i18n: { language: "en" },
  }),
}));

vi.mock("../api/modules/root", () => ({
  rootApi: { getVersion: mocks.getVersion },
}));

vi.mock("../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));

vi.mock("../contexts/DesktopUpdateContext", () => ({
  useDesktopUpdate: () => ({
    phase: "idle",
    isBackground: false,
    hasUpdate: false,
    supportsLaterInstall: false,
    version: "",
    body: "",
    downloaded: 0,
    total: null,
    error: null,
    installDownloaded: vi.fn(),
    startBackgroundDownload: vi.fn(),
    startInstall: vi.fn(),
  }),
}));

vi.mock("../plugins/registry/Slot", () => ({
  Slot: ({ children }: { children: ReactNode }) => children,
}));

vi.mock("../tauri/backendRuntime", () => ({
  isDesktopApp: () => false,
}));

import AppBrand from "./AppBrand";

describe("AppBrand", () => {
  beforeEach(() => {
    mocks.getVersion.mockReset().mockResolvedValue({ version: "1.0.0" });
    const oldRelease = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce({
          json: () =>
            Promise.resolve({
              info: { version: "2.0.0" },
              releases: {
                "2.0.0": [{ upload_time_iso_8601: oldRelease }],
              },
            }),
        })
        .mockResolvedValue({ ok: false }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps the shared logo, version, action, and update reminder together", async () => {
    userEvent.setup();
    const writeText = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockResolvedValue();
    render(<AppBrand action={<button type="button">Collapse</button>} />);

    expect(screen.getByRole("img", { name: "QwenPaw" })).toHaveAttribute(
      "src",
      "/logo-light.svg",
    );
    expect(screen.getByRole("button", { name: "Collapse" })).toBeVisible();
    const version = await screen.findByText("v1.0.0");
    await waitFor(() => {
      expect(document.querySelector(".ant-badge-dot")).toBeInTheDocument();
    });

    expect(markdownChunk.requested).not.toHaveBeenCalled();
    const notes =
      "### How to update QwenPaw\n\n```sh\npip install qwenpaw --upgrade\n```\n\n[Release notes](https://example.com/releases)\n\n$E=mc^2$";
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true,
      text: async () => notes,
    } as Response);
    fireEvent.click(version);

    expect(await screen.findByText("Version 2.0.0")).toBeVisible();
    await waitFor(() => expect(markdownChunk.requested).toHaveBeenCalledOnce());
    expect(
      screen.getByText(
        (_, node) =>
          node?.childElementCount === 0 && node.textContent === notes,
      ),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    await act(async () => markdownChunk.resolve());
    fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith("pip install qwenpaw --upgrade"),
    );
    expect(screen.getByRole("link", { name: "Release notes" })).toHaveAttribute(
      "href",
      "https://example.com/releases",
    );
    expect(document.querySelector(".katex")).toBeInTheDocument();
  });

  it("uses a provided sidebar version without requesting it again", async () => {
    render(<AppBrand version="1.2.3" />);

    expect(await screen.findByText("v1.2.3")).toBeVisible();
    expect(mocks.getVersion).not.toHaveBeenCalled();
  });

  it("stays mounted while its sidebar presentation is hidden", async () => {
    const { container, rerender } = render(<AppBrand version="1.2.3" />);

    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    rerender(<AppBrand hidden version="1.2.3" />);

    expect(
      container.querySelector('img[alt="QwenPaw"]')?.closest("div"),
    ).toHaveAttribute("hidden");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
