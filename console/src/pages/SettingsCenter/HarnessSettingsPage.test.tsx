import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Routes, useLocation } from "react-router-dom";
import { harnessApi } from "@/api/modules/harness";
import {
  harnessRegistry,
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
  vi.spyOn(harnessApi, "status").mockResolvedValue({
    installed: true,
    authenticated: true,
  });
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
