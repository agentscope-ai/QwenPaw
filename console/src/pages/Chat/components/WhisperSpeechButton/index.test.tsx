// @vitest-environment jsdom
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import WhisperSpeechButton from "./index";
import { conversationActivity } from "@/features/conversation-host/activityGate";
import { agentApi } from "@/api/modules/agent";
const scope = { agentId: "A", chatId: "canonical" };

const getUserMedia = vi.hoisted(() => vi.fn());

vi.mock("@agentscope-ai/design", () => ({
  IconButton: ({
    icon,
    ...props
  }: ButtonHTMLAttributes<HTMLButtonElement> & { icon?: ReactNode }) => (
    <button {...props}>{icon}</button>
  ),
}));

vi.mock("antd", () => ({
  Tooltip: ({ children }: { children: ReactNode }) => children,
  message: { error: vi.fn(), warning: vi.fn() },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) =>
      ({
        "chat.speech.startRecording": "Start voice recording",
        "chat.speech.stopRecording": "Stop recording",
        "chat.speech.transcribing": "Transcribing",
      })[key] ?? key,
  }),
}));

vi.mock("@/api/modules/agent", () => ({
  agentApi: { transcribeAudio: vi.fn() },
  TranscriptionError: class TranscriptionError extends Error {},
}));

vi.mock("@/stores/uploadLimitStore", () => ({
  useUploadLimitStore: { getState: () => ({ uploadMaxSizeMb: null }) },
}));

class MediaRecorderMock {
  static isTypeSupported = () => true;
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;

  start() {}

  stop() {
    this.onstop?.();
  }
}

describe("WhisperSpeechButton", () => {
  beforeEach(() => {
    getUserMedia.mockReset();
    getUserMedia.mockResolvedValue({ getTracks: () => [] });
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
    vi.stubGlobal("MediaRecorder", MediaRecorderMock);
  });

  it("uses localized action names for idle and recording states", async () => {
    render(<WhisperSpeechButton scope={scope} onTranscription={vi.fn()} />);
    const start = screen.getByRole("button", {
      name: "Start voice recording",
    });

    fireEvent.click(start);

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Stop recording" }),
      ).toBeTruthy(),
    );
  });
  it("blocks switching during microphone permission and stops late tracks after unmount", async () => {
    let resolve!: (stream: unknown) => void;
    getUserMedia.mockReturnValue(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const stop = vi.fn();
    const view = render(
      <WhisperSpeechButton scope={scope} onTranscription={vi.fn()} />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Start voice recording" }),
    );
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "Start voice recording" }),
    );
    expect(getUserMedia).toHaveBeenCalledOnce();
    view.unmount();
    await act(async () => resolve({ getTracks: () => [{ stop }] }));
    expect(stop).toHaveBeenCalledOnce();
    expect(conversationActivity.getOperations(scope)).toEqual([]);
  });

  it("rejects microphone admission while frozen and keeps the lease through transcription", async () => {
    const permit = conversationActivity.tryFreeze(scope)!;
    const onTranscription = vi.fn();
    const view = render(
      <WhisperSpeechButton scope={scope} onTranscription={onTranscription} />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Start voice recording" }),
    );
    expect(getUserMedia).not.toHaveBeenCalled();
    permit.release();
    let resolve!: (value: { text: string }) => void;
    vi.mocked(agentApi.transcribeAudio).mockReturnValue(
      new Promise((done) => {
        resolve = done;
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Start voice recording" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Stop recording" }),
    );
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
    expect(agentApi.transcribeAudio).toHaveBeenCalledOnce();
    const signal = vi.mocked(agentApi.transcribeAudio).mock.calls[0][1]!;
    view.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => resolve({ text: "late transcription" }));
    expect(onTranscription).not.toHaveBeenCalled();
    expect(conversationActivity.getOperations(scope)).toEqual([]);
  });
});
