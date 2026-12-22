import React from "react";
import * as antd from "antd";
import {
  cleanup,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Routes, useLocation } from "react-router-dom";
import { harnessApi } from "@/api/modules/harness";
import {
  harnessRegistry,
  harnessNamespace,
  type HarnessBackendDescriptor,
} from "@/plugins/harnesses";
import { renderWithProviders } from "@/test/common_setup";
import { getDraftStorageKey } from "@/pages/Chat/chatInputDraft";
import { useAgentStore } from "@/stores/agentStore";
import HarnessSettingsPage from "./HarnessSettingsPage";

vi.mock("@agentscope-ai/design", async (original) => ({
  ...(await original<typeof import("@agentscope-ai/design")>()),
  Form: (await import("antd")).Form,
  Input: (await import("antd")).Input,
}));

const binary = {
  name: "binary",
  type: "text" as const,
  label: "Executable",
  required: false,
};
const harnesses: HarnessBackendDescriptor[] = [
  "qwenpaw",
  "first",
  "second",
].map((id) => ({
  id,
  label: id,
  plugin_id: id === "qwenpaw" ? null : id,
  status: "available",
  capabilities: {},
  config_fields: id === "qwenpaw" ? [] : [binary],
}));

beforeEach(() => {
  harnessRegistry.syncCatalog(harnesses);
  vi.spyOn(harnessRegistry, "refreshCatalog").mockResolvedValue();
  vi.spyOn(harnessApi, "deviceSettings").mockResolvedValue({
    fields: [binary],
    settings: { binary: "/device/initial" },
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  harnessRegistry.syncCatalog([]);
});

describe("Harness settings", () => {
  it("manages ACP devices through the plugin panel without exposing a second settings page", async () => {
    const originalHost = Object.getOwnPropertyDescriptor(window, "QwenPaw");
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ installed: true })));
    Object.defineProperty(window, "QwenPaw", {
      configurable: true,
      value: {
        host: { React, antd, useLocale: () => "en", fetch },
        harnesses: harnessNamespace,
      },
    });
    const manager = {
      ...harnesses[1],
      id: "acp",
      label: "ACP",
      plugin_id: "qwenpaw-harness-acp",
      settings_only: true,
      config_fields: [],
    };
    const device = {
      id: "acp-" + "a".repeat(32),
      name: "Existing",
      command: "one",
      args: [],
    };
    harnessRegistry.syncCatalog([
      harnesses[0],
      manager,
      {
        ...manager,
        id: device.id,
        label: device.name,
        settings_only: false,
        instance_of: "acp",
      },
    ]);
    vi.spyOn(harnessRegistry, "refreshCatalog").mockResolvedValue();
    vi.spyOn(harnessApi, "deviceSettings").mockResolvedValue({
      settings: { instances: [device] },
      fields: [],
    });
    const save = vi
      .spyOn(harnessApi, "saveDeviceSettings")
      .mockResolvedValue({ ok: true });
    try {
      const modules = import.meta.glob(
        "../../../../plugins/harness/*/frontend/src/index.tsx",
      );
      await modules[
        "../../../../plugins/harness/acp_agent/frontend/src/index.tsx"
      ]();
      renderWithProviders(<HarnessSettingsPage />, {
        initialEntries: ["/settings/harness?harness=" + device.id],
      });
      const click = async (name: string) =>
        fireEvent.click(await screen.findByRole("button", { name }));
      await click("Test connection");
      expect(
        await screen.findByText(/Opened and closed an ACP session/),
      ).toBeVisible();
      expect(fetch).toHaveBeenCalledWith(
        "/harnesses/" + device.id + "/status",
        expect.objectContaining({ method: "POST" }),
      );
      expect(screen.queryByRole("button", { name: /Existing/ })).toBeNull();
      await click("Add ACP Harness");
      const fill = (label: RegExp, value: string) =>
        fireEvent.change(screen.getByLabelText(label), { target: { value } });
      fill(/Display name/, "My runner");
      fill(/Executable or command/, "runner");
      fill(/Arguments/, "--acp\npath with spaces");
      await click("Save");
      expect(await screen.findByText("My runner")).toBeVisible();
      const added = {
        id: expect.stringMatching(/^acp-[a-f0-9]{32}$/),
        name: "My runner",
        command: "runner",
        args: ["--acp", "path with spaces"],
      };
      expect(save).toHaveBeenCalledWith("acp", { instances: [device, added] }, [
        device,
      ]);
      fireEvent.click(screen.getAllByRole("button", { name: "Edit" })[0]);
      fill(/Display name/, "New name");
      await click("Save");
      expect(await screen.findByText("New name")).toBeVisible();
      expect(save.mock.calls[1][1].instances).toEqual([
        { ...device, name: "New name" },
        added,
      ]);
      fireEvent.click(screen.getAllByRole("button", { name: "Delete" })[0]);
      const dialog = await screen.findByRole("dialog");
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
      await waitFor(() => expect(save).toHaveBeenCalledTimes(3));
      expect(save.mock.calls[2][1].instances).toEqual([added]);
    } finally {
      cleanup();
      harnessRegistry.disposeAll(manager.plugin_id);
      if (originalHost) Object.defineProperty(window, "QwenPaw", originalHost);
      else Reflect.deleteProperty(window, "QwenPaw");
    }
  });
  it("returns to the same pending chat with the Harness connection context", async () => {
    const fromAgent = useAgentStore.getState().selectedAgent;
    const fromDraft = getDraftStorageKey(fromAgent);
    localStorage.setItem(fromDraft, "Keep this draft");
    function ReturnedChat() {
      return <output>{JSON.stringify(useLocation().state)}</output>;
    }
    renderWithProviders(
      <Routes>
        <Route path="/settings/harness" element={<HarnessSettingsPage />} />
        <Route path="/chat/new" element={<ReturnedChat />} />
      </Routes>,
      {
        initialEntries: [
          {
            pathname: "/settings/harness",
            search: "?harness=second",
            state: { fromChat: "/chat/new", fromAgent, fromDraft },
          },
        ],
      },
    );
    fireEvent.click(
      await screen.findByRole("link", { name: "agent.backend.returnToChat" }),
    );
    expect(
      JSON.parse((await screen.findByRole("status")).textContent!),
    ).toEqual({ fromAgent, fromDraft, setupHarness: "second" });
    expect(getDraftStorageKey(fromAgent)).toBe(fromDraft);
    expect(localStorage.getItem(fromDraft)).toBe("Keep this draft");
  });

  it("keeps drafts on harness switch and saves or clears only the selected device field", async () => {
    const save = vi
      .spyOn(harnessApi, "saveDeviceSettings")
      .mockRejectedValueOnce(
        new Error(JSON.stringify({ detail: { code: "plugin_busy" } })),
      )
      .mockResolvedValue({ ok: true });
    renderWithProviders(<HarnessSettingsPage />, {
      initialEntries: ["/settings/harness?harness=second"],
    });
    const enter = (value: string) =>
      fireEvent.change(screen.getByRole("textbox"), { target: { value } });
    const saveButton = () =>
      screen.findByRole("button", { name: /common\.save$/ });
    await screen.findByRole("textbox");
    expect(harnessApi.deviceSettings).toHaveBeenCalledExactlyOnceWith(
      "second",
      expect.any(AbortSignal),
    );
    enter("/custom");
    fireEvent.click(screen.getByRole("button", { name: /first/ }));
    expect(await screen.findByRole("textbox")).toHaveValue("/device/initial");
    fireEvent.click(screen.getByRole("button", { name: /second/ }));
    expect(await screen.findByRole("textbox")).toHaveValue("/custom");
    fireEvent.click(await saveButton());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "harnessSettings.busy",
    );
    fireEvent.click(await saveButton());
    await waitFor(async () => expect(await saveButton()).toBeDisabled());
    expect(save).toHaveBeenLastCalledWith("second", { binary: "/custom" });
    enter("");
    fireEvent.click(await saveButton());
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith("second", { binary: null }),
    );
  });

  it("routes the built-in harness to models and new harnesses to the official Harness category", () => {
    harnessRegistry.syncCatalog([harnesses[0]]);
    renderWithProviders(<HarnessSettingsPage />);
    for (const [name, href] of [
      ["nav.models", "/settings/models"],
      [
        "harnessSettings.add",
        "/market?tab=plugins&view=official&category=harness",
      ],
    ])
      expect(screen.getByRole("link", { name })).toHaveAttribute("href", href);
    expect(harnessApi.deviceSettings).not.toHaveBeenCalled();
  });
});
