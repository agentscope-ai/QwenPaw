import { afterEach, describe, expect, it, vi } from "vitest";
import { authApi } from "../../../api/modules/auth";
import { hubApi } from "../../../api/modules/hub";
import { readAttempt, runScope, withRunLock, writeAttempt } from "./runGuard";

vi.mock("../../../api/config", () => ({ getApiBaseUrl: () => "/demo" }));
vi.mock("../../../api/modules/auth", () => ({
  authApi: { getStatus: vi.fn(), getCurrentUser: vi.fn() },
}));
vi.mock("../../../api/modules/hub", () => ({ hubApi: { me: vi.fn() } }));

describe("manual execution guard", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  it("separates local, authenticated and hub owners and agent IDs", async () => {
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: false,
      has_users: false,
    });
    const local = await runScope("A");
    expect(await runScope("B")).not.toBe(local);
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: true,
    });
    vi.mocked(authApi.getCurrentUser).mockResolvedValue({
      valid: true,
      username: "demo",
    });
    const signed = await runScope("A");
    expect(signed).not.toBe(local);
    vi.mocked(authApi.getStatus).mockResolvedValue({
      enabled: true,
      has_users: true,
      mode: "hub",
    });
    vi.mocked(hubApi.me).mockResolvedValue({
      user_id: "demo",
      username: "demo",
      role: "user",
      disabled: false,
      created_at: "",
      updated_at: "",
    });
    expect(await runScope("A")).not.toBe(signed);
  });
  it("does not queue a second execution when another tab owns the lock", async () => {
    const send = vi.fn();
    vi.stubGlobal("navigator", {
      locks: {
        request: vi.fn((_key, options, callback) => {
          expect(options.ifAvailable).toBe(true);
          return callback(null);
        }),
      },
    });
    expect(await withRunLock("demo", send, () => false)).toBe(false);
    expect(send).not.toHaveBeenCalled();
  });
  it("keeps a timestamp only and handles blocked storage", () => {
    const key = "test:run";
    expect(writeAttempt(key, 123)).toBe(true);
    expect(readAttempt(key)).toBe(123);
    expect(writeAttempt(key)).toBe(true);
    expect(readAttempt(key)).toBeUndefined();
    vi.spyOn(localStorage, "setItem").mockImplementation(() => {
      throw new Error("quota");
    });
    expect(writeAttempt(key, 123)).toBe(false);
  });
});
