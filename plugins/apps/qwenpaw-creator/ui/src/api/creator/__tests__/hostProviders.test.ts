import { afterEach, describe, expect, it, vi } from "vitest";
import { getHostProviders, getModelConfig } from "../models";

afterEach(() => vi.unstubAllGlobals());

describe("Creator model settings", () => {
  it.each(["", "/tenant/api"])(
    "loads the host catalog and Creator config under '%s'",
    async (mount) => {
      const providers = [{ id: "local", name: "Local" }];
      const config = { video: { provider: "local", model: "demo" } };
      const fetch = vi
        .fn()
        .mockResolvedValueOnce(Response.json(providers))
        .mockResolvedValueOnce(Response.json(config));
      vi.stubGlobal("fetch", fetch);
      if (mount) {
        vi.stubGlobal("QwenPaw", {
          host: { getApiUrl: (p: string) => `${mount}/api${p}` },
        });
      }
      await expect(getHostProviders()).resolves.toEqual(providers);
      await expect(getModelConfig()).resolves.toEqual(config);
      expect(fetch.mock.calls[0][0]).toBe(`${mount}/api/models`);
      expect(fetch.mock.calls[1][0]).toBe(
        `${mount}/api/qwenpaw-creator/models/config`,
      );
    },
  );

  it("distinguishes a failed lookup from a successful empty catalog on retry", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
      .mockResolvedValueOnce(Response.json([]));
    vi.stubGlobal("fetch", fetch);
    await expect(getHostProviders()).rejects.toMatchObject({ status: 404 });
    await expect(getHostProviders()).resolves.toEqual([]);
    expect(fetch.mock.calls[1][0]).toBe("/api/models");
  });
});
