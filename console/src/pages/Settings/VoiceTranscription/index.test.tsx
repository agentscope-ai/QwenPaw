import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConfigProvider, Modal } from "antd";

const api = vi.hoisted(() => ({
  getAudioMode: vi.fn(),
  getTranscriptionProviderType: vi.fn(),
  getTranscriptionProviders: vi.fn(),
  getTranscriptionModel: vi.fn(),
  getLocalWhisperStatus: vi.fn(),
  updateAudioMode: vi.fn(),
  updateTranscriptionProviderType: vi.fn(),
  updateTranscriptionProvider: vi.fn(),
  updateTranscriptionModel: vi.fn(),
}));
const app = vi.hoisted(() => ({
  selectedAgent: "agent-a",
  message: { destroy: vi.fn(), success: vi.fn(), error: vi.fn() },
  t: (key: string) => key,
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: Object.assign(() => ({ selectedAgent: app.selectedAgent }), {
    getState: () => ({ selectedAgent: app.selectedAgent }),
    subscribe: () => () => undefined,
  }),
}));

vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({ t: app.t }),
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: app.message }),
}));

vi.mock("../../../api", () => ({ default: api }));

import VoiceTranscriptionPage from ".";
import { MemoryRouter } from "react-router-dom";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((promiseResolve) => {
    resolve = promiseResolve;
  });
  return { promise, resolve };
}

