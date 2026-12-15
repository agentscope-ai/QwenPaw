import { act, render, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  t: (key: string) => key,
  message: { success: vi.fn(), error: vi.fn(), loading: vi.fn() },
  fetchPluginCatalog: vi.fn(),
  installPlugin: vi.fn(),
  confirm: vi.fn(),
}));

vi.mock("antd", () => ({ Modal: { confirm: h.confirm } }));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: h.t }),
}));

vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: h.message }),
}));

vi.mock("@/api/modules/plugin", () => ({
  fetchPluginCatalog: h.fetchPluginCatalog,
  installPlugin: h.installPlugin,
}));

import { useOfficialPlugins } from "./useOfficialPlugins";
import { notifyPluginChange } from "@/utils/pluginChangeEvents";

const ENTRY = {
  id: "e1",
  plugin_id: "p1",
  name: "Demo",
  description: "d",
  version: "1.0.0",
  author: "a",
  kind: "tool",
  size: "1kb",
  sha256: "abc",
  install_url: "https://example.invalid/demo.zip",
  installed: false,
  upgrade_available: false,
};

const CATALOG = { updated_at: null, plugins: [ENTRY] };
const RESULT = {
  id: "e1",
  name: "Demo",
  version: "1.0.0",
  description: "d",
  loaded: true,
  message: "ok",
};

beforeEach(() => {
  vi.clearAllMocks();
  h.fetchPluginCatalog.mockResolvedValue(CATALOG);
  h.installPlugin.mockImplementation(async () => {
    notifyPluginChange();
    return RESULT;
  });
});

describe("useOfficialPlugins catalog load", () => {
  it("starts loading and then exposes the catalog", async () => {
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.plugins).toEqual([ENTRY]);
    expect(result.current.catalogError).toBeNull();
    expect(result.current.installingId).toBeNull();
  });

  it("loads the catalog once on mount", async () => {
    renderHook(() => useOfficialPlugins({ onInstalled: vi.fn() }));
    await waitFor(() => expect(h.fetchPluginCatalog).toHaveBeenCalledTimes(1));
  });

  it("treats a missing plugins array as empty", async () => {
    h.fetchPluginCatalog.mockResolvedValue({ updated_at: null });
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.plugins).toEqual([]);
    expect(result.current.catalogError).toBeNull();
  });

  it("shows available bundled plugins alongside a remote catalog error", async () => {
    h.fetchPluginCatalog.mockResolvedValue({
      updated_at: null,
      plugins: [ENTRY],
      error: "backend unavailable",
    });
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.catalogError).toBe("backend unavailable");
    expect(result.current.plugins).toEqual([ENTRY]);
  });

  it("clears a previously loaded list when a reload returns an error payload", async () => {
    // An empty response must replace the previously loaded catalog.
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.plugins).toEqual([ENTRY]));
    h.fetchPluginCatalog.mockResolvedValue({
      updated_at: null,
      plugins: [],
      error: "now broken",
    });
    await act(async () => {
      await result.current.loadCatalog();
    });
    expect(result.current.catalogError).toBe("now broken");
    expect(result.current.plugins).toEqual([]);
  });

  it("uses the Error message when the catalog request throws", async () => {
    h.fetchPluginCatalog.mockRejectedValue(new Error("boom"));
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.catalogError).toBe("boom"));
    expect(result.current.plugins).toEqual([]);
    expect(result.current.loading).toBe(false);
  });

  it("falls back to the i18n key for a non-Error rejection", async () => {
    h.fetchPluginCatalog.mockRejectedValue("plain failure");
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() =>
      expect(result.current.catalogError).toBe(
        "pluginManager.catalogLoadFailed",
      ),
    );
  });

  it("clears a previous error when a later reload succeeds", async () => {
    h.fetchPluginCatalog.mockRejectedValueOnce(new Error("transient"));
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.catalogError).toBe("transient"));
    h.fetchPluginCatalog.mockResolvedValue(CATALOG);
    await act(async () => {
      await result.current.loadCatalog();
    });
    expect(result.current.catalogError).toBeNull();
    expect(result.current.plugins).toEqual([ENTRY]);
  });

  it("sets loading again while reloading", async () => {
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.loadCatalog();
    });
    expect(result.current.loading).toBe(true);
    await act(async () => {
      await pending;
    });
    expect(result.current.loading).toBe(false);
  });
});

