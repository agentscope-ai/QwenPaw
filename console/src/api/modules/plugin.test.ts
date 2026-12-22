import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { Modal } from "antd";

vi.mock("antd", () => ({ Modal: { confirm: vi.fn() } }));

vi.mock("../config", () => ({
  getApiUrl: vi.fn((p: string) => "http://test" + p),
}));
vi.mock("../authHeaders", () => ({
  buildAuthHeaders: vi.fn(() => ({})),
}));

import {
  fetchPlugins,
  fetchPluginCatalog,
  installPlugin,
  uploadPlugin,
  uninstallPlugin,
  fetchPluginStatus,
  setPluginEnabled,
  repairPluginDependencies,
} from "./plugin";
import { getApiUrl } from "../config";
import { buildAuthHeaders } from "../authHeaders";
import { subscribeToPluginChanges } from "../../utils/pluginChangeEvents";

interface MockResponseOptions {
  ok: boolean;
  status: number;
  json?: unknown;
  text?: string;
}

function mockResponse({ status, json, text }: MockResponseOptions): Response {
  const body =
    status === 204
      ? null
      : json === undefined
      ? text ?? ""
      : JSON.stringify(json);
  return new Response(body, { status });
}

describe("plugin module", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("forwards runtime review choices for installs, uploads and repairs", async () => {
    const detail = {
      code: "HARNESS_RUNTIME_CONFIRMATION_REQUIRED",
      runtime: "codex",
    };
    global.fetch = vi.fn(async () =>
      mockResponse({ ok: false, status: 409, json: { detail } }),
    );
    for (const run of [
      () => installPlugin("source", { runtimeReview: "check" }),
      () => uploadPlugin(new File(["zip"], "renamed.zip"), "codex"),
      () => repairPluginDependencies("plugin", "codex"),
    ])
      await expect(run()).rejects.toMatchObject({ status: 409, ...detail });
    const reviews = vi
      .mocked(fetch)
      .mock.calls.map(([, init]) =>
        new Headers(init?.headers).get("X-QwenPaw-Runtime-Review"),
      );
    expect(reviews).toEqual(["check", "codex", "codex"]);
  });

  it("confirmed interruption preserves force and source on install retry", async () => {
    const installed = { id: "plug", loaded: true };
    global.fetch = vi
      .fn()
      .mockResolvedValueOnce(
        mockResponse({
          ok: false,
          status: 409,
          json: { detail: { code: "plugin_busy", can_interrupt: true } },
        }),
      )
      .mockResolvedValueOnce(
        mockResponse({ ok: true, status: 200, json: installed }),
      );
    const pending = installPlugin("/plugin.zip", { force: true });
    await vi.waitFor(() => expect(Modal.confirm).toHaveBeenCalledOnce());
    expect(fetch).toHaveBeenCalledTimes(1);
    await vi.mocked(Modal.confirm).mock.calls[0][0].onOk?.();
    expect(await pending).toEqual(installed);
    const bodies = vi
      .mocked(fetch)
      .mock.calls.map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toEqual([
      { source: "/plugin.zip", force: true },
      { source: "/plugin.zip", force: true, interrupt_tasks: true },
    ]);
  });

  it.each([
    ["install", () => installPlugin("/local/path")],
    ["upload", () => uploadPlugin(new File(["zip"], "p.zip"))],
  ])(
    "%s marks the local installed notice as already reloaded",
    async (_, run) => {
      global.fetch = vi.fn().mockResolvedValue(
        mockResponse({
          ok: true,
          status: 200,
          json: { id: "p1", name: "Plugin One" },
        }),
      );
      const changed = vi.fn();
      const unsubscribe = subscribeToPluginChanges(changed);
      try {
        await run();
      } finally {
        unsubscribe();
      }

      expect(changed).toHaveBeenCalledWith({
        pluginId: "p1",
        reason: "installed",
        localReloadHandled: true,
      });
    },
  );

  it("fetchPlugins returns parsed list on success", async () => {
    const plugins = [{ id: "p1", name: "Plugin One" }];
    global.fetch = vi
      .fn()
      .mockResolvedValue(
        mockResponse({ ok: true, status: 200, json: plugins }),
      );

    const result = await fetchPlugins();

    expect(result).toEqual(plugins);
    expect(fetch).toHaveBeenCalledWith("http://test/plugins", {
      headers: {},
    });
  });

  it("fetchPlugins returns empty array on failure and does not throw", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: false, status: 500, json: {} }));

    const result = await fetchPlugins();

    expect(result).toEqual([]);
    expect(warnSpy).toHaveBeenCalledWith(
      "[plugin] Failed to fetch plugin list:",
      500,
    );
  });

  it("fetchPluginCatalog returns parsed catalog on success", async () => {
    const catalog = { updated_at: null, plugins: [] };
    global.fetch = vi
      .fn()
      .mockResolvedValue(
        mockResponse({ ok: true, status: 200, json: catalog }),
      );

    const result = await fetchPluginCatalog();

    expect(result).toEqual(catalog);
    expect(getApiUrl).toHaveBeenCalledWith("/plugins/catalog");
  });

  it("fetchPluginCatalog throws with body.detail on failure", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      mockResponse({
        ok: false,
        status: 502,
        json: { detail: "Upstream down" },
      }),
    );

    await expect(fetchPluginCatalog()).rejects.toThrow("Upstream down");
  });

  it("fetchPluginCatalog throws fallback message when body has no detail", async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: false, status: 503, json: {} }));

    await expect(fetchPluginCatalog()).rejects.toThrow(
      "Failed to load plugin catalog (503)",
    );
  });

  it("installPlugin posts JSON with force defaulting to false", async () => {
    const res = { id: "p1", name: "n", message: "ok" };
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: true, status: 200, json: res }));

    const result = await installPlugin("/local/path");

    expect(result).toEqual(res);
    expect(fetch).toHaveBeenCalledWith("http://test/plugins/install", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: "/local/path", force: false }),
    });
  });

  it("installPlugin forwards force when provided and throws detail on failure", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      mockResponse({
        ok: false,
        status: 400,
        json: { detail: "Already installed" },
      }),
    );

    await expect(installPlugin("http://x/y", { force: true })).rejects.toThrow(
      "Already installed",
    );
    const [, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[0] as [
      string,
      RequestInit,
    ];
    expect(JSON.parse(init.body as string)).toEqual({
      source: "http://x/y",
      force: true,
    });
  });

  it("uploadPlugin replaces a local ZIP with force and preserves its FormData file", async () => {
    const res = { id: "p1", name: "n" };
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: true, status: 200, json: res }));

    const file = new File(["zip"], "p.zip", { type: "application/zip" });
    const result = await uploadPlugin(file);

    expect(result).toEqual(res);
    expect(buildAuthHeaders).toHaveBeenCalled();
    const [url, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[0] as [
      string,
      RequestInit,
    ];
    expect(url).toBe("http://test/plugins/upload?force=true");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.body as FormData).get("file")).toBe(file);
  });

  it("uploadPlugin interrupts a busy replacement only after explicit confirmation", async () => {
    const installed = { id: "p1", loaded: true };
    const file = new File(["zip"], "p.zip", { type: "application/zip" });
    global.fetch = vi
      .fn()
      .mockResolvedValueOnce(
        mockResponse({
          ok: false,
          status: 409,
          json: { detail: { code: "plugin_busy", can_interrupt: true } },
        }),
      )
      .mockResolvedValueOnce(
        mockResponse({ ok: true, status: 200, json: installed }),
      );

    const pending = uploadPlugin(file);
    await vi.waitFor(() => expect(Modal.confirm).toHaveBeenCalledOnce());
    expect(fetch).toHaveBeenCalledTimes(1);
    const [firstUrl, firstInit] = vi.mocked(fetch).mock.calls[0];
    expect(firstUrl).toBe("http://test/plugins/upload?force=true");
    expect(firstInit?.body).toBeInstanceOf(FormData);
    expect((firstInit?.body as FormData).get("file")).toBe(file);

    await vi.mocked(Modal.confirm).mock.calls[0][0].onOk?.();
    expect(await pending).toEqual(installed);
    expect(fetch).toHaveBeenCalledTimes(2);
    const [retryUrl, retryInit] = vi.mocked(fetch).mock.calls[1];
    expect(retryUrl).toBe(
      "http://test/plugins/upload?force=true&interrupt_tasks=true",
    );
    expect(retryInit?.body).toBeInstanceOf(FormData);
    expect((retryInit?.body as FormData).get("file")).toBe(file);
  });

  it("uninstallPlugin resolves void on success and DELETEs by id", async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: true, status: 204, json: null }));

    await expect(uninstallPlugin("p1")).resolves.toBeUndefined();
    expect(fetch).toHaveBeenCalledWith("http://test/plugins/p1", {
      method: "DELETE",
      headers: {},
    });
  });

  it("enables or explicitly repairs a plugin and announces each change", async () => {
    const enabled = { id: "harness/codex", enabled: true, loaded: true };
    const repaired = {
      id: "harness/codex",
      status: "active",
      enabled: true,
      diagnostics: [],
    };
    global.fetch = vi
      .fn()
      .mockResolvedValueOnce(
        mockResponse({ ok: true, status: 200, json: enabled }),
      )
      .mockResolvedValueOnce(
        mockResponse({ ok: true, status: 200, json: repaired }),
      );
    const changed = vi.fn();
    const unsubscribe = subscribeToPluginChanges(changed);
    const signal = "qwenpaw:plugins-changed";
    localStorage.removeItem(signal);
    try {
      await expect(setPluginEnabled("harness/codex", true)).resolves.toEqual(
        enabled,
      );
      const enabledSignal = localStorage.getItem(signal);
      expect(enabledSignal).toBeTruthy();
      await expect(repairPluginDependencies("harness/codex")).resolves.toEqual(
        repaired,
      );
      expect(localStorage.getItem(signal)).not.toBe(enabledSignal);
    } finally {
      localStorage.removeItem(signal);
      unsubscribe();
    }
    expect(fetch).toHaveBeenCalledWith(
      "http://test/plugins/harness%2Fcodex/enabled",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ enabled: true }),
      }),
    );
    expect(fetch).toHaveBeenCalledWith(
      "http://test/plugins/harness%2Fcodex/repair-dependencies",
      expect.objectContaining({ method: "POST" }),
    );
    expect(changed).toHaveBeenCalledTimes(2);
  });

  it("uninstallPlugin throws fallback message on failure", async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: false, status: 500, json: {} }));

    await expect(uninstallPlugin("p1")).rejects.toThrow(
      "Uninstall failed (500)",
    );
  });

  it("uninstallPlugin displays the memory conflict without repeating its cause", async () => {
    const cause = "memory backend is in use by Agent 'default'";
    const message = `Plugin 'powercontext-memory': ${cause}`;
    global.fetch = vi.fn().mockResolvedValue(
      mockResponse({
        ok: false,
        status: 409,
        json: {
          detail: {
            id: "powercontext-memory",
            loaded: true,
            clean: false,
            quiescent: false,
            needs_restart: true,
            message,
            errors: [cause],
          },
        },
      }),
    );

    await expect(uninstallPlugin("powercontext-memory")).rejects.toThrow(
      new Error(message),
    );
  });

  it.each([
    ["string detail", "Permission denied", ["Permission denied"]],
    ["message only", { message: "Still in use" }, ["Still in use"]],
    ["errors only", { errors: ["Save failed"] }, ["Save failed"]],
    [
      "message and distinct errors",
      { message: "Cleanup incomplete", errors: ["Save failed", "Stop failed"] },
      ["Cleanup incomplete", "Save failed", "Stop failed"],
    ],
    [
      "validation errors",
      [{ loc: ["body", "source"], msg: "Field required", type: "missing" }],
      ["Field required"],
    ],
    [
      "unusable detail",
      { message: null, errors: [null, {}] },
      ["Uninstall failed (409)"],
    ],
  ])("uninstallPlugin displays %s", async (_, detail, messages) => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(
        mockResponse({ ok: false, status: 409, json: { detail } }),
      );

    const error = await uninstallPlugin("p1").catch(
      (failure: Error) => failure,
    );

    expect(error).toBeInstanceOf(Error);
    for (const message of messages) {
      expect((error as Error).message).toContain(message);
    }
    expect((error as Error).message).not.toContain("[object Object]");
  });

  it("uninstallPlugin keeps its fallback when the error body is not JSON", async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => {
        throw new SyntaxError("Invalid JSON");
      },
    });

    await expect(uninstallPlugin("p1")).rejects.toThrow(
      "Uninstall failed (502)",
    );
  });

  it.each([
    ["catalog", () => fetchPluginCatalog()],
    ["install", () => installPlugin("/local/path")],
    ["upload", () => uploadPlugin(new File(["zip"], "p.zip"))],
    ["status", () => fetchPluginStatus("p1")],
  ])("%s displays structured plugin failures", async (_, request) => {
    global.fetch = vi.fn().mockResolvedValue(
      mockResponse({
        ok: false,
        status: 409,
        json: { detail: { message: "Plugin operation failed" } },
      }),
    );

    await expect(request()).rejects.toThrow("Plugin operation failed");
  });

  it("fetchPluginStatus throws Status fetch failed on non-ok", async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(mockResponse({ ok: false, status: 404, json: {} }));

    await expect(fetchPluginStatus("missing")).rejects.toThrow(
      "Status fetch failed (404)",
    );
    expect(getApiUrl).toHaveBeenCalledWith("/plugins/missing/status");
  });
});