describe("VoiceTranscriptionPage initial load", () => {
  beforeEach(() => {
    ConfigProvider.config({ theme: { token: { motion: false } } });
    vi.clearAllMocks();
    app.selectedAgent = "agent-a";
    api.updateAudioMode.mockResolvedValue(undefined);
    api.updateTranscriptionProviderType.mockResolvedValue(undefined);
    api.updateTranscriptionProvider.mockResolvedValue(undefined);
    api.getTranscriptionModel.mockResolvedValue({
      transcription_model: "whisper-1",
    });
    api.updateTranscriptionModel.mockResolvedValue(undefined);
  });
  afterEach(async () => {
    Modal.destroyAll();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    ConfigProvider.config({ theme: { token: { motion: true } } });
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each([true, false])(
    "uses the shared confirmation dialog (approve=%s)",
    async (approve) => {
      const operation = {
        id: "whisper-upgrade",
        plugin_id: "local-whisper",
        status: "needs_confirmation",
        changes: [{ name: "torch", current_version: "1", target_version: "2" }],
        affected_instances: [],
        requires_restart: false,
        message: "Confirm dependency changes",
      };
      api.getAudioMode.mockResolvedValue({ audio_mode: "auto" });
      api.getTranscriptionProviderType.mockResolvedValue({
        transcription_provider_type: "local_whisper",
      });
      api.getTranscriptionProviders.mockResolvedValue({
        providers: [],
        configured_provider_id: "",
      });
      api.getLocalWhisperStatus.mockResolvedValue({
        available: false,
        plugin_installed: false,
        plugin_enabled: false,
        plugin_status: "missing",
        state: "needs_confirmation",
        ffmpeg_installed: true,
        whisper_installed: false,
        dependency_upgrade: operation,
      });
      const fetch = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          ...operation,
          status: approve ? "succeeded" : "cancelled",
          result: { id: "local-whisper" },
        }),
      });
      vi.stubGlobal("fetch", fetch);
      render(
        <MemoryRouter>
          <VoiceTranscriptionPage />
        </MemoryRouter>,
      );
      fireEvent.click(
        await screen.findByRole("button", {
          name: "voiceTranscription.localWhisperReview",
        }),
      );
      expect(await screen.findByText("torch: 1 → 2")).toBeInTheDocument();
      expect(fetch).not.toHaveBeenCalled();
      fireEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", {
          name: approve
            ? "pluginManager.dependencyUpgrade.confirm"
            : "common.cancel",
        }),
      );
      await waitFor(() =>
        expect(fetch).toHaveBeenCalledExactlyOnceWith(
          expect.stringContaining(
            `/plugins/dependency-upgrades/whisper-upgrade${
              approve ? "/apply" : ""
            }`,
          ),
          expect.objectContaining({ method: approve ? "POST" : "DELETE" }),
        ),
      );
      await waitFor(() =>
        expect(api.getLocalWhisperStatus.mock.calls.length).toBeGreaterThan(1),
      );
    },
  );

  it("blocks edits until retry restores the persisted settings", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    let loadFails = true;
    api.getAudioMode.mockImplementation(async () => {
      if (loadFails) throw new Error("network down");
      return { audio_mode: "auto" };
    });
    api.getTranscriptionProviderType.mockResolvedValue({
      transcription_provider_type: "local_whisper",
    });
    api.getTranscriptionProviders.mockResolvedValue({
      providers: [{ id: "p1", name: "Provider One", available: true }],
      configured_provider_id: "p1",
    });
    api.getLocalWhisperStatus.mockResolvedValue({
      available: true,
      ffmpeg_installed: true,
      whisper_installed: true,
    });

    render(
      <MemoryRouter>
        <VoiceTranscriptionPage />
      </MemoryRouter>,
    );

    const retry = await screen.findByRole("button", { name: "common.retry" });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "voiceTranscription.loadFailed",
    );
    expect(
      screen.queryByRole("radiogroup", {
        name: "voiceTranscription.audioModeLabel",
      }),
    ).toBeNull();
    expect(
      screen.queryByRole("radiogroup", {
        name: "voiceTranscription.providerTypeLabel",
      }),
    ).toBeNull();
    expect(api.updateAudioMode).not.toHaveBeenCalled();
    expect(api.updateTranscriptionProviderType).not.toHaveBeenCalled();
    expect(api.updateTranscriptionProvider).not.toHaveBeenCalled();
    expect(api.updateTranscriptionModel).not.toHaveBeenCalled();

    loadFails = false;
    fireEvent.click(retry);

    expect(
      await screen.findByRole("radio", {
        name: "voiceTranscription.modeAuto",
      }),
    ).toBeChecked();
    expect(
      screen.getByRole("radio", {
        name: "voiceTranscription.providerTypeLocalWhisper",
      }),
    ).toBeChecked();
    await waitFor(() => expect(api.getAudioMode).toHaveBeenCalledTimes(2));
    expect(
      screen.getByRole("radio", { name: "voiceTranscription.modeAuto" }),
    ).toHaveFocus();
    expect(app.message.error).not.toHaveBeenCalled();
    expect(api.getTranscriptionProviderType).toHaveBeenCalledTimes(2);
    expect(api.getTranscriptionProviders).toHaveBeenCalledTimes(2);
    expect(api.getLocalWhisperStatus).toHaveBeenCalledTimes(2);
    expect(api.updateAudioMode).not.toHaveBeenCalled();
    expect(api.updateTranscriptionProviderType).not.toHaveBeenCalled();
    expect(api.updateTranscriptionProvider).not.toHaveBeenCalled();
    expect(api.updateTranscriptionModel).not.toHaveBeenCalled();
  });

  function renderApi(count = 1, id = "p1") {
    api.getAudioMode.mockResolvedValue({ audio_mode: "auto" });
    api.getTranscriptionProviderType.mockResolvedValue({
      transcription_provider_type: "whisper_api",
    });
    api.getTranscriptionProviders.mockResolvedValue({
      providers: count ? [{ id: "p1", name: "Demo", available: true }] : [],
      configured_provider_id: id,
    });
    api.getLocalWhisperStatus.mockResolvedValue({ ffmpeg_installed: true });
    return render(
      <MemoryRouter>
        <VoiceTranscriptionPage />
      </MemoryRouter>,
    );
  }

  it.each([0, 1])(
    "distinguishes missing and unselected providers (%s)",
    async (count) => {
      renderApi(count, "");
      expect(await screen.findByRole("alert")).toHaveTextContent(
        count
          ? "voiceTranscription.unselected"
          : "voiceTranscription.noProvidersWarning",
      );
      expect(screen.queryAllByRole("combobox")).toHaveLength(count);
      fireEvent.click(
        screen.getByRole("radio", { name: "voiceTranscription.modeNative" }),
      );
      expect(
        screen.getByText(
          count
            ? "voiceTranscription.nativeUnselected"
            : "voiceTranscription.nativeEmpty",
        ),
      ).toBeVisible();
      await new Promise((resolve) => setTimeout(resolve, 1100));
      expect(api.updateAudioMode).not.toHaveBeenCalled();
      expect(api.updateTranscriptionProviderType).not.toHaveBeenCalled();
    },
  );
  it.each([false, true])(
    "keeps failed input and respects focus changes (%s)",
    async (moved) => {
      const retry = deferred<void>();
      api.updateAudioMode
        .mockRejectedValueOnce(new Error("demo"))
        .mockReturnValueOnce(retry.promise);
      renderApi();
      const model = await screen.findByRole("textbox");
      act(() => model.focus());
      fireEvent.change(model, { target: { value: "demo-test" } });
      const button = await screen.findByRole(
        "button",
        { name: "common.retry" },
        { timeout: 3000 },
      );
      expect(screen.getByRole("alert")).toHaveTextContent(
        "voiceTranscription.unsaved",
      );
      expect(app.message.error).not.toHaveBeenCalled();
      expect(model).toHaveValue("demo-test");
      act(() => button.focus());
      fireEvent.click(button);
      if (moved) act(() => screen.getByRole("combobox").focus());
      expect(screen.queryByText("voiceTranscription.saved")).toBeNull();
      retry.resolve();
      await waitFor(() => expect(button).not.toBeInTheDocument());
      expect(screen.getByText("voiceTranscription.saved")).toBeVisible();
      expect(moved ? screen.getByRole("combobox") : model).toHaveFocus();
      expect(api.updateTranscriptionModel.mock.calls).toEqual([
        ["demo-test"],
        ["demo-test"],
      ]);
    },
  );

  it("waits for every old write before sending the newer snapshot", async () => {
    const pending = deferred<void>();
    api.updateAudioMode.mockRejectedValueOnce(new Error("demo"));
    api.updateTranscriptionModel.mockReturnValueOnce(pending.promise);
    renderApi();
    const model = await screen.findByRole("textbox");
    fireEvent.change(model, { target: { value: "demo-old" } });
    await waitFor(
      () => expect(api.updateTranscriptionModel).toHaveBeenCalledOnce(),
      { timeout: 3000 },
    );
    fireEvent.change(model, { target: { value: "demo-current" } });
    await new Promise((resolve) => setTimeout(resolve, 1100));
    expect(api.updateTranscriptionModel).toHaveBeenCalledOnce();
    pending.resolve();
    await waitFor(() =>
      expect(api.updateTranscriptionModel).toHaveBeenLastCalledWith(
        "demo-current",
      ),
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("hides agent A controls while agent B settings are loading", async () => {
    const bMode = deferred<{ audio_mode: string }>();
    const bProviderType = deferred<{
      transcription_provider_type: string;
    }>();
    const bProviders = deferred<{
      providers: Array<{ id: string; name: string; available: boolean }>;
      configured_provider_id: string;
    }>();
    const bWhisper = deferred<{
      available: boolean;
      ffmpeg_installed: boolean;
      whisper_installed: boolean;
    }>();
    api.getAudioMode
      .mockResolvedValueOnce({ audio_mode: "auto" })
      .mockReturnValueOnce(bMode.promise);
    api.getTranscriptionProviderType
      .mockResolvedValueOnce({ transcription_provider_type: "disabled" })
      .mockReturnValueOnce(bProviderType.promise);
    api.getTranscriptionProviders
      .mockResolvedValueOnce({ providers: [], configured_provider_id: "" })
      .mockReturnValueOnce(bProviders.promise);
    api.getLocalWhisperStatus
      .mockResolvedValueOnce({
        available: true,
        ffmpeg_installed: true,
        whisper_installed: true,
      })
      .mockReturnValueOnce(bWhisper.promise);

    const { rerender } = render(
      <MemoryRouter>
        <VoiceTranscriptionPage />
      </MemoryRouter>,
    );
    expect(
      await screen.findByRole("radio", {
        name: "voiceTranscription.modeAuto",
      }),
    ).toBeChecked();

    app.selectedAgent = "agent-b";
    rerender(
      <MemoryRouter>
        <VoiceTranscriptionPage />
      </MemoryRouter>,
    );

    expect(
      screen.queryByRole("radiogroup", {
        name: "voiceTranscription.audioModeLabel",
      }),
    ).toBeNull();
    expect(api.updateAudioMode).not.toHaveBeenCalled();
    expect(api.updateTranscriptionProviderType).not.toHaveBeenCalled();
    expect(api.updateTranscriptionProvider).not.toHaveBeenCalled();
    expect(api.updateTranscriptionModel).not.toHaveBeenCalled();

    bMode.resolve({ audio_mode: "native" });
    bProviderType.resolve({ transcription_provider_type: "local_whisper" });
    bProviders.resolve({ providers: [], configured_provider_id: "" });
    bWhisper.resolve({
      available: false,
      ffmpeg_installed: false,
      whisper_installed: false,
    });

    expect(
      await screen.findByRole("radio", {
        name: "voiceTranscription.modeNative",
      }),
    ).toBeChecked();
  });
});
