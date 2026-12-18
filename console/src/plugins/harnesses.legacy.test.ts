// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { harnessRegistry } from "./harnesses";

const row = {
  id: "vendor",
  label: "Vendor",
  plugin_id: "vendor-plugin",
  status: "available" as const,
  capabilities: {},
  config_fields: [],
};

describe("backend catalog with older runtimes", () => {
  beforeEach(() => {
    harnessRegistry.syncCatalog([row]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    harnessRegistry.syncCatalog([]);
  });

  it("treats the old dynamic agent route's specific 404 as unsupported", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ detail: "Agent 'backends' not found in config" }),
        {
          status: 404,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );
    await expect(harnessRegistry.refreshCatalog()).resolves.toBeUndefined();
    expect(harnessRegistry.getSnapshot()).toEqual([]);
  });

  it.each([
    [404, { detail: "another missing resource" }],
    [401, { detail: "Agent 'backends' not found in config" }],
    [500, { detail: "Agent 'backends' not found in config" }],
  ])("still reports unrelated HTTP %i failures", async (status, body) => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(body), { status }),
    );
    await expect(harnessRegistry.refreshCatalog()).rejects.toThrow(
      `Failed to load backend catalog (${status})`,
    );
    expect(harnessRegistry.getSnapshot()).toEqual([]);
  });

  it("does not hide an invalid 404 response", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("not JSON", { status: 404 }),
    );
    await expect(harnessRegistry.refreshCatalog()).rejects.toThrow(
      "Failed to load backend catalog (404)",
    );
  });

  it("does not let an old unsupported response discard a newer catalog", async () => {
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    vi.spyOn(globalThis, "fetch")
      .mockReturnValueOnce(pending)
      .mockResolvedValueOnce(new Response(JSON.stringify({ backends: [row] })));
    const first = harnessRegistry.refreshCatalog();
    await harnessRegistry.refreshCatalog();
    release(
      new Response(
        JSON.stringify({ detail: "Agent 'backends' not found in config" }),
        {
          status: 404,
        },
      ),
    );
    await first;
    expect(harnessRegistry.getSnapshot()).toEqual([row]);
  });
});