describe("dependency upgrade protocol", () => {
  const operation = {
    id: "op-review-1",
    plugin_id: "matrix",
    status: "needs_confirmation",
    changes: [
      {
        name: "markdown-it-py",
        current_version: "2.2.0",
        target_version: "3.0.0",
      },
    ],
    affected_instances: [],
    requires_restart: false,
    message: "Review the shared package change",
    error: null,
    retryable: true,
  };

  it.each([
    ["path install", () => installPlugin("/retained/matrix")],
    ["ZIP upload", () => uploadPlugin(new File(["zip"], "matrix.zip"))],
    ["dependency repair", () => repairPluginDependencies("matrix")],
  ])(
    "%s retains machine-readable confirmation and the exact candidate",
    async (_, request) => {
      global.fetch = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          status: 409,
          json: {
            detail: {
              code: "DEPENDENCY_UPGRADE_REQUIRED",
              message: "Review before upgrading",
              operation,
            },
          },
        }),
      );

      const failure = await request().catch((error: unknown) => error);

      expect(failure).toBeInstanceOf(Error);
      expect(failure).toMatchObject({
        status: 409,
        code: "DEPENDENCY_UPGRADE_REQUIRED",
        operation,
        message: "Review before upgrading",
      });
    },
  );
});

describe("dependency upgrade operation transport", () => {
  beforeEach(() => {
    vi.mocked(buildAuthHeaders).mockReturnValue({
      Authorization: "Bearer fixture",
      "X-Agent-Id": "workspace-a",
    });
  });

  it.each([
    ["fetchDependencyUpgrade", "GET", ""],
    ["applyDependencyUpgrade", "POST", "/apply"],
    ["cancelDependencyUpgrade", "DELETE", ""],
  ] as const)(
    "%s addresses only the retained operation with current authentication",
    async (method, verb, suffix) => {
      const operation = {
        id: "a/b ?",
        status: "applying",
        plugin_id: "matrix",
      };
      global.fetch = vi
        .fn()
        .mockResolvedValue(
          mockResponse({ ok: true, status: 200, json: operation }),
        );
      const api = await import("./plugin");
      await expect(api[method]("a/b ?")).resolves.toEqual(operation);
      expect(fetch).toHaveBeenCalledWith(
        `http://test/plugins/dependency-upgrades/a%2Fb%20%3F${suffix}`,
        {
          method: verb,
          headers: {
            Authorization: "Bearer fixture",
            "X-Agent-Id": "workspace-a",
          },
        },
      );
    },
  );

  it("keeps a status refusal actionable without losing its code", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      mockResponse({
        ok: false,
        status: 409,
        json: {
          detail: {
            code: "DEPENDENCY_PLAN_STALE",
            message: "Environment changed",
            instructions: ["Prepare a fresh plan"],
          },
        },
      }),
    );
    const api = await import("./plugin");
    const failure = await api
      .fetchDependencyUpgrade("op")
      .catch((error: unknown) => error);
    expect(failure).toMatchObject({
      status: 409,
      code: "DEPENDENCY_PLAN_STALE",
      instructions: ["Prepare a fresh plan"],
    });
    expect((failure as Error).message).toContain("Environment changed");
    expect((failure as Error).message).toContain("Prepare a fresh plan");
  });
});