describe("useOfficialPlugins handleInstall", () => {
  it.each([
    ["codex", true],
    ["codex", false],
    ["claude-agent", true],
    ["claude-agent", false],
  ] as const)(
    "reviews %s before dependency installation (confirm: %s)",
    async (runtime, accept) => {
      const onInstalled = vi.fn();
      const hide = vi.fn();
      h.message.loading.mockReturnValue(hide);
      h.installPlugin.mockRejectedValueOnce({
        code: "HARNESS_RUNTIME_CONFIRMATION_REQUIRED",
        runtime,
      });
      const { result } = renderHook(() => useOfficialPlugins({ onInstalled }));
      await waitFor(() => expect(result.current.loading).toBe(false));
      let pending: Promise<void>;
      await act(async () => {
        pending = result.current.handleInstall(ENTRY);
      });
      expect(h.installPlugin).toHaveBeenCalledTimes(1);
      expect(h.message.loading).not.toHaveBeenCalled();
      const [dialog] = h.confirm.mock.calls[0];
      const notice = render(dialog.content);
      if (runtime === "codex") {
        expect(dialog.title).toBe("Codex CLI");
        expect(notice.getByText("pluginManager.codexCliNotice")).toBeVisible();
      } else {
        expect(dialog.title).toBe("Claude Agent");
        expect(
          notice.getByText("pluginManager.claudeAgentNotice"),
        ).toBeVisible();
        expect(
          notice.getAllByRole("link").map((link) => link.getAttribute("href")),
        ).toEqual([
          "https://www.anthropic.com/legal/commercial-terms",
          "https://code.claude.com/docs/en/legal-and-compliance",
        ]);
      }
      await act(async () => {
        if (accept) dialog.onOk();
        else dialog.onCancel();
        await pending;
      });
      expect(h.installPlugin).toHaveBeenCalledTimes(accept ? 2 : 1);
      expect(h.installPlugin).toHaveBeenLastCalledWith(ENTRY.install_url, {
        force: false,
        runtimeReview: accept ? runtime : "check",
      });
      expect(h.message.loading).toHaveBeenCalledTimes(accept ? 1 : 0);
      expect(hide).toHaveBeenCalledTimes(accept ? 1 : 0);
      expect(onInstalled).toHaveBeenCalledTimes(accept ? 1 : 0);
      expect(h.message.error).not.toHaveBeenCalled();
      expect(result.current.installingId).toBeNull();
    },
  );

  it("clears the runtime progress message when the installation fails", async () => {
    const hide = vi.fn();
    h.message.loading.mockReturnValue(hide);
    h.installPlugin
      .mockRejectedValueOnce({
        code: "HARNESS_RUNTIME_CONFIRMATION_REQUIRED",
        runtime: "codex",
      })
      .mockRejectedValueOnce(new Error("download failed"));
    h.confirm.mockImplementationOnce(({ onOk }) => onOk());
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(() => result.current.handleInstall(ENTRY));
    expect(hide).toHaveBeenCalledOnce();
    expect(h.message.error).toHaveBeenCalledWith("download failed");
    expect(result.current.installingId).toBeNull();
  });

  it("installs without force for a fresh plugin, then notifies and reloads", async () => {
    const onInstalled = vi.fn();
    const { result } = renderHook(() => useOfficialPlugins({ onInstalled }));
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.handleInstall(ENTRY);
    });
    expect(h.installPlugin).toHaveBeenCalledWith(ENTRY.install_url, {
      runtimeReview: "check",
      force: false,
    });
    expect(onInstalled).toHaveBeenCalledWith(RESULT);
    expect(h.message.success).toHaveBeenCalledWith(
      "pluginManager.installSuccess: Demo",
    );
    // initial load + the reload after a successful install
    expect(h.fetchPluginCatalog).toHaveBeenCalledTimes(2);
    expect(result.current.installingId).toBeNull();
  });

  it("forces the install when the plugin is already installed", async () => {
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.handleInstall({ ...ENTRY, installed: true });
    });
    expect(h.installPlugin).toHaveBeenCalledWith(ENTRY.install_url, {
      runtimeReview: "check",
      force: true,
    });
  });

  it("forces the install when an upgrade is available", async () => {
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.handleInstall({ ...ENTRY, upgrade_available: true });
    });
    expect(h.installPlugin).toHaveBeenCalledWith(ENTRY.install_url, {
      runtimeReview: "check",
      force: true,
    });
  });

  it("marks the entry as installing while the request is in flight", async () => {
    let release!: () => void;
    h.installPlugin.mockReturnValue(
      new Promise((resolve) => {
        release = () => resolve(RESULT);
      }),
    );
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.handleInstall(ENTRY);
    });
    expect(result.current.installingId).toBe("e1");
    await act(async () => {
      release();
      await pending;
    });
    expect(result.current.installingId).toBeNull();
  });

  it("awaits onInstalled and refreshes once through the install event", async () => {
    const order: string[] = [];
    const onInstalled = vi.fn(async () => {
      await Promise.resolve();
      order.push("onInstalled");
    });
    h.fetchPluginCatalog.mockImplementation(async () => {
      order.push("reload");
      return CATALOG;
    });
    const { result } = renderHook(() => useOfficialPlugins({ onInstalled }));
    await waitFor(() => expect(result.current.loading).toBe(false));
    order.length = 0;
    await act(async () => {
      await result.current.handleInstall(ENTRY);
    });
    expect(order).toEqual(["reload", "onInstalled"]);
  });

  it.each([
    ["install exploded", "install exploded"],
    [
      "DEPENDENCY_ENVIRONMENT_AMBIGUOUS",
      "pluginManager.dependencyErrors.ambiguous",
    ],
  ])(
    "reports the install failure and does not reload",
    async (error, expected) => {
      h.installPlugin.mockRejectedValue(new Error(error));
      const onInstalled = vi.fn();
      const { result } = renderHook(() => useOfficialPlugins({ onInstalled }));
      await waitFor(() => expect(result.current.loading).toBe(false));
      await act(async () => {
        await result.current.handleInstall(ENTRY);
      });
      expect(h.message.error).toHaveBeenCalledWith(expected);
      expect(h.message.success).not.toHaveBeenCalled();
      expect(onInstalled).not.toHaveBeenCalled();
      expect(h.fetchPluginCatalog).toHaveBeenCalledTimes(1);
      expect(result.current.installingId).toBeNull();
    },
  );

  it("falls back to the i18n key for a non-Error install failure", async () => {
    h.installPlugin.mockRejectedValue(42);
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.handleInstall(ENTRY);
    });
    expect(h.message.error).toHaveBeenCalledWith("pluginManager.installFailed");
  });

  it("reports a failure thrown by the onInstalled callback", async () => {
    const onInstalled = vi.fn(async () => {
      throw new Error("callback blew up");
    });
    const { result } = renderHook(() => useOfficialPlugins({ onInstalled }));
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.handleInstall(ENTRY);
    });
    expect(h.message.error).toHaveBeenCalledWith("callback blew up");
    expect(h.message.success).toHaveBeenCalledWith(
      "pluginManager.installSuccess: Demo",
    );
  });
});

describe("useOfficialPlugins state surface", () => {
  it("exposes every documented member", async () => {
    const { result } = renderHook(() =>
      useOfficialPlugins({ onInstalled: vi.fn() }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(Object.keys(result.current).sort()).toEqual([
      "catalogError",
      "handleInstall",
      "installingId",
      "loadCatalog",
      "loading",
      "plugins",
    ]);
  });
});
