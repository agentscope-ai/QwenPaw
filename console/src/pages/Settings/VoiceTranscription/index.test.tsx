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

  it.each([
    "rejected",
    "late read",
    "refresh",
    "change mode while pending",
    "partial",
    "second failed",
    "local",
    "new input",
    "revert",
    "confirmed",
  ])(
    "settles each voice field without replaying a failed model (%s)",
    async (scenario) => {
      const hold = deferred<void>(),
        read = deferred<void>();
      let stored = "initial";
      api.getTranscriptionModel.mockImplementation(async () => ({
        transcription_model: stored,
      }));
      api.updateTranscriptionModel.mockImplementation(async (value: string) => {
        if (scenario === "second failed" && value === "second")
          throw new Error("lost");
        if (
          !["partial", "second failed", "confirmed"].includes(scenario) &&
          value === "first"
        )
          throw Object.assign(new Error("denied"), { status: 403 });
        stored = value;
      });
      if (scenario === "partial")
        api.updateTranscriptionProviderType.mockRejectedValueOnce(
          Object.assign(new Error("denied"), { status: 403 }),
        );
      api.updateAudioMode.mockReturnValueOnce(hold.promise);
      const page = renderApi();
      const input = await screen.findByRole("textbox");
      vi.useFakeTimers();
      try {
        const tick = () =>
          act(async () => {
            vi.advanceTimersByTime(1100);
          });
        fireEvent.change(input, { target: { value: "first" } });
        await tick();
        if (scenario !== "local") {
          fireEvent.change(input, { target: { value: "second" } });
          page.unmount();
          if (scenario === "late read")
            api.getTranscriptionModel.mockImplementationOnce(async () => {
              await read.promise;
              return { transcription_model: "initial" };
            });
          await act(async () => {
            renderApi();
          });
        }
        if (scenario === "new input")
          fireEvent.change(screen.getByRole("textbox"), {
            target: { value: "third" },
          });
        if (scenario === "change mode while pending") {
          fireEvent.click(
            screen.getByRole("radio", {
              name: "voiceTranscription.modeNative",
            }),
          );
          await tick();
        }
        await act(async () => hold.resolve());
        await act(async () => read.resolve());
        await tick();
        if (scenario === "change mode while pending") {
          expect(api.updateAudioMode).toHaveBeenCalledTimes(1);
          expect(screen.getByRole("alert")).toBeVisible();
          fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
          await tick();
          expect(api.updateAudioMode).toHaveBeenLastCalledWith("native");
          expect(api.updateTranscriptionModel.mock.calls).toEqual([["first"]]);
          return;
        }
        const current = screen.getByRole("textbox");
        expect(current).toHaveValue(
          scenario === "local"
            ? "first"
            : scenario === "new input"
            ? "third"
            : stored,
        );
        if (scenario !== "confirmed")
          expect(screen.getByRole("alert")).toBeVisible();
        if (scenario === "refresh") {
          stored = "verified";
          fireEvent.click(
            screen.getByRole("button", { name: "common.refresh" }),
          );
          await tick();
          expect(screen.getByRole("textbox")).toHaveValue("verified");
          expect(screen.queryByRole("alert")).toBeNull();
          expect(api.updateTranscriptionModel.mock.calls).toEqual([["first"]]);
        } else if (scenario === "new input") {
          expect(stored).toBe("initial");
          fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
          await tick();
          expect(stored).toBe("third");
        } else if (scenario === "revert") {
          fireEvent.change(current, { target: { value: "other" } });
          fireEvent.change(current, { target: { value: "initial" } });
          await tick();
          expect(stored).toBe("initial");
        } else {
          const writes = api.updateTranscriptionModel.mock.calls.length;
          fireEvent.click(
            screen.getByRole("radio", {
              name: "voiceTranscription.modeNative",
            }),
          );
          await tick();
          expect(api.updateAudioMode).toHaveBeenLastCalledWith("native");
          if (scenario !== "confirmed")
            expect(api.updateTranscriptionModel).toHaveBeenCalledTimes(writes);
          expect(stored).toBe(
            scenario === "confirmed"
              ? "second"
              : ["partial", "second failed"].includes(scenario)
              ? "first"
              : "initial",
          );
        }
      } finally {
        vi.useRealTimers();
      }
    },
  );
  it("keeps a newer edit across overlapping views and a late normalized receipt", async () => {
    const slow = deferred<{ transcription_model: string }>();
    api.updateTranscriptionModel.mockReturnValueOnce(slow.promise);
    const first = renderApi();
    const model = await screen.findByRole("textbox");
    vi.useFakeTimers();
    try {
      const tick = () =>
        act(async () => {
          vi.advanceTimersByTime(1100);
        });
      fireEvent.change(model, { target: { value: " first " } });
      await tick();
      let next!: ReturnType<typeof renderApi>;
      await act(async () => {
        next = renderApi();
      });
      const latest = within(next.container).getByRole("textbox");
      fireEvent.change(latest, { target: { value: "second" } });
      await tick();
      expect(api.updateTranscriptionModel).toHaveBeenCalledOnce();
      first.unmount();
      await act(async () => slow.resolve({ transcription_model: "first" }));
      await tick();
      expect(latest).toHaveValue("second");
      expect(api.updateTranscriptionModel.mock.calls).toEqual([
        [" first "],
        ["second"],
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    "disabled",
    "local",
    "denial",
    "pending",
    "newer",
    "twice",
    "provider",
  ])("only acknowledges an applicable Whisper retry (%s)", async (mode) => {
    let model = "initial",
      provider = "p1";
    api.getTranscriptionProviders.mockResolvedValueOnce({
      providers: [
        { id: "p1", name: "Demo", available: true },
        { id: "p2", name: "Other", available: true },
      ],
      configured_provider_id: provider,
    });
    api.getTranscriptionModel.mockResolvedValue({ transcription_model: model });
    const target =
      mode === "provider"
        ? api.updateTranscriptionProvider
        : api.updateTranscriptionModel;
    const reject = Object.assign(new Error("failed"), {
      status: mode === "denial" ? 403 : 500,
    });
    if (mode !== "pending") target.mockRejectedValueOnce(reject);
    if (mode === "twice") target.mockRejectedValueOnce(reject);
    target.mockImplementation(async (value: string) => {
      if (mode === "provider") provider = value;
      else model = value;
    });
    const page = renderApi();
    const input = await screen.findByRole("textbox");
    vi.useFakeTimers();
    try {
      const tick = () =>
        act(async () => {
          vi.advanceTimersByTime(1250);
        });
      const select = (suffix: string) =>
        fireEvent.click(
          screen.getByRole("radio", {
            name: "voiceTranscription.providerType" + suffix,
          }),
        );
      if (mode === "provider") {
        fireEvent.mouseDown(screen.getByRole("combobox"));
        await act(async () => {
          vi.advanceTimersByTime(100);
        });
        fireEvent.click(screen.getAllByText("Other").slice(-1)[0]);
      } else fireEvent.change(input, { target: { value: "draft" } });
      if (mode !== "pending") await tick();
      const count = mode === "pending" ? 0 : 1;
      expect(target).toHaveBeenCalledTimes(count);
      select(mode === "local" ? "LocalWhisper" : "Disabled");
      await tick();
      expect(screen.queryByText("voiceTranscription.saved")).toBeNull();
      expect(screen.queryByRole("button", { name: "common.retry" })).toBeNull();
      expect(
        screen.getByText("voiceTranscription.retryWhisperApi"),
      ).toBeVisible();
      select("WhisperApi");
      await tick();
      expect(target).toHaveBeenCalledTimes(count);
      if (mode === "newer")
        fireEvent.change(screen.getByRole("textbox"), {
          target: { value: "newer" },
        });
      else
        fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
      await tick();
      if (mode === "twice") {
        expect(screen.queryByText("voiceTranscription.saved")).toBeNull();
        fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
        await tick();
      }
      expect(target).toHaveBeenCalledTimes(count + (mode === "twice" ? 2 : 1));
      expect(screen.getByText("voiceTranscription.saved")).toBeVisible();
      expect(mode === "provider" ? provider : model).toBe(
        mode === "provider" ? "p2" : mode === "newer" ? "newer" : "draft",
      );
      page.unmount();
      api.getTranscriptionModel.mockResolvedValue({
        transcription_model: model,
      });
      await act(async () => {
        renderApi(1, provider);
      });
      expect(screen.getByRole("textbox")).toHaveValue(model);
      expect(target).toHaveBeenCalledTimes(count + (mode === "twice" ? 2 : 1));
    } finally {
      vi.useRealTimers();
    }
  });
  it.each(["mode", "type", "mixed", "interleaved"])(
    "retries only the failed voice input version (%s)",
    async (scenario) => {
      const held = deferred<void>();
      const target =
        scenario === "mode"
          ? api.updateAudioMode
          : scenario === "interleaved"
          ? api.updateTranscriptionModel
          : api.updateTranscriptionProviderType;
      const reject = new Error("rejected");
      if (scenario === "mixed")
        api.updateTranscriptionModel.mockRejectedValueOnce(reject);
      const page = renderApi();
      const model = await screen.findByRole("textbox");
      vi.useFakeTimers();
      try {
        const tick = () =>
          act(async () => {
            vi.advanceTimersByTime(1250);
          });
        const select = (suffix: string) =>
          fireEvent.click(
            screen.getByRole("radio", { name: "voiceTranscription." + suffix }),
          );
        const retry = () =>
          fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
        if (scenario === "mixed") {
          fireEvent.change(model, { target: { value: "keep" } });
          await tick();
        }
        target.mockRejectedValueOnce(reject);
        if (scenario === "interleaved") {
          target.mockImplementationOnce(async () => {
            await held.promise;
            throw reject;
          });
          fireEvent.change(model, { target: { value: "once" } });
        } else
          select(scenario === "mode" ? "modeNative" : "providerTypeDisabled");
        await tick();
        expect(screen.queryByText("voiceTranscription.saved")).toBeNull();
        retry();
        await tick();
        if (scenario === "interleaved") {
          select("modeNative");
          await tick();
          await act(async () => held.resolve());
          await tick();
          expect(api.updateAudioMode).toHaveBeenLastCalledWith("native");
          expect(target.mock.calls).toEqual([["once"], ["once"]]);
          expect(screen.getByRole("alert")).toBeVisible();
        } else {
          expect(target.mock.calls.slice(-2)).toEqual(
            Array(2).fill([scenario === "mode" ? "native" : "disabled"]),
          );
          if (scenario === "mixed") {
            expect(
              screen.getByText("voiceTranscription.retryWhisperApi"),
            ).toBeVisible();
            expect(screen.queryByText("voiceTranscription.saved")).toBeNull();
            expect(api.updateTranscriptionModel.mock.calls).toEqual([["keep"]]);
            select("providerTypeWhisperApi");
            await tick();
            retry();
            await tick();
            expect(api.updateTranscriptionModel.mock.calls).toEqual([
              ["keep"],
              ["keep"],
            ]);
          }
          expect(screen.getByText("voiceTranscription.saved")).toBeVisible();
        }
        page.unmount();
      } finally {
        vi.useRealTimers();
      }
    },
  );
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

  it.each(["slow", "partial", "late failure", "agent", "auth", "denied"])(
    "drains the latest voice edit on departure only for its original grant (%s)",
    async (mode) => {
      const slow = deferred<void>();
      const lateFailure = deferred<void>();
      api.updateAudioMode.mockReturnValueOnce(slow.promise);
      if (mode === "late failure")
        api.updateTranscriptionProviderType.mockReturnValueOnce(
          lateFailure.promise.then(() => {
            throw new Error("late");
          }),
        );
      else if (mode !== "slow")
        api.updateTranscriptionProviderType.mockRejectedValueOnce(
          Object.assign(new Error("rejected"), {
            status: mode === "denied" ? 403 : 500,
          }),
        );
      const page = renderApi();
      const model = await screen.findByRole("textbox");
      vi.useFakeTimers();
      try {
        const tick = () =>
          act(async () => {
            vi.advanceTimersByTime(1100);
          });
        fireEvent.change(model, { target: { value: "first" } });
        await tick();
        fireEvent.change(model, { target: { value: "second" } });
        await tick();
        expect(api.updateTranscriptionModel.mock.calls).toEqual([["first"]]);
        page.unmount();
        if (mode === "agent") app.selectedAgent = "agent-b";
        if (mode === "auth")
          window.dispatchEvent(new Event("qwenpaw:auth-changed"));
        await act(async () => slow.resolve());
        if (mode === "late failure") {
          expect(api.updateTranscriptionModel).toHaveBeenCalledOnce();
          await act(async () => lateFailure.resolve());
        }
        await tick();
        expect(api.updateTranscriptionModel.mock.calls).toEqual(
          ["partial", "slow", "late failure"].includes(mode)
            ? [["first"], ["second"]]
            : [["first"]],
        );
        expect(api.getAudioMode).toHaveBeenCalledOnce();
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each(["model", "mode", "partial", "denied", "leave twice", "auth"])(
    "serializes edits across voice page instances (%s)",
    async (scenario) => {
      const slow = deferred<void>();
      api.updateAudioMode.mockReturnValueOnce(slow.promise);
      if (scenario === "partial" || scenario === "denied")
        api.updateTranscriptionProviderType.mockRejectedValueOnce(
          Object.assign(new Error("rejected"), {
            status: scenario === "denied" ? 403 : 500,
          }),
        );
      const first = renderApi();
      const model = await screen.findByRole("textbox");
      vi.useFakeTimers();
      try {
        const tick = () =>
          act(async () => {
            vi.advanceTimersByTime(1100);
          });
        fireEvent.change(model, { target: { value: "first" } });
        await tick();
        fireEvent.change(model, { target: { value: "second" } });
        first.unmount();
        let next!: ReturnType<typeof renderApi>;
        await act(async () => {
          next = renderApi();
        });
        expect(screen.getByRole("textbox")).toHaveValue("second");
        if (scenario === "mode")
          fireEvent.click(
            screen.getByRole("radio", {
              name: "voiceTranscription.modeNative",
            }),
          );
        else
          fireEvent.change(screen.getByRole("textbox"), {
            target: { value: "third" },
          });
        await tick();
        if (scenario === "leave twice") {
          next.unmount();
          await act(async () => {
            renderApi();
          });
          fireEvent.change(screen.getByRole("textbox"), {
            target: { value: "fourth" },
          });
          await tick();
        }
        if (scenario === "auth")
          window.dispatchEvent(new Event("qwenpaw:auth-changed"));
        expect(api.updateTranscriptionModel.mock.calls).toEqual([["first"]]);
        await act(async () => slow.resolve());
        await tick();
        if (scenario === "auth") {
          expect(api.updateTranscriptionModel).toHaveBeenCalledOnce();
          return;
        }
        if (scenario === "denied") {
          expect(api.updateTranscriptionModel).toHaveBeenCalledOnce();
          expect(screen.getByRole("alert")).toHaveTextContent(
            "voiceTranscription.unsaved",
          );
          fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
          await tick();
        }
        expect(api.updateTranscriptionModel.mock.calls).toEqual([
          ["first"],
          [
            scenario === "mode"
              ? "second"
              : scenario === "leave twice"
              ? "fourth"
              : "third",
          ],
        ]);
        expect(screen.getByText("voiceTranscription.saved")).toBeVisible();
      } finally {
        vi.useRealTimers();
      }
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
