// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PawAppAccessGate } from "./PawAppAccessGate";

const mocks = vi.hoisted(() => ({
  prepare: vi.fn(),
  check: vi.fn(),
  load: vi.fn(),
  StartingError: class extends Error {},
  token: "user-a",
}));
vi.mock("./pawapp-sdk/browserSession", () => ({
  prepareBrowserSession: mocks.prepare,
}));
vi.mock("../api/config", () => ({ getApiToken: () => mocks.token }));
vi.mock("./usePluginLoader", () => ({
  checkPawAppFrontend: mocks.check,
  loadPawApp: mocks.load,
  PawAppStartingError: mocks.StartingError,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (s: string) => s }),
}));
vi.mock("antd", () => ({
  Spin: () => <span>preparing</span>,
  Alert: ({ message }: { message: string }) => <span>{message}</span>,
  Button: ({ children }: { children: React.ReactNode }) => (
    <button>{children}</button>
  ),
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  mocks.prepare.mockReset();
  mocks.check.mockReset();
  mocks.load.mockReset();
  mocks.token = "user-a";
});

describe("PawApp mount authentication", () => {
  it("waits for a starting PawApp and mounts it without refreshing", async () => {
    vi.useFakeTimers();
    mocks.prepare.mockResolvedValue(900);
    mocks.check.mockRejectedValue(
      new mocks.StartingError("not discovered yet"),
    );

    await act(async () => {
      render(
        <PawAppAccessGate appId="my_app" entryPage="/apps/my_app">
          <span>app content</span>
        </PawAppAccessGate>,
      );
    });
    expect(screen.getByText("appCenter.appStarting")).toBeTruthy();
    expect(screen.queryByText("app content")).toBeNull();
    expect(mocks.prepare).not.toHaveBeenCalled();
    expect(mocks.load).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(220_000);
    });
    expect(screen.getByText("appCenter.appStarting")).toBeTruthy();
    mocks.check.mockResolvedValue(undefined);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(screen.getByText("app content")).toBeTruthy();
    expect(mocks.load).toHaveBeenLastCalledWith("my_app", "/apps/my_app");
    expect(mocks.prepare).toHaveBeenCalledTimes(1);
    expect(mocks.prepare).toHaveBeenCalledBefore(mocks.load);
  });

  it("waits before mounting iframe content and renews while mounted", async () => {
    vi.useFakeTimers();
    let resolve!: (seconds: number) => void;
    mocks.prepare.mockReturnValueOnce(
      new Promise<number>((done) => {
        resolve = done;
      }),
    );
    mocks.prepare.mockResolvedValue(900);
    render(
      <PawAppAccessGate appId="my_app">
        <span>app content</span>
      </PawAppAccessGate>,
    );
    expect(screen.queryByText("app content")).toBeNull();
    await act(async () => {
      resolve(900);
    });
    expect(screen.getByText("app content")).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(840000);
    });
    expect(mocks.prepare).toHaveBeenCalledTimes(2);
  });

  it("unmounts old content on account change until reauthorized", async () => {
    mocks.prepare.mockResolvedValueOnce(null);
    await act(async () => {
      render(
        <PawAppAccessGate appId="my_app">
          <span>app content</span>
        </PawAppAccessGate>,
      );
    });
    expect(screen.getByText("app content")).toBeTruthy();
    mocks.prepare.mockReturnValue(new Promise(() => {}));
    await act(async () => {
      mocks.token = "user-b";
      window.dispatchEvent(new Event("qwenpaw:auth-changed"));
    });
    expect(screen.queryByText("app content")).toBeNull();
  });
});
